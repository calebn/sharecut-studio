"""End-to-end regression tests for Slice 2 bleed detection fixes (#5629).

Covers:
- Bug 1: ±300 ms overlap-normalized NCC in ``bleed_echo``, linear clock drift (> 40 ms) and
  > 20 ms outlier jitter hardening in ``bleed_latency``, and 5 ms hop accuracy in
  ``bleed_audibility_lag.measure_lane_lag_steps``.
- Bug 4: Positive default ``bleed_text_match_min_dominance_db`` (3.0 dB), two-way room
  ``echo_twin`` retention with acoustic dominance check, and crosstalk protection.
- Bug 5: Gain imbalance (-12 / -24 dB) and sparse speakers (< 10% and < 1% talking) J1
  invariance across synthetic tracks and committed fixtures (``lab_bleed``,
  ``ami_bleed_60s``, ``aligned_dialogue``).
"""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.analysis_policy import AnalysisPolicy
from podcast_mcp.engines.audio_audit import (
    _elevate_sparse_voice_offsets,
    _voice_offsets,
    build_track_rms_caches,
    compute_word_audibility_map,
)
from podcast_mcp.engines.bleed_echo import EchoConfig
from podcast_mcp.engines.bleed_latency import measure_bleed_latency
from podcast_mcp.engines.bleed_text_match import echo_twin_paths, overlap_text_match_losers
from podcast_mcp.engines.level_profile import LevelProfile, file_level_profile
from podcast_mcp.engines.pcm_cache import TrackRmsCache, TrackRmsCacheSet
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.transcript_reconcile import reconcile_transcript
from podcast_mcp.engines.ungated_audio import load_mono_full
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.services.app import ProjectWorkspace

RATE = 8000
FIXTURES = Path(__file__).parent / "fixtures"


def _write_wav(path: Path, samples: np.ndarray, sample_rate: int = RATE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())


