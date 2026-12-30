"""Acceptance tests for #5591: pipeline step ordering and source-clock gate-fill compositing."""

from __future__ import annotations

import math
import shutil
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import cut_safety, windowed_source_cache
from podcast_mcp.edits import prosody_profile as pp
from podcast_mcp.edits.audio_cache import (
    WAVEFORM_SAMPLE_RATE,
    build_track_audio_caches,
    source_audio_cache,
    source_gate_fill_path,
    track_level_profile,
)
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.cut_quality import (
    CutRiskOptions,
    _resume_edge_rms_db,
    assess_cut_risk,
    measure_join_jump_db,
)
from podcast_mcp.edits.inaudible_cuts import optimize_source_cut_range
from podcast_mcp.edits.join_continuity import _resolve_source_samples
from podcast_mcp.edits.session_air import PauseAirSkip, SessionAir
from podcast_mcp.edits.tighten.propose import apply_tighten_decisions, propose_tighten_edits
from podcast_mcp.engines.gate_fill import current_gate_fill_path, fill_gate_holes
from podcast_mcp.engines.prosody import (
    ProsodyParams,
    WordSpan,
    analyze_prosody,
    analyze_prosody_file,
)
from podcast_mcp.engines.reconciliation_state import reconciliation_status
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    GateFillSource,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.pipeline.cleanup import _track_level_profile, compress_tracks
from podcast_mcp.pipeline.meta import cascade_disable
from podcast_mcp.pipeline.runner import ORDERED_STEP_NAMES, PipelineRunner, select_pipeline_steps
from podcast_mcp.pipeline.steps import balance_tracks
from podcast_mcp.services.pipeline.config import default_enabled_steps
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB
from podcast_mcp.util.pcm_stream import sum_pcm_streams

_SR = 48_000
_LAB_TIGHTEN_LANA = Path(__file__).resolve().parent / "fixtures" / "lab_tighten" / "lana_uh_cluster"


def _write_pcm16_wav(path: Path, samples: np.ndarray, sample_rate: int = _SR) -> Path:
    pcm = np.clip(np.rint(samples * 32767.0), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        handle.writeframes(pcm.tobytes())
    return path


def _synthesize_gated_dialogue(
    *,
    duration_sec: float = 16.0,
    sample_rate: int = _SR,
    floor_db: float = -48.0,
    voice_db: float = -16.0,
    seed: int = 5591,
) -> tuple[np.ndarray, list[tuple[float, float, str]]]:
    """Voiced speech phrases with steady room-tone gate holds and exact 0.0 digital-silence holes."""
    rng = np.random.default_rng(seed)
    n = int(duration_sec * sample_rate)
    t = np.arange(n, dtype=np.float64) / sample_rate
    room_amp = 10.0 ** (floor_db / 20.0)
    voice_amp = 10.0 ** (voice_db / 20.0)
    floor = rng.normal(0.0, room_amp, n)
    carrier = (
        0.55 * np.sin(2.0 * math.pi * 155.0 * t)
        + 0.30 * np.sin(2.0 * math.pi * 310.0 * t + 0.4)
        + 0.18 * np.sin(2.0 * math.pi * 465.0 * t + 1.1)
    )
    carrier /= max(1e-9, float(np.sqrt(np.mean(carrier**2))))

    phrases: list[tuple[float, float, str]] = [
        (0.6, 1.1, "hello"),
        (2.1, 2.6, "welcome"),
        (3.6, 4.2, "back"),
        (5.2, 5.7, "today"),
        (6.8, 7.3, "we"),
        (8.4, 9.0, "talk"),
        (10.1, 10.6, "about"),
        (11.7, 12.3, "audio"),
        (13.4, 14.0, "pipeline"),
        (14.8, 15.3, "order"),
    ]
    audio = np.zeros(n, dtype=np.float64)
    for start, end, _word in phrases:
        # Gate opens briefly before speech and holds steady room tone for 180 ms after speech
        # before snapping shut to exact 0.0 digital silence between phrases.
        hold_lo = max(0, round((start - 0.03) * sample_rate))
        hold_hi = min(n, round((end + 0.18) * sample_rate))
        audio[hold_lo:hold_hi] = floor[hold_lo:hold_hi]
        v_lo, v_hi = round(start * sample_rate), round(end * sample_rate)
        env = np.hanning(v_hi - v_lo) ** 0.5
        audio[v_lo:v_hi] += voice_amp * carrier[v_lo:v_hi] * env
    return audio, phrases


def _synthesize_level_track(
    *,
    duration_sec: float = 6.0,
    sample_rate: int = _SR,
    gain_db: float = 0.0,
    seed: int = 5591,
) -> np.ndarray:
    """Speech-like harmonic bursts scaled by ``gain_db`` with a quiet room floor."""
    rng = np.random.default_rng(seed)
    n = int(duration_sec * sample_rate)
    t = np.arange(n, dtype=np.float64) / sample_rate
    scale = 10.0 ** (gain_db / 20.0)
    voice = (
        0.55 * np.sin(2.0 * math.pi * 150.0 * t)
        + 0.35 * np.sin(2.0 * math.pi * 300.0 * t + 0.3)
        + 0.20 * np.sin(2.0 * math.pi * 450.0 * t + 0.9)
    )
    voice /= max(1e-9, float(np.sqrt(np.mean(voice**2))))
    env = np.zeros(n, dtype=np.float64)
    for s, e, amp in (
        (0.4, 1.0, 0.25),
        (1.2, 1.8, 0.35),
        (2.1, 2.7, 0.20),
        (3.0, 3.6, 0.35),
        (4.0, 4.6, 0.25),
        (4.9, 5.5, 0.30),
    ):
        i0, i1 = int(s * sample_rate), int(e * sample_rate)
        env[i0:i1] = amp * (np.hanning(i1 - i0) ** 0.5)
    room = rng.normal(0.0, 0.014, n)
    return (voice * env + room) * scale


def test_step_order_and_dependency_contract() -> None:
    order = ORDERED_STEP_NAMES
    early = [
        "extract_room_tone_beds",
        "fill_gate_holes",
        "merge_transcript",
        "render_dialogue_stems",
        "reconcile_transcript",
        "precorrect_transcript",
        "require_transcript_refine",
        "analyze_prosody",
        "analyze_fillers_pauses",
    ]
    assert [order.index(step) for step in early] == sorted(order.index(step) for step in early)
    assert order.index("fill_gate_holes") == order.index("extract_room_tone_beds") + 1
    assert order.index("merge_transcript") == order.index("fill_gate_holes") + 1

    mix = ["clean_audio", "compress_tracks", "balance_tracks", "assemble_timeline"]
    assert [order.index(step) for step in mix] == sorted(order.index(step) for step in mix)

    # Unchecking optional extract_room_tone_beds must NOT cascade-disable fill_gate_holes.
    enabled = set(default_enabled_steps())
    assert "extract_room_tone_beds" in enabled
    assert "fill_gate_holes" in enabled
    after = cascade_disable(enabled, "extract_room_tone_beds")
    assert "extract_room_tone_beds" not in after
    assert "fill_gate_holes" in after


def test_compress_and_balance_calibrate_across_12db_level_difference(tmp_path: Path) -> None:
    proj = EpisodeProject.create("dynamics_order", str(tmp_path))
    proj.ensure_dirs()
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir(exist_ok=True)

    quiet_wav = _write_pcm16_wav(
        raw_dir / "quiet.wav", _synthesize_level_track(gain_db=-12.0, seed=101)
    )
    loud_wav = _write_pcm16_wav(
        raw_dir / "loud.wav", _synthesize_level_track(gain_db=0.0, seed=102)
    )
    for tid, wav_path in (("quiet", quiet_wav), ("loud", loud_wav)):
        proj.tracks.append(
            Track(
                id=tid,
                label=tid.title(),
                role=TrackRole.DIALOGUE,
                speaker=tid,
                media=MediaAsset(
                    path=f"raw/{wav_path.name}",
                    duration_sec=6.0,
                    sample_rate=_SR,
                    channels=1,
                ),
            )
        )
        proj.clips.append(
            Clip(
                id=f"{tid}_clip",
                track_id=tid,
                source_start=0.0,
                source_end=6.0,
                timeline_start=0.0,
            )
        )
        proj.transcripts.append(
            Transcript(
                track_id=tid,
                words=[
                    TranscriptWord(text="one", start=0.4, end=1.0),
                    TranscriptWord(text="two", start=1.2, end=1.8),
                    TranscriptWord(text="three", start=3.0, end=3.6),
                    TranscriptWord(text="four", start=4.9, end=5.5),
                ],
            )
        )

    defaults = load_defaults()
    compress_tracks(proj, defaults)

    thresh_by_track: dict[str, float] = {}
    for tid in ("quiet", "loud"):
        chain = next(c for c in proj.processing_chains if c.track_id == tid)
        comp = next(fx for fx in chain.effects if fx.effect == "acompressor")
        thresh_by_track[tid] = float(comp.params["threshold_db"])

    # Quiet track is 12 dB quieter, so its calibrated threshold shifts ~12 dB lower.
    shift = thresh_by_track["loud"] - thresh_by_track["quiet"]
    assert shift == pytest.approx(12.0, abs=1.0)

    balance_tracks(proj, defaults)
    quiet_track = proj.track_by_id("quiet")
    loud_track = proj.track_by_id("loud")
    assert quiet_track is not None and loud_track is not None
    # Balance gain-stages post-FX speech to target LUFS: quiet track gets ~12 dB more gain.
    gain_diff = quiet_track.gain_db - loud_track.gain_db
    assert gain_diff == pytest.approx(12.0, abs=1.5)


def test_end_to_end_gated_track_pipeline_and_resume_order(tmp_path: Path) -> None:
    proj = EpisodeProject.create("gated_e2e", str(tmp_path))
    proj.ensure_dirs()
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir(exist_ok=True)

    audio, phrases = _synthesize_gated_dialogue(duration_sec=16.0, floor_db=-48.0, seed=5591)
    wav_path = _write_pcm16_wav(raw_dir / "host.wav", audio)
    before_bytes = wav_path.read_bytes()

    proj.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="host",
            media=MediaAsset(
                path="raw/host.wav",
                duration_sec=16.0,
                sample_rate=_SR,
                channels=1,
            ),
        )
    )
    proj.clips.append(
        Clip(
            id="host_clip",
            track_id="host",
            source_start=0.0,
            source_end=16.0,
            timeline_start=0.0,
        )
    )
    proj.transcripts.append(
        Transcript(
            track_id="host",
            words=[TranscriptWord(text=word, start=s, end=e) for s, e, word in phrases],
        )
    )
    save_project(proj, tmp_path / "episode.sharecut")

    # Before fill_gate_holes: raw gate holes hold exact digital silence (-200 dBFS) and
    # SessionAir (room_model) collapses its room-level reading to DIGITAL_SILENCE_DB.
    pre_caches = build_track_audio_caches(proj, ["host"])
    assert pre_caches["host"].waveform.rms_db(1.4, 1.9) == pytest.approx(
        DIGITAL_SILENCE_DB, abs=0.5
    )
    pre_air = SessionAir(proj, audio_caches=pre_caches)
    pre_rec = next(r for r in pre_air._recordings.values() if r.track_id == "host")
    pre_reading = pre_rec.reading()
    assert not isinstance(pre_reading, PauseAirSkip)
    assert float(np.median(pre_reading.bands[0].levels)) == pytest.approx(
        DIGITAL_SILENCE_DB, abs=0.5
    )

    defaults = load_defaults()
    defaults["tighten"]["enabled"] = True
    defaults["analysis"]["transcript_refine"]["mode"] = "waive_unattended"
    defaults["room_tone"]["extract_bed"] = False

    skip_after_analysis = [
        "tighten_from_transcript",
        "apply_sound_actions",
        "clean_audio",
        "compress_tracks",
        "balance_tracks",
        "assemble_timeline",
        "mix_with_music",
        "master_loudness",
        "export_deliverables",
    ]
    run = PipelineRunner(defaults).run(
        proj,
        from_step="fill_gate_holes",
        skip_steps=skip_after_analysis,
        unattended=True,
    )
    executed = [s.step for s in run.steps]
    assert executed.index("fill_gate_holes") < executed.index("render_dialogue_stems")
    assert executed.index("render_dialogue_stems") < executed.index("reconcile_transcript")
    assert executed.index("reconcile_transcript") < executed.index("analyze_prosody")
    assert executed.index("analyze_prosody") < executed.index("analyze_fillers_pauses")
    assert all(s.status == "ok" for s in run.steps)

    # Reconciliation must NOT be left stale by fill_gate_holes after pass-1 reconcile.
    assert reconciliation_status(proj, defaults=defaults)["stale"] is False

    # Source audio stays byte-identical while gate fill is active.
    assert wav_path.read_bytes() == before_bytes
    host = proj.track_by_id("host")
    assert host is not None and host.gate_fill is not None
    assert host.gate_fill.source is GateFillSource.COMFORT_NOISE
    assert host.gate_fill.holes >= 8
    assert current_gate_fill_path(proj, host) is not None

    # All source-clock analysis readers now see filled comfort-noise air (not -200 dBFS).
    with batch_scope():
        post_caches = build_track_audio_caches(proj, ["host"])
        assert post_caches["host"].profile.room_db > -70.0
        assert track_level_profile(proj, "host").room_db > -70.0
        assert source_audio_cache(proj, "host", None).profile.room_db > -70.0
        cleanup_prof = _track_level_profile(proj, host)
        assert cleanup_prof is not None and cleanup_prof.room_db > -70.0

        # SessionAir sees real room air BOTH with audio_caches AND standalone without caches.
        air_cached = SessionAir(proj, audio_caches=post_caches)
        rec_cached = next(r for r in air_cached._recordings.values() if r.track_id == "host")
        reading_cached = rec_cached.reading()
        assert not isinstance(reading_cached, PauseAirSkip)
        assert float(np.median(reading_cached.bands[0].levels)) > -70.0

        air_uncached = SessionAir(proj)
        rec_uncached = next(r for r in air_uncached._recordings.values() if r.track_id == "host")
        reading_uncached = rec_uncached.reading()
        assert not isinstance(reading_uncached, PauseAirSkip)
        assert float(np.median(reading_uncached.bands[0].levels)) > -70.0
        assert float(np.median(reading_uncached.bands[0].levels)) == pytest.approx(
            float(np.median(reading_cached.bands[0].levels)), abs=0.5
        )

        # Join continuity non-default sample rate fallback also composites gate fill.
        samples_24k = _resolve_source_samples(proj, "host", 24_000)
        hole_slice = samples_24k[int(1.4 * 24_000) : int(1.9 * 24_000)]
        assert float(np.sqrt(np.mean(hole_slice.astype(np.float64) ** 2))) > 0.0

    # Verify resume_from suffix selection across the updated step order.
    for start_step, must_precede in (
        ("fill_gate_holes", ("fill_gate_holes", "merge_transcript", "render_dialogue_stems")),
        (
            "render_dialogue_stems",
            ("render_dialogue_stems", "reconcile_transcript", "analyze_prosody"),
        ),
        (
            "analyze_fillers_pauses",
            ("analyze_fillers_pauses", "apply_sound_actions", "clean_audio"),
        ),
        ("clean_audio", ("clean_audio", "compress_tracks", "balance_tracks", "assemble_timeline")),
    ):
        names = [n for n, _ in select_pipeline_steps(start_step, None)]
        assert names[0] == start_step
        assert [names.index(s) for s in must_precede] == sorted(
            names.index(s) for s in must_precede
        )
        if start_step != "fill_gate_holes":
            assert "fill_gate_holes" not in names