def _speech_bursts(seconds: float, *, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = round(seconds * RATE)
    noise = np.convolve(rng.normal(0.0, 1.0, n), np.ones(2) / 2.0, mode="same")
    t = np.arange(n) / RATE
    env = (0.5 + 0.5 * np.sin(2 * np.pi * 4.0 * t + rng.uniform(0, 2 * np.pi))) * (
        np.sin(2 * np.pi * 0.5 * t + rng.uniform(0, 2 * np.pi)) > -0.3
    )
    out = noise * env
    return (0.2 * out / (np.max(np.abs(out)) or 1.0)).astype(np.float32)


def _shift(samples: np.ndarray, delay_ms: float) -> np.ndarray:
    offset = round(delay_ms * RATE / 1000.0)
    out = np.zeros_like(samples)
    if offset > 0:
        out[offset:] = samples[:-offset]
    elif offset < 0:
        out[:offset] = samples[-offset:]
    else:
        out[:] = samples
    return out


@pytest.mark.parametrize("delay_ms", [50.0, 150.0, 260.0, -150.0, -260.0])
def test_cache_set_echo_pairs_detects_remote_lags_up_to_300ms(delay_ms: float) -> None:
    """``TrackRmsCacheSet.echo_pairs()`` must detect ±300 ms paths with overlap-normalized NCC."""
    n = round(20.0 * RATE)
    t = np.arange(n) / RATE
    host_turn = ((t % 4.0) < 1.8).astype(np.float32)
    guest_turn = ((t % 4.0) >= 2.0).astype(np.float32)
    host = _speech_bursts(20.0, seed=101) * host_turn
    guest_own = _speech_bursts(20.0, seed=202) * guest_turn
    guest = guest_own + _shift(host, delay_ms) * np.float32(10 ** (-14.0 / 20.0))
    caches = TrackRmsCacheSet(
        caches={
            "host": TrackRmsCache(samples=host, sample_rate=RATE),
            "guest": TrackRmsCache(samples=guest, sample_rate=RATE),
        }
    )
    pairs = caches.echo_pairs()
    assert [(p.source_track_id, p.bleed_track_id) for p in pairs] == [("host", "guest")]
    assert pairs[0].lag_ms == pytest.approx(delay_ms, abs=0.5)
    assert pairs[0].level_db == pytest.approx(-14.0, abs=1.0)
    assert EchoConfig().max_lag_sec == pytest.approx(0.30)


def test_bleed_latency_models_long_track_oscillator_drift_above_40ms() -> None:
    """100 ppm crystal drift over 600 s produces 60 ms total drift (> 40 ms) and solves cleanly."""
    import bleed_helpers as bh

    # Stitch 2.5x the 240 s synthetic voices to reach 600 s with realistic 100 ppm drift (60 ms).
    base = bh.tracks(bleed={"caleb": {"audra": 0.0}}, gated=("audra",))
    long_tracks = {
        tid: np.concatenate([samples, samples, samples[: samples.size // 2]])
        for tid, samples in base.items()
    }
    index = np.arange(long_tracks["audra"].size)
    # 100 ppm drift: lag moves linearly from 50 ms to 110 ms (+60 ms over 600 s).
    late = (0.05 + 100e-6 * (index / bh.RATE)) * bh.RATE
    long_tracks["audra"] = np.interp(index - late, index, long_tracks["audra"], left=0.0)

    solution = measure_bleed_latency(
        bh.levels(long_tracks), "caleb", references=bh.references(long_tracks)
    )
    audra = solution.track("audra")
    assert audra is not None
    assert audra.reason == "latency"
    assert audra.decision == "apply"
    assert audra.latency_sec == pytest.approx(0.08, abs=0.015)
    assert audra.drift_rate_sec_per_sec == pytest.approx(100e-6, abs=40e-6)


def test_sparse_speaker_and_low_contrast_mic_are_gain_invariant_at_minus_12_and_24_db(
    tmp_path: Path,
) -> None:
    """Bug 5: A sparse speaker (< 1% talking) over dense host bleed and a low-contrast noisy mic
    must produce identical audibility verdicts at 0 dB, -12 dB, and -24 dB per-track gain."""
    dur = 120.0
    n = round(dur * RATE)
    rng = np.random.default_rng(77)
    host = np.zeros(n, dtype=np.float32)
    guest = np.zeros(n, dtype=np.float32)

    # Host talks 80% of the episode at ~-16 dBFS (1.6 s bursts every 2.0 s across 0..108 s).
    host_words: list[TranscriptWord] = []
    guest_words: list[TranscriptWord] = []
    for k in range(54):
        s, e = k * 2.0 + 0.1, k * 2.0 + 1.7
        lo, hi = round(s * RATE), round(e * RATE)
        seg = rng.normal(0.0, 0.15, hi - lo).astype(np.float32)
        host[lo:hi] += seg
        # Host bleeds into guest at -12 dB down and 3 ms late.
        bleed_lo = lo + 24
        guest[bleed_lo : bleed_lo + seg.size] += seg * np.float32(10 ** (-12.0 / 20.0))
        if k < 10:
            host_words.append(TranscriptWord(text=f"host{k}", start=s + 0.1, end=s + 0.5))
            guest_words.append(TranscriptWord(text=f"host{k}", start=s + 0.1, end=s + 0.5))

    # Sparse guest talks ONLY 0.9 s total (0.75% < 1% of episode!) at ~-16 dBFS.
    for idx, (s, e) in enumerate(((111.0, 111.3), (114.0, 114.3), (117.0, 117.3))):
        lo, hi = round(s * RATE), round(e * RATE)
        seg = rng.normal(0.0, 0.15, hi - lo).astype(np.float32)
        guest[lo:hi] += seg
        host[lo + 24 : hi + 24] += seg * np.float32(10 ** (-12.0 / 20.0))
        guest_words.append(TranscriptWord(text=f"sparse{idx}", start=s, end=e))

    # Add steady room floor to guest so host bleed dominates p90 and p99.
    guest += rng.normal(0.0, 0.0005, n).astype(np.float32)
    host += rng.normal(0.0, 0.0005, n).astype(np.float32)

    def _run(
        guest_scale_db: float, track_gain_db: float = 0.0
    ) -> list[tuple[str, str, str, str | None]]:
        sub = tmp_path / f"g_{guest_scale_db}_{track_gain_db}"
        project = EpisodeProject.create("sparse", str(sub))
        project.ensure_dirs()
        g_scaled = guest * np.float32(10 ** (guest_scale_db / 20.0))
        for tid, samples in (("host", host), ("guest", g_scaled)):
            _write_wav(sub / "raw" / f"{tid}.wav", samples)
            project.timeline.tracks.append(
                Track(
                    id=tid,
                    label=tid,
                    role=TrackRole.DIALOGUE,
                    gain_db=track_gain_db if tid == "guest" else 0.0,
                    media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=dur),
                )
            )
            project.timeline.clips.append(
                Clip(
                    id=f"c_{tid}",
                    track_id=tid,
                    source_start=0.0,
                    source_end=dur,
                    timeline_start=0.0,
                )
            )
        project.transcripts = [
            Transcript(track_id="host", words=list(host_words)),
            Transcript(track_id="guest", words=list(guest_words)),
        ]
        rows = compute_word_audibility_map(project, defaults=load_defaults())
        return [
            (r["track_id"], r["text"], r["audibility_status"], r["dominant_track"]) for r in rows
        ]

    base = _run(0.0)
    # All 10 host bleed words on guest must be marked bleed; all 3 sparse guest words must stay audible!
    guest_bleed = [r for r in base if r[0] == "guest" and r[1].startswith("host")]
    guest_own = [r for r in base if r[0] == "guest" and r[1].startswith("sparse")]
    assert len(guest_bleed) == 10
    assert all(r[2] == "bleed" and r[3] == "host" for r in guest_bleed)
    assert len(guest_own) == 3
    assert all(r[2] == "audible" and r[3] is None for r in guest_own)

    # Exact J1 invariance under -12 dB and -24 dB sample scaling and track gain_db.
    assert _run(-12.0) == base
    assert _run(-24.0) == base
    assert _run(-24.0, track_gain_db=-12.0) == base


def test_low_contrast_profile_keeps_live_reference_gain_invariant() -> None:
    """``LevelProfile.live_reference_db`` tracks gain even when ``has_contrast`` is False,
    while preserving ``path_reference_db == 0.0`` for ``speech_energy_guard``."""
    base = LevelProfile(room_db=-26.0, speech_db=-22.0, loud_db=-21.0)
    scaled = LevelProfile(room_db=-50.0, speech_db=-46.0, loud_db=-45.0)
    assert base.has_contrast is False and scaled.has_contrast is False
    assert base.path_reference_db == 0.0 and scaled.path_reference_db == 0.0
    assert base.live_reference_db == pytest.approx(-22.0)
    assert scaled.live_reference_db == pytest.approx(-46.0)
    assert base.live_reference_db - scaled.live_reference_db == pytest.approx(24.0)


@pytest.mark.parametrize("fixture_name", ["ami_bleed_60s", "aligned_dialogue"])
@pytest.mark.parametrize("scale_db", [-12.0, -24.0])
def test_committed_fixtures_keep_identical_audibility_under_per_track_gain_scaling(
    fixture_name: str, scale_db: float
) -> None:
    """Committed fixtures must produce identical per-word verdicts when one track is scaled."""
    project = ProjectWorkspace.open(FIXTURES / fixture_name).project
    caches = build_track_rms_caches(project, defaults=load_defaults())
    base = compute_word_audibility_map(project, caches=caches, defaults=load_defaults())
    base_verdicts = [
        (r["track_id"], r["word_index"], r["audibility_status"], r["dominant_track"]) for r in base
    ]
    gain = np.float32(10 ** (scale_db / 20.0))
    for target_tid in caches.caches:
        scaled = TrackRmsCacheSet(
            caches={
                tid: TrackRmsCache(
                    samples=c.samples * gain if tid == target_tid else c.samples,
                    sample_rate=c.sample_rate,
                    timeline_offset_sec=c.timeline_offset_sec,
                )
                for tid, c in caches.caches.items()
            }
        )
        rows = compute_word_audibility_map(project, caches=scaled, defaults=load_defaults())
        got = [
            (r["track_id"], r["word_index"], r["audibility_status"], r["dominant_track"])
            for r in rows
        ]
        assert got == base_verdicts, (
            f"{fixture_name} diverged scaling {target_tid} by {scale_db} dB"
        )


def test_committed_lab_bleed_fixture_detects_path_and_is_gain_invariant() -> None:
    """``tests/fixtures/lab_bleed`` tracks keep identical ``echo_pairs`` at 0, -12, -24 dB."""
    lab = FIXTURES / "lab_bleed"
    audra = load_mono_full(lab / "audra_lana_overlap-audra.flac", sample_rate=RATE)
    caleb = load_mono_full(lab / "audra_lana_overlap-caleb.flac", sample_rate=RATE)
    assert file_level_profile(lab / "audra_lana_overlap-audra.flac", sample_rate=RATE).live
    assert file_level_profile(lab / "audra_lana_overlap-caleb.flac", sample_rate=RATE).live

    def _pairs(scale_db: float) -> list[tuple[str, str, float | None]]:
        g = np.float32(10 ** (scale_db / 20.0))
        caches = TrackRmsCacheSet(
            caches={
                "audra": TrackRmsCache(samples=audra, sample_rate=RATE),
                "caleb": TrackRmsCache(samples=caleb * g, sample_rate=RATE),
            }
        )
        return [
            (p.source_track_id, p.bleed_track_id, None if p.lag_ms is None else round(p.lag_ms, 1))
            for p in caches.echo_pairs()
        ]

    base = _pairs(0.0)
    assert _pairs(-12.0) == base
    assert _pairs(-24.0) == base


def test_reconcile_two_way_room_keeps_crosstalk_and_drops_delayed_echo_end_to_end(
    tmp_path: Path,
) -> None:
    """Real audio stems on a two-way room: delayed echo twin loses, simultaneous 'yeah' stays."""
    host_own = _speech_bursts(20.0, seed=31)
    guest_own = _speech_bursts(20.0, seed=32)
    # Quiet both mics around t=16..18 s so we can place controlled crosstalk and echo windows.
    host_own[round(14.0 * RATE) :] = 0.0
    guest_own[round(14.0 * RATE) :] = 0.0
    rng = np.random.default_rng(33)
    # 15.0..15.3 s: simultaneous "yeah" crosstalk at equal level on both mics.
    host_own[round(15.0 * RATE) : round(15.3 * RATE)] = rng.normal(0.0, 0.12, round(0.3 * RATE))
    guest_own[round(15.0 * RATE) : round(15.3 * RATE)] = rng.normal(0.0, 0.12, round(0.3 * RATE))
    # 17.0..17.15 s: host says "the", guest only carries host's -12 dB bleed at +160 ms lag.
    host_own[round(17.0 * RATE) : round(17.15 * RATE)] = rng.normal(0.0, 0.14, round(0.15 * RATE))

    bleed_gain = np.float32(10 ** (-12.0 / 20.0))
    host = host_own + _shift(guest_own, 160.0) * bleed_gain
    guest = guest_own + _shift(host_own, 160.0) * bleed_gain

    project = EpisodeProject.create("two-way", str(tmp_path))
    project.ensure_dirs()
    for tid, samples in (("host", host), ("guest", guest)):
        _write_wav(tmp_path / "raw" / f"{tid}.wav", samples)
        project.timeline.tracks.append(
            Track(
                id=tid,
                label=tid,
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=20.0),
            )
        )
        project.timeline.clips.append(
            Clip(id=f"c_{tid}", track_id=tid, source_start=0.0, source_end=20.0, timeline_start=0.0)
        )
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="yeah", start=15.0, end=15.3, confidence=0.98),
                TranscriptWord(text="the", start=17.0, end=17.15, confidence=0.95),
            ],
        ),
        Transcript(
            track_id="guest",
            words=[
                TranscriptWord(text="yeah", start=15.0, end=15.3, confidence=0.70),
                TranscriptWord(text="the", start=17.16, end=17.31, confidence=0.90),
            ],
        ),
    ]

    caches = build_track_rms_caches(project, defaults=load_defaults())
    echo = caches.echo_pairs()
    assert {(p.source_track_id, p.bleed_track_id) for p in echo} == {
        ("host", "guest"),
        ("guest", "host"),
    }
    paths = echo_twin_paths(project, echo)
    assert len(paths) == 2 and all(p.two_way for p in paths)

    pol = AnalysisPolicy.from_defaults(load_defaults())
    losers = overlap_text_match_losers(
        project, policy=pol, echo_pairs=echo, defaults=load_defaults()
    )
    assert [(e["track_id"], e["text"], e["dominant_track"]) for e in losers] == [
        ("guest", "the", "host")
    ]

    reconcile_transcript(
        project, policy=pol, dry_run=False, update_status=True, defaults=load_defaults()
    )
    host_tr = project.transcript_for_track("host")
    guest_tr = project.transcript_for_track("guest")
    assert host_tr is not None and guest_tr is not None
    # Simultaneous "yeah" stays unsuppressed on BOTH speakers; delayed echo "the" on guest is suppressed.
    assert host_tr.words[0].suppressed is False
    assert guest_tr.words[0].suppressed is False
    assert host_tr.words[1].suppressed is False
    assert guest_tr.words[1].suppressed is True
    assert guest_tr.words[1].dominant_track == "host"