def test_committed_lab_tighten_lana_fixture_sees_filled_room_air(tmp_path: Path) -> None:
    """Committed real human-speech Zoom gated track (#2564): gate fill restores live room air."""
    work = tmp_path / "lana_uh_cluster"
    shutil.copytree(_LAB_TIGHTEN_LANA, work)
    proj_path = work / "episode.sharecut"
    proj = load_project(proj_path)
    proj.meta.workspace_dir = str(work)

    # Register a quiet room-tone bed for Lana's short 25s gated Zoom excerpt so fill_gate_holes
    # fills all 23 real Zoom gate holes without modifying the committed raw FLAC.
    rng = np.random.default_rng(2564)
    bed = rng.normal(0.0, 10.0 ** (-62.0 / 20.0), (_SR * 3, 2))
    pcm = np.clip(np.rint(bed * 32767.0), -32768, 32767).astype("<i2")
    bed_rel = "raw/room-tone/lana.wav"
    bed_path = work / bed_rel
    bed_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(bed_path), "wb") as handle:
        handle.setparams((2, 2, _SR, 0, "NONE", "not compressed"))
        handle.writeframes(pcm.tobytes())
    lana = proj.track_by_id("lana")
    assert lana is not None
    lana.room_tone = MediaAsset(path=bed_rel, duration_sec=3.0, sample_rate=_SR, channels=2)
    proj.sources.append(
        SourceRecording(
            id="room-tone-lana", path=bed_rel, duration_sec=3.0, sample_rate=_SR, channels=2
        )
    )
    save_project(proj, proj_path)

    lana_media = work / "raw" / "lana.flac"
    raw_bytes_before = lana_media.read_bytes()

    # Before gate fill: Lana's gated Zoom recording collapses to digital silence.
    pre_caches = build_track_audio_caches(proj, ["lana"])
    assert pre_caches["lana"].profile.room_db == pytest.approx(DIGITAL_SILENCE_DB, abs=0.5)
    pre_air = SessionAir(proj, audio_caches=pre_caches)
    pre_rec = next(r for r in pre_air._recordings.values() if r.track_id == "lana")
    pre_reading = pre_rec.reading()
    assert not isinstance(pre_reading, PauseAirSkip)
    assert float(np.median(pre_reading.bands[0].levels)) == pytest.approx(
        DIGITAL_SILENCE_DB, abs=0.5
    )
    assert float(np.mean(pre_reading.bands[0].levels <= DIGITAL_SILENCE_DB + 1.0)) > 0.80

    summary = fill_gate_holes(proj, {"gate_fill": {"mode": "auto", "fade_ms": 10}})
    assert "lana" in summary
    assert lana_media.read_bytes() == raw_bytes_before

    lana = proj.track_by_id("lana")
    assert lana is not None and lana.gate_fill is not None and lana.gate_fill.holes == 23
    assert current_gate_fill_path(proj, lana) is not None

    post_caches = build_track_audio_caches(proj, ["lana"])
    assert post_caches["lana"].profile.room_db > -100.0
    assert track_level_profile(proj, "lana").room_db == pytest.approx(
        post_caches["lana"].profile.room_db, abs=0.1
    )

    # SessionAir (with and without caches) reads live filled room air instead of -200 dBFS.
    air_cached = SessionAir(proj, audio_caches=post_caches)
    rec_cached = next(r for r in air_cached._recordings.values() if r.track_id == "lana")
    reading_cached = rec_cached.reading()
    assert not isinstance(reading_cached, PauseAirSkip)
    assert float(np.median(reading_cached.bands[0].levels)) > -80.0
    assert float(np.mean(reading_cached.bands[0].levels <= DIGITAL_SILENCE_DB + 1.0)) < 0.15

    air_uncached = SessionAir(proj)
    rec_uncached = next(r for r in air_uncached._recordings.values() if r.track_id == "lana")
    reading_uncached = rec_uncached.reading()
    assert not isinstance(reading_uncached, PauseAirSkip)
    assert float(np.median(reading_uncached.bands[0].levels)) == pytest.approx(
        float(np.median(reading_cached.bands[0].levels)), abs=0.5
    )


def test_sum_pcm_streams_handles_mismatched_chunks_short_fill_and_closes() -> None:
    closed: list[str] = []

    def _gen(name: str, parts: list[np.ndarray]):
        try:
            yield from parts
        finally:
            closed.append(name)

    raw_full = np.arange(10, dtype=np.float32) * 0.1
    fill_full = np.arange(7, dtype=np.float32) * 0.01

    p_stream = _gen("primary", [raw_full[:3], raw_full[3:8], raw_full[8:]])
    s_stream = _gen("secondary", [fill_full[:5], fill_full[5:]])
    got = np.concatenate(list(sum_pcm_streams(p_stream, s_stream)))

    expected = raw_full.copy()
    expected[: fill_full.size] += fill_full
    np.testing.assert_allclose(got, expected, atol=1e-7)
    assert set(closed) == {"primary", "secondary"}

    # Early close must also close both underlying streams.
    closed.clear()
    early = sum_pcm_streams(
        _gen("p2", [np.ones(4, dtype=np.float32), np.ones(4, dtype=np.float32)]),
        _gen("s2", [np.ones(4, dtype=np.float32), np.ones(4, dtype=np.float32)]),
    )
    first = next(early)
    np.testing.assert_allclose(first, np.full(4, 2.0, dtype=np.float32))
    early.close()
    assert set(closed) == {"p2", "s2"}