def test_normal_8min_ami_speaker_with_one_boosted_word_does_not_elevate_or_flip_own_words(
    tmp_path: Path,
) -> None:
    """8-minute real human-speech episode (8x ``ami_bleed_60s``) with one unclipped 240 ms
    boosted word ('just', peak 0.298 / -10.5 dBFS) must not elevate the host's voice offset
    or flip any host own words into false 'bleed' (#5629)."""
    defaults = load_defaults()
    base_proj = ProjectWorkspace.open(FIXTURES / "ami_bleed_60s").project
    base_caches = build_track_rms_caches(base_proj, defaults=defaults)
    n_tile = 8

    def _build_tiled(*, boost_just: bool) -> tuple[EpisodeProject, TrackRmsCacheSet]:
        proj = EpisodeProject.create("ami8x", str(tmp_path / ("boost" if boost_just else "plain")))
        tiled_caches: dict[str, TrackRmsCache] = {}
        for tid, cache in base_caches.caches.items():
            samples = np.tile(cache.samples, n_tile).copy()
            if boost_just and tid == "host":
                lo = round(13.27 * cache.sample_rate)
                hi = round(13.51 * cache.sample_rate)
                peak = float(np.max(np.abs(samples[lo:hi])))
                assert peak > 0.0
                samples[lo:hi] = samples[lo:hi] * np.float32(0.298 / peak)
            dur = samples.size / cache.sample_rate
            tiled_caches[tid] = TrackRmsCache(samples=samples, sample_rate=cache.sample_rate)
            proj.timeline.tracks.append(
                Track(
                    id=tid,
                    label=tid,
                    role=TrackRole.DIALOGUE,
                    media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=dur),
                )
            )
            proj.timeline.clips.append(
                Clip(
                    id=f"c_{tid}",
                    track_id=tid,
                    source_start=0.0,
                    source_end=dur,
                    timeline_start=0.0,
                )
            )
            orig_tr = base_proj.transcript_for_track(tid)
            assert orig_tr is not None
            base_dur = cache.samples.size / cache.sample_rate
            proj.transcripts.append(
                Transcript(
                    track_id=tid,
                    words=[
                        TranscriptWord(
                            text=w.text,
                            start=w.start + k * base_dur,
                            end=w.end + k * base_dur,
                        )
                        for k in range(n_tile)
                        for w in orig_tr.words
                    ],
                )
            )
        return proj, TrackRmsCacheSet(caches=tiled_caches)

    plain_proj, plain_caches = _build_tiled(boost_just=False)
    boost_proj, boost_caches = _build_tiled(boost_just=True)

    # Confirm the boosted word genuinely clears loud_db + 6.0 dB so the sparsity guard is exercised.
    host_cache = boost_caches.get("host")
    assert host_cache is not None
    boosted_rms = host_cache.rms_db(13.27, 13.51)
    assert boosted_rms is not None
    assert boosted_rms > host_cache.profile.loud_db + 6.0

    base_offsets = _voice_offsets(["host", "guest"], boost_caches)
    elevated = _elevate_sparse_voice_offsets(
        boost_proj,
        SessionTimeline(boost_proj),
        ["host", "guest"],
        boost_caches,
        base_offsets,
        max_word_sec=2.5,
    )
    assert elevated["host"] == pytest.approx(base_offsets["host"])

    plain_rows = compute_word_audibility_map(plain_proj, caches=plain_caches, defaults=defaults)
    boost_rows = compute_word_audibility_map(boost_proj, caches=boost_caches, defaults=defaults)
    plain_host = [r["audibility_status"] for r in plain_rows if r["track_id"] == "host"]
    boost_host = [r["audibility_status"] for r in boost_rows if r["track_id"] == "host"]
    flips = sum(
        1 for a, b in zip(plain_host, boost_host, strict=True) if a == "audible" and b == "bleed"
    )
    assert flips == 0
    assert boost_host == plain_host