def test_prosody_stream_compositing_and_cache_invalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = EpisodeProject.create("prosody_gate_fill", str(tmp_path))
    proj.ensure_dirs()
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir(exist_ok=True)

    audio, phrases = _synthesize_gated_dialogue(duration_sec=16.0, floor_db=-48.0, seed=5592)
    _write_pcm16_wav(raw_dir / "host.wav", audio)
    proj.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="host",
            media=MediaAsset(
                path="raw/host.wav",
                duration_sec=16.0,
                sample_rate=_SR,
                channels=1,
            ),
        )
    )
    proj.clips.append(
        Clip(
            id="host_clip",
            track_id="host",
            source_start=0.0,
            source_end=16.0,
            timeline_start=0.0,
        )
    )
    proj.transcripts.append(
        Transcript(
            track_id="host",
            words=[TranscriptWord(text=w, start=s, end=e) for s, e, w in phrases],
        )
    )
    save_project(proj, tmp_path / "episode.sharecut")

    # 1. Cache invalidation when gate_fill is added, changed, and cleared.
    seen_fills: list[Path | None] = []

    def _stub_analyze(
        path: Path,
        words: Any,
        params: Any,
        *,
        cancel_check: Any = None,
        fill_path: Path | None = None,
    ) -> dict[str, Any]:
        del path, words, params, cancel_check
        seen_fills.append(fill_path)
        return {"engine": {"backend": "parselmouth", "version": "test"}, "segments": []}

    monkeypatch.setattr(pp, "parselmouth_version", lambda: "test")
    monkeypatch.setattr(pp, "analyze_prosody_file", _stub_analyze)

    res_pre = pp.run_prosody_analysis(proj, {})
    assert res_pre.computed == ["host"]
    assert seen_fills == [None]
    assert pp.load_track_profile(proj, "host").status == "fresh"

    # Adding gate fill must immediately mark the pre-gate-fill profile stale.
    fill_gate_holes(proj, {"gate_fill": {"mode": "auto", "fade_ms": 10}})
    host = proj.track_by_id("host")
    assert host is not None
    active_fill = current_gate_fill_path(proj, host)
    assert active_fill is not None
    stale_lookup = pp.load_track_profile(proj, "host")
    assert stale_lookup.status == "stale"
    assert stale_lookup.hint and "gate fill" in stale_lookup.hint.lower()

    # Re-running analyze_prosody computes with fill_path and becomes fresh + reusable.
    res_post = pp.run_prosody_analysis(proj, {})
    assert res_post.computed == ["host"]
    assert seen_fills[-1] == active_fill
    assert pp.load_track_profile(proj, "host").status == "fresh"
    res_reused = pp.run_prosody_analysis(proj, {})
    assert res_reused.reused == ["host"]

    # Clearing gate fill must mark the gate-filled profile stale again.
    fill_gate_holes(proj, {"gate_fill": {"mode": "off"}})
    assert pp.load_track_profile(proj, "host").status == "stale"

    # 2. If parselmouth is installed, verify streamed raw+fill matches in-memory raw+fill.
    monkeypatch.undo()
    if pp.parselmouth_version() is not None:
        fill_gate_holes(proj, {"gate_fill": {"mode": "auto", "fade_ms": 10}})
        host = proj.track_by_id("host")
        assert host is not None
        fill_path = current_gate_fill_path(proj, host)
        assert fill_path is not None

        params = ProsodyParams.from_defaults(load_defaults())
        words = [WordSpan(w, s, e) for s, e, w in phrases]
        streamed = analyze_prosody_file(raw_dir / "host.wav", words, params, fill_path=fill_path)

        from podcast_mcp.engines.pcm_cache import TrackRmsCache

        raw_16k = TrackRmsCache.from_recording(
            raw_dir / "host.wav", sample_rate=WAVEFORM_SAMPLE_RATE
        ).samples
        fill_16k = TrackRmsCache.from_recording(fill_path, sample_rate=WAVEFORM_SAMPLE_RATE).samples
        combined = np.array(raw_16k, copy=True)
        n = min(combined.size, fill_16k.size)
        combined[:n] += fill_16k[:n]
        in_memory = analyze_prosody(combined, WAVEFORM_SAMPLE_RATE, words, params)
        assert streamed["segments"] == in_memory["segments"]


def _synthesize_long_pause_gated_dialogue(
    *,
    duration_sec: float,
    sample_rate: int = _SR,
    floor_db: float = -49.0,
    voice_db: float = -12.0,
    seed: int = 5599,
) -> tuple[np.ndarray, list[tuple[float, float, str]]]:
    """Gated dialogue with >=1.5 s literal 0.0 holes so tighten proposes solo pause trims."""
    rng = np.random.default_rng(seed)
    n = int(duration_sec * sample_rate)
    t = np.arange(n, dtype=np.float64) / sample_rate
    room_amp = 10.0 ** (floor_db / 20.0)
    voice_amp = 10.0 ** (voice_db / 20.0)
    floor = rng.normal(0.0, room_amp, n)
    carrier = (
        0.55 * np.sin(2.0 * math.pi * 155.0 * t)
        + 0.30 * np.sin(2.0 * math.pi * 310.0 * t + 0.4)
        + 0.18 * np.sin(2.0 * math.pi * 465.0 * t + 1.1)
    )
    carrier /= max(1e-9, float(np.sqrt(np.mean(carrier**2))))

    words = [
        "hello",
        "welcome",
        "back",
        "today",
        "we",
        "talk",
        "about",
        "audio",
        "pipeline",
        "order",
    ]
    phrases: list[tuple[float, float, str]] = []
    cursor = 0.6
    for word in words:
        phrases.append((cursor, cursor + 0.5, word))
        cursor += 2.3  # 1.8 s word gap (> max_pause_sec=1.2 s, >= 1.5 s literal 0.0 hole)
    if duration_sec > cursor + 0.5:
        phrases.append((duration_sec - 1.4, duration_sec - 0.9, "closing"))

    audio = np.zeros(n, dtype=np.float64)
    for start, end, _word in phrases:
        hold_lo = max(0, round((start - 0.03) * sample_rate))
        hold_hi = min(n, round((end + 0.18) * sample_rate))
        audio[hold_lo:hold_hi] = floor[hold_lo:hold_hi]
        v_lo, v_hi = round(start * sample_rate), round(end * sample_rate)
        env = np.hanning(v_hi - v_lo) ** 0.5
        audio[v_lo:v_hi] += voice_amp * carrier[v_lo:v_hi] * env
    return audio, phrases