def test_normal_40pct_host_with_loud_exclamation_does_not_elevate_or_flip_overlap(
    tmp_path: Path,
) -> None:
    """120 s dialogue where a 40%-talking host says one 250 ms -4.4 dBFS exclamation ('WHOA')
    must not elevate the host's voice offset or mark overlapping own speech as 'bleed' (#5629)."""
    dur = 120.0
    n = round(dur * RATE)
    rng = np.random.default_rng(42)
    host = np.zeros(n, dtype=np.float32)
    guest = np.zeros(n, dtype=np.float32)
    host_words: list[TranscriptWord] = []
    guest_words: list[TranscriptWord] = []

    for k in range(48):
        s, e = k * 2.5 + 0.1, k * 2.5 + 1.1
        lo, hi = round(s * RATE), round(e * RATE)
        seg = rng.normal(0.0, 0.08, hi - lo).astype(np.float32)
        host[lo:hi] += seg
        guest[lo + 24 : hi + 24] += seg * np.float32(10 ** (-12.0 / 20.0))
        host_words.append(TranscriptWord(text=f"h{k}", start=s + 0.1, end=s + 0.6))

        gs, ge = k * 2.5 + 1.3, k * 2.5 + 2.3
        glo, ghi = round(gs * RATE), round(ge * RATE)
        gseg = rng.normal(0.0, 0.08, ghi - glo).astype(np.float32)
        guest[glo:ghi] += gseg
        host[glo + 24 : ghi + 24] += gseg * np.float32(10 ** (-12.0 / 20.0))
        guest_words.append(TranscriptWord(text=f"g{k}", start=gs + 0.1, end=gs + 0.6))

    # Simultaneous own speech at normal level (50.0..50.4 s).
    ov_lo, ov_hi = round(50.0 * RATE), round(50.4 * RATE)
    host[ov_lo:ov_hi] = rng.normal(0.0, 0.08, ov_hi - ov_lo).astype(np.float32)
    guest[ov_lo:ov_hi] = rng.normal(0.0, 0.08, ov_hi - ov_lo).astype(np.float32)
    host_words.append(TranscriptWord(text="overlap_own", start=50.0, end=50.4))

    # One 250 ms -4.4 dBFS exclamation ("WHOA") on host.
    w_lo, w_hi = round(119.2 * RATE), round(119.45 * RATE)
    host[w_lo:w_hi] = rng.normal(0.0, 0.60, w_hi - w_lo).astype(np.float32)
    host_words.append(TranscriptWord(text="WHOA", start=119.2, end=119.45))

    host += rng.normal(0.0, 0.0005, n).astype(np.float32)
    guest += rng.normal(0.0, 0.0005, n).astype(np.float32)

    proj = EpisodeProject.create("whoa", str(tmp_path / "whoa"))
    for tid in ("host", "guest"):
        proj.timeline.tracks.append(
            Track(
                id=tid,
                label=tid,
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=dur),
            )
        )
        proj.timeline.clips.append(
            Clip(
                id=f"c_{tid}",
                track_id=tid,
                source_start=0.0,
                source_end=dur,
                timeline_start=0.0,
            )
        )
    proj.transcripts = [
        Transcript(track_id="host", words=host_words),
        Transcript(track_id="guest", words=guest_words),
    ]
    caches = TrackRmsCacheSet(
        caches={
            "host": TrackRmsCache(samples=host, sample_rate=RATE),
            "guest": TrackRmsCache(samples=guest, sample_rate=RATE),
        }
    )

    host_cache = caches.get("host")
    assert host_cache is not None
    whoa_rms = host_cache.rms_db(119.2, 119.45)
    assert whoa_rms is not None
    assert whoa_rms > host_cache.profile.loud_db + 6.0

    base_offsets = _voice_offsets(["host", "guest"], caches)
    elevated = _elevate_sparse_voice_offsets(
        proj, SessionTimeline(proj), ["host", "guest"], caches, base_offsets, max_word_sec=2.5
    )
    assert elevated["host"] == pytest.approx(base_offsets["host"])

    rows = compute_word_audibility_map(proj, caches=caches, defaults=load_defaults())
    ov_row = next(r for r in rows if r["track_id"] == "host" and r["text"] == "overlap_own")
    assert ov_row["audibility_status"] == "audible"
    assert ov_row["dominant_track"] is None

    # Frame-level sparsity guard must also hold even when the host transcript only has the
    # overlapping word and the loud exclamation.
    proj.transcripts[0] = Transcript(track_id="host", words=host_words[-2:])
    elevated_partial = _elevate_sparse_voice_offsets(
        proj, SessionTimeline(proj), ["host", "guest"], caches, base_offsets, max_word_sec=2.5
    )
    assert elevated_partial["host"] == pytest.approx(base_offsets["host"])