@pytest.mark.parametrize("duration_sec", [25.0, 65.0])
def test_gated_pause_trim_lifecycle_apply_and_approve(tmp_path: Path, duration_sec: float) -> None:
    """Pause trims proposed on filled gated WAVs (<60 s and >=60 s) apply & approve cleanly."""
    proj = EpisodeProject.create(f"gated_pauses_{int(duration_sec)}", str(tmp_path))
    proj.ensure_dirs()
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir(exist_ok=True)

    audio, phrases = _synthesize_long_pause_gated_dialogue(duration_sec=duration_sec)
    wav_path = _write_pcm16_wav(raw_dir / "host.wav", audio)
    proj.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="host",
            media=MediaAsset(
                path="raw/host.wav",
                duration_sec=duration_sec,
                sample_rate=_SR,
                channels=1,
            ),
        )
    )
    proj.clips.append(
        Clip(
            id="host_clip",
            track_id="host",
            source_start=0.0,
            source_end=duration_sec,
            timeline_start=0.0,
        )
    )
    proj.transcripts.append(
        Transcript(
            track_id="host",
            words=[TranscriptWord(text=w, start=s, end=e) for s, e, w in phrases],
        )
    )
    save_project(proj, tmp_path / "episode.sharecut")

    defaults = load_defaults()
    defaults["tighten"]["enabled"] = True
    defaults["tighten"]["max_pause_sec"] = 1.2
    defaults["tighten"]["join_continuity_gate"] = True

    fill_gate_holes(proj, {"gate_fill": {"mode": "auto", "fade_ms": 10}})
    host = proj.track_by_id("host")
    assert host is not None and current_gate_fill_path(proj, host) is not None

    # Windowed reader must bypass raw unfilled WAV windows when gate fill is active,
    # and peer_level_profile must resolve the composited floor rather than -200 dBFS.
    assert windowed_source_cache.windowed_recording_audio_cache(proj, wav_path, 1.0, 2.8) is None
    peer_prof = windowed_source_cache.peer_level_profile(
        proj, "host", None, fallback=track_level_profile
    )
    assert peer_prof.room_db > -70.0

    proposal = propose_tighten_edits(proj, defaults)
    clean_pauses = [
        e for e in proposal.decisions if e.reason.startswith("pause:") and not e.review_required
    ]
    assert len(clean_pauses) >= 5
    clean_all = [e for e in proposal.decisions if not e.review_required]

    # assess_held_source without an explicit cache matches the full composited cache.
    full_cache = build_track_audio_caches(proj, ["host"])["host"]
    first_pause = clean_pauses[0]
    assert cut_safety.assess_held_source(
        proj,
        "host",
        first_pause.start,
        first_pause.end,
        defaults=defaults,
        options=cut_safety.HeldSourceOptions(pause=True),
    ) == cut_safety.assess_held_source(
        proj,
        "host",
        first_pause.start,
        first_pause.end,
        defaults=defaults,
        audio_cache=full_cache,
        options=cut_safety.HeldSourceOptions(pause=True),
    )

    # Path 1: apply_tighten_decisions (tighten_from_transcript) applies every clean decision.
    apply_copy = proj.model_copy(deep=True)
    applied = apply_tighten_decisions(apply_copy, defaults)
    assert applied == len(clean_all)

    # Path 2: approve_edits approves every proposed pause trim with zero ScopeChangedAtApproval.
    approve_copy = proj.model_copy(deep=True)
    pause_ids = [e.id for e in clean_pauses]
    approved = approve_edits(approve_copy, pause_ids, defaults=defaults)
    assert approved == len(pause_ids)


def test_cached_uncached_and_equivalent_source_parity_on_gated_track(tmp_path: Path) -> None:
    """Cached, uncached, and equivalent primary source_id agree; unrelated secondary stays raw."""
    proj = EpisodeProject.create("gated_parity", str(tmp_path))
    proj.ensure_dirs()
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir(exist_ok=True)

    audio, phrases = _synthesize_long_pause_gated_dialogue(duration_sec=25.0, seed=5605)
    _write_pcm16_wav(raw_dir / "host.wav", audio)
    _write_pcm16_wav(raw_dir / "secondary.wav", audio)

    proj.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="host",
            media=MediaAsset(
                path="raw/host.wav",
                duration_sec=25.0,
                sample_rate=_SR,
                channels=1,
            ),
        )
    )
    proj.sources.extend(
        [
            SourceRecording(
                id="src_primary",
                path="raw/host.wav",
                duration_sec=25.0,
                sample_rate=_SR,
                channels=1,
            ),
            SourceRecording(
                id="src_secondary",
                path="raw/secondary.wav",
                duration_sec=25.0,
                sample_rate=_SR,
                channels=1,
            ),
        ]
    )
    proj.clips.append(
        Clip(
            id="host_clip",
            track_id="host",
            source_start=0.0,
            source_end=25.0,
            timeline_start=0.0,
        )
    )
    proj.transcripts.append(
        Transcript(
            track_id="host",
            words=[TranscriptWord(text=w, start=s, end=e) for s, e, w in phrases],
        )
    )
    save_project(proj, tmp_path / "episode.sharecut")

    fill_gate_holes(proj, {"gate_fill": {"mode": "auto", "fade_ms": 10}})
    defaults = load_defaults()
    cache = build_track_audio_caches(proj, ["host"])["host"]

    # Right at a gate closure boundary (end=1.1 + hold=0.18 => 1.28 s), cached & uncached
    # jump measurements and risk must agree (no ~143 dB raw-vs-filled cliff).
    closure_t = 1.28
    jump_cached = measure_join_jump_db(proj, "host", closure_t, audio_cache=cache)
    jump_uncached = measure_join_jump_db(proj, "host", closure_t, audio_cache=None)
    assert jump_cached is not None and jump_uncached is not None
    assert jump_cached < 5.0
    assert abs(jump_uncached - jump_cached) <= 0.5

    risk_cached = assess_cut_risk(
        proj,
        "host",
        closure_t,
        closure_t + 0.4,
        defaults=defaults,
        options=CutRiskOptions(audio_cache=cache),
    )
    risk_uncached = assess_cut_risk(
        proj,
        "host",
        closure_t,
        closure_t + 0.4,
        defaults=defaults,
        options=CutRiskOptions(audio_cache=None),
    )
    assert risk_uncached == risk_cached
    assert risk_uncached.reasons == []

    # Resume-edge RMS inside a filled gate hole matches cached (not -200 dBFS).
    hole_t = 1.75
    edge_cached = _resume_edge_rms_db(proj, "host", hole_t, 0.0, 0.04, jump=cache.jump)
    edge_uncached = _resume_edge_rms_db(proj, "host", hole_t, 0.0, 0.04, jump=None)
    assert edge_cached is not None and edge_uncached is not None
    assert edge_uncached > -70.0
    assert abs(edge_uncached - edge_cached) <= 0.5

    # optimize_source_cut_range matches across cached primary, uncached primary, and equivalent
    # primary source_id (both cached and uncached).
    assert "src_primary" in proj.equivalent_source_ids("host", None)
    assert "src_secondary" not in proj.equivalent_source_ids("host", None)

    opt_cached = optimize_source_cut_range(
        proj, "host", 5.70, 5.82, force_enabled=True, audio_cache=cache, defaults=defaults
    )
    opt_uncached = optimize_source_cut_range(
        proj, "host", 5.70, 5.82, force_enabled=True, audio_cache=None, defaults=defaults
    )
    opt_equiv_cached = optimize_source_cut_range(
        proj,
        "host",
        5.70,
        5.82,
        force_enabled=True,
        audio_cache=cache,
        source_id="src_primary",
        defaults=defaults,
    )
    opt_equiv_uncached = optimize_source_cut_range(
        proj,
        "host",
        5.70,
        5.82,
        force_enabled=True,
        audio_cache=None,
        source_id="src_primary",
        defaults=defaults,
    )
    for variant in (opt_uncached, opt_equiv_cached, opt_equiv_uncached):
        assert variant.start == pytest.approx(opt_cached.start, abs=1e-6)
        assert variant.end == pytest.approx(opt_cached.end, abs=1e-6)
        assert (
            variant.details["trailing_energy_extended"]
            == opt_cached.details["trailing_energy_extended"]
        )
        assert (
            variant.details["absorb_trailing_silence"]
            == opt_cached.details["absorb_trailing_silence"]
        )
    assert opt_cached.details["trailing_energy_extended"] is False

    # Unrelated secondary source_id must NOT apply primary track gate fill.
    assert source_gate_fill_path(proj, "host", "src_secondary") is None
    sec_cache = source_audio_cache(proj, "host", "src_secondary")
    assert sec_cache.waveform.rms_db(hole_t, hole_t + 0.04) == pytest.approx(
        DIGITAL_SILENCE_DB, abs=0.5
    )
    primary_hole_rms = cache.waveform.rms_db(hole_t, hole_t + 0.04)
    assert primary_hole_rms is not None and primary_hole_rms > -70.0
    opt_secondary = optimize_source_cut_range(
        proj,
        "host",
        5.70,
        5.82,
        force_enabled=True,
        audio_cache=cache,
        source_id="src_secondary",
        defaults=defaults,
    )
    assert opt_secondary.details["trailing_energy_extended"] is True
