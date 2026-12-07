"""Acceptance tests for #5584: gain-invariant boundary snapping, word-margin ceiling,
post-fade 48 kHz click discrimination, room-floor reporting, pacing metadata parity,
and cached track-local join calibration."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import join_continuity
from podcast_mcp.edits.audio_cache import decode_track, track_level_profile
from podcast_mcp.edits.cut_safety import assess_proposed_cut
from podcast_mcp.edits.inaudible_cuts import (
    InaudibleCutConfig,
    _snap_boundary_to_waveform,
    optimize_source_cut_range,
)
from podcast_mcp.edits.join_continuity import (
    JoinContinuityConfig,
    assess_existing_join,
    score_splice_samples,
)
from podcast_mcp.edits.join_cost_spectral import late_energy_ratio
from podcast_mcp.edits.tighten import analyze_fillers_and_pauses
from podcast_mcp.engines.level_profile import file_level_profile
from podcast_mcp.models import (
    Clip,
    ClipJoinMode,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)

SR_48K = 48_000


def _write_wav_24bit(path: Path, samples: np.ndarray, sr: int = SR_48K) -> None:
    """Write mono 24-bit PCM WAV so -30 dBFS scaling stays free of 16-bit quantization floor."""
    path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(samples, -0.9999, 0.9999)
    ints = np.rint(clipped * 8_388_607.0).astype("<i4")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(3)
        handle.setframerate(sr)
        handle.writeframes(ints.view(np.uint8).reshape(-1, 4)[:, :3].tobytes())


def _harmonic_voice(
    n: int, *, sr: int = SR_48K, f0: float = 140.0, level_db: float = -18.0
) -> np.ndarray:
    t = np.arange(n, dtype=np.float64) / sr
    wave_sig = sum(np.sin(2.0 * np.pi * f0 * k * t) / k for k in range(1, 8))
    rms = float(np.sqrt(np.mean(wave_sig * wave_sig)) + 1e-12)
    return wave_sig / rms * (10.0 ** (level_db / 20.0))


def _make_project(
    tmp_path: Path,
    audio: np.ndarray,
    *,
    words: list[TranscriptWord] | None = None,
    clips: list[Clip] | None = None,
    sr: int = SR_48K,
) -> EpisodeProject:
    raw_wav = tmp_path / "raw" / "host.wav"
    _write_wav_24bit(raw_wav, audio, sr=sr)
    duration = float(audio.size) / sr
    project = EpisodeProject.create("fix-5584", str(tmp_path))
    project.ensure_dirs()
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=duration),
        )
    ]
    project.clips = clips or [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=duration, timeline_start=0.0)
    ]
    if words is not None:
        project.transcripts = [Transcript(track_id="host", words=words)]
    path = save_project(project)
    return load_project(path)


def test_word_margin_ceiling_blocks_trailing_extend_into_next_word(tmp_path: Path) -> None:
    """48 kHz fixture with loud trailing tail directly abutting next kept word (< 50 ms gap):
    optimize_source_cut_range must NEVER extend end past next_word.start - min_word_margin_ms."""
    rng = np.random.default_rng(101)
    audio = rng.normal(0.0, 10.0 ** (-58.0 / 20.0), int(4.0 * SR_48K))
    # Previous kept word "so" (0.30-0.65), filler "um" (1.00-1.30), loud breath/tail running
    # right through the 35 ms gap (1.30-1.335) into the next kept word "really" (1.335-1.85).
    for s, e, db in ((0.30, 0.65, -18.0), (1.00, 1.335, -17.0), (1.335, 1.85, -16.0)):
        lo, hi = int(s * SR_48K), int(e * SR_48K)
        audio[lo:hi] += _harmonic_voice(hi - lo, level_db=db)
    words = [
        TranscriptWord(text="so", start=0.30, end=0.65),
        TranscriptWord(text="um", start=1.00, end=1.30),
        TranscriptWord(text="really", start=1.335, end=1.85),
    ]
    project = _make_project(tmp_path, audio, words=words)
    defaults = load_defaults()
    for margin_ms in (5, 12, 20):
        cfg = InaudibleCutConfig(
            enabled=True,
            min_word_margin_ms=margin_ms,
            trailing_energy_extend_ms=350,
            absorb_trailing_silence=True,
        )
        opt = optimize_source_cut_range(project, "host", 1.00, 1.30, config=cfg, defaults=defaults)
        ceiling = 1.335 - (margin_ms / 1000.0)
        assert opt.end <= ceiling + 1e-9, (
            f"end={opt.end:.6f} crossed next_word ceiling={ceiling:.6f} for margin={margin_ms} ms"
        )
        assert opt.end > opt.start


def test_snap_boundary_is_gain_invariant_between_minus30_and_minus6_dbfs(tmp_path: Path) -> None:
    """Scaling an identical 48 kHz waveform to -30 dBFS vs -6 dBFS must select the exact same
    snapped boundary timestamp within +-1 ms."""
    rng = np.random.default_rng(202)
    n = int(2.0 * SR_48K)
    base = rng.normal(0.0, 10.0 ** (-40.0 / 20.0), n)
    # Speech decaying into a quiet inter-word trough around 0.995-1.015 s, then rising again.
    s0, s1 = int(0.40 * SR_48K), int(0.99 * SR_48K)
    base[s0:s1] += _harmonic_voice(s1 - s0, f0=125.0, level_db=0.0)
    t_decay = np.linspace(1.0, 0.02, int(0.015 * SR_48K))
    base[s1 : s1 + t_decay.size] += _harmonic_voice(t_decay.size, f0=125.0, level_db=0.0) * t_decay
    s2, s3 = int(1.02 * SR_48K), int(1.60 * SR_48K)
    base[s2:s3] += _harmonic_voice(s3 - s2, f0=125.0, level_db=0.0)

    # Normalize active speech to 0 dBFS, then scale identically to -30 dBFS and -6 dBFS.
    speech_rms = float(np.sqrt(np.mean(base[s0:s1] ** 2)))
    unit = base / speech_rms
    quiet_path = tmp_path / "quiet_m30.wav"
    hot_path = tmp_path / "hot_m6.wav"
    _write_wav_24bit(quiet_path, unit * (10.0 ** (-30.0 / 20.0)))
    _write_wav_24bit(hot_path, unit * (10.0 ** (-6.0 / 20.0)))

    cfg = InaudibleCutConfig(search_window_ms=40)
    prof_quiet = file_level_profile(quiet_path)
    prof_hot = file_level_profile(hot_path)

    t_quiet = _snap_boundary_to_waveform(
        quiet_path, 1.00, config=cfg, speech_rms=prof_quiet.speech_rms
    )
    t_hot = _snap_boundary_to_waveform(hot_path, 1.00, config=cfg, speech_rms=prof_hot.speech_rms)
    assert abs(t_quiet - t_hot) <= 0.001, f"quiet={t_quiet:.6f} vs hot={t_hot:.6f}"

    # Window-RMS fallback (speech_rms=None) must also be strictly gain-invariant.
    t_quiet_fb = _snap_boundary_to_waveform(quiet_path, 1.00, config=cfg)
    t_hot_fb = _snap_boundary_to_waveform(hot_path, 1.00, config=cfg)
    assert abs(t_quiet_fb - t_hot_fb) <= 0.001, (
        f"quiet_fb={t_quiet_fb:.6f} vs hot_fb={t_hot_fb:.6f}"
    )


def test_post_fade_48khz_click_flags_unfaded_step_and_passes_crossfaded_plosive(
    tmp_path: Path,
) -> None:
    """At 48 kHz, join_continuity must flag (a) an un-faded DC/phase step click (join_in_mode=cut)
    and pass (b) a cleanly crossfaded /t/ plosive word onset (join_in_mode=crossfade)."""
    rng = np.random.default_rng(303)
    n_total = int(3.0 * SR_48K)

    # (a) Real un-faded DC + 180-deg phase step at source splice 1.0 -> 2.0
    step_audio = rng.normal(0.0, 10.0 ** (-50.0 / 20.0), n_total)
    n_seg = int(0.8 * SR_48K)
    t_seg = np.arange(n_seg, dtype=np.float64) / SR_48K
    step_audio[int(0.2 * SR_48K) : int(1.0 * SR_48K)] += (
        0.18 * np.cos(2.0 * np.pi * 150.0 * (t_seg - t_seg[-1])) + 0.22
    )
    step_audio[int(2.0 * SR_48K) : int(2.8 * SR_48K)] += (
        -0.18 * np.cos(2.0 * np.pi * 150.0 * t_seg) - 0.22
    )
    proj_step = _make_project(
        tmp_path / "step",
        step_audio,
        clips=[
            Clip(
                id="c1",
                track_id="host",
                source_start=0.2,
                source_end=1.0,
                timeline_start=0.0,
                fade_out_ms=0,
                join_in_mode=ClipJoinMode.CUT,
            ),
            Clip(
                id="c2",
                track_id="host",
                source_start=2.0,
                source_end=2.8,
                timeline_start=0.8,
                fade_in_ms=0,
                join_in_mode=ClipJoinMode.CUT,
            ),
        ],
    )
    cfg = JoinContinuityConfig(calibrate=False, force_review_multi_hot=False, edge_tolerance_ms=0.0)
    rep_step = assess_existing_join(
        proj_step, "host", 0.8, timebase="timeline", config=cfg, defaults=load_defaults()
    )
    hires_step = [h for h in rep_step.detectors if h.name == "click_hires"]
    assert hires_step and hires_step[0].score >= 0.8
    assert rep_step.verdict != "pass"

    # (b) Cleanly crossfaded /t/ plosive word onset at 48 kHz
    plosive_audio = rng.normal(0.0, 10.0 ** (-52.0 / 20.0), n_total)
    # Left segment: steady quiet room tail; right segment: 5 ms /t/ burst then voiced vowel
    t_start = int(2.0 * SR_48K)
    burst_n = int(0.005 * SR_48K)
    burst = 0.30 * rng.normal(0.0, 1.0, burst_n) * np.exp(-np.arange(burst_n) / (0.0015 * SR_48K))
    plosive_audio[t_start : t_start + burst_n] += burst
    vowel_n = int(0.5 * SR_48K)
    plosive_audio[t_start + burst_n : t_start + burst_n + vowel_n] += _harmonic_voice(
        vowel_n, f0=150.0, level_db=-18.0
    )

    # Direct 48 kHz post-fade vs pre-fade check on the exact splice samples
    left_48k = plosive_audio[int(0.95 * SR_48K) : int(1.0 * SR_48K)]
    right_48k = plosive_audio[t_start : t_start + int(0.05 * SR_48K)]
    _, hits_cut = score_splice_samples(
        left_48k, right_48k, sample_rate=SR_48K, config=cfg, join_in_mode="cut", fade_ms=0.0
    )
    _, hits_xfade = score_splice_samples(
        left_48k, right_48k, sample_rate=SR_48K, config=cfg, join_in_mode="crossfade", fade_ms=15.0
    )
    click_cut = next(h for h in hits_cut if h.name == "click")
    click_xfade = next(h for h in hits_xfade if h.name == "click")
    assert click_cut.score >= 0.7
    assert click_xfade.score < 0.25

    proj_plosive = _make_project(
        tmp_path / "plosive",
        plosive_audio,
        clips=[
            Clip(
                id="c1",
                track_id="host",
                source_start=0.2,
                source_end=1.0,
                timeline_start=0.0,
                fade_out_ms=15,
                join_in_mode=ClipJoinMode.CROSSFADE,
            ),
            Clip(
                id="c2",
                track_id="host",
                source_start=2.0,
                source_end=2.8,
                timeline_start=0.8,
                fade_in_ms=15,
                join_in_mode=ClipJoinMode.CROSSFADE,
            ),
        ],
    )
    rep_plosive = assess_existing_join(
        proj_plosive, "host", 0.8, timebase="timeline", config=cfg, defaults=load_defaults()
    )
    assert not any(h.name == "click_hires" for h in rep_plosive.detectors)
    plosive_click = next(h for h in rep_plosive.detectors if h.name == "click")
    assert plosive_click.score < 0.25

    # Consonant-to-vowel ramp must not be penalized by late_energy_ratio.
    consonant = rng.normal(0.0, 0.015, int(0.05 * SR_48K))
    vowel = _harmonic_voice(int(0.15 * SR_48K), f0=140.0, level_db=-16.0)
    assert late_energy_ratio(np.concatenate([consonant, vowel]), SR_48K) == 0.0


def test_noise_floor_reports_track_room_db_on_active_speech_join(tmp_path: Path) -> None:
    """On an active-speech join, join_continuity reports track LevelProfile.room_db within +-2 dB
    rather than the 3-frame active-speech RMS dip."""
    rng = np.random.default_rng(404)
    target_room_db = -58.0
    # Synthesize speech-band room hum/noise at -58 dBFS (survives 48 kHz -> 16 kHz decimation)
    # plus active speech bursts at -18 dBFS.
    t_all = np.arange(int(6.0 * SR_48K), dtype=np.float64) / SR_48K
    room_raw = (
        rng.normal(0.0, 1.0, t_all.size) * 0.25
        + np.sin(2.0 * np.pi * 60.0 * t_all)
        + 0.5 * np.sin(2.0 * np.pi * 180.0 * t_all)
    )
    room_rms = float(np.sqrt(np.mean(room_raw * room_raw)))
    audio = room_raw / room_rms * (10.0 ** (target_room_db / 20.0))
    for s, e in ((0.5, 2.0), (3.0, 4.5)):
        lo, hi = int(s * SR_48K), int(e * SR_48K)
        audio[lo:hi] += _harmonic_voice(hi - lo, f0=145.0, level_db=-18.0)

    project = _make_project(
        tmp_path,
        audio,
        clips=[
            Clip(id="c1", track_id="host", source_start=0.0, source_end=1.5, timeline_start=0.0),
            Clip(id="c2", track_id="host", source_start=3.5, source_end=5.0, timeline_start=1.5),
        ],
    )
    profile = track_level_profile(project, "host")
    assert abs(profile.room_db - target_room_db) <= 2.0

    cfg = JoinContinuityConfig(calibrate=False)
    rep = assess_existing_join(
        project, "host", 1.5, timebase="timeline", config=cfg, defaults=load_defaults()
    )
    nf_hit = next(h for h in rep.detectors if h.name == "noise_floor")
    assert rep.noise_floor_db is not None
    assert abs(rep.noise_floor_db - profile.room_db) <= 0.5
    assert abs(rep.noise_floor_db - target_room_db) <= 2.0
    assert nf_hit.detail["noise_floor_db"] == pytest.approx(rep.noise_floor_db)
    assert nf_hit.detail["floor_delta_db"] == 0.0

    proposed = assess_proposed_cut(
        project, "host", 1.5, 3.5, timebase="source", config=cfg, defaults=load_defaults()
    )
    assert proposed.noise_floor_db is not None
    assert abs(proposed.noise_floor_db - profile.room_db) <= 0.5
    assert abs(proposed.noise_floor_db - target_room_db) <= 2.0


def test_pacing_metadata_parity_and_cached_track_baseline_calibration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify (1) filler_room_tone_replace=True updates boundary confidence & mode for the final
    anchored span, and (2) assess_proposed_cut computes track-local calibration once per cache."""
    rng = np.random.default_rng(505)
    audio = rng.normal(0.0, 10.0 ** (-62.0 / 20.0), int(8.0 * SR_48K))
    for s, e, db in ((1.0, 1.2, -18.0), (1.5, 1.7, -20.0), (2.5, 2.8, -18.0), (4.5, 6.0, -18.0)):
        lo, hi = int(s * SR_48K), int(e * SR_48K)
        audio[lo:hi] += _harmonic_voice(hi - lo, f0=140.0, level_db=db)
    words = [
        TranscriptWord(text="And", start=1.0, end=1.2, confidence=0.95),
        TranscriptWord(text="um", start=1.5, end=1.7, confidence=0.95),
        TranscriptWord(text="really", start=2.5, end=2.8, confidence=0.95),
        TranscriptWord(text="good", start=4.5, end=6.0, confidence=0.95),
    ]
    project = _make_project(tmp_path, audio, words=words)

    # 1) Pacing metadata parity on filler_room_tone_replace=True
    defaults = load_defaults()
    defaults["tighten"]["edit_mode"] = "ripple"
    defaults["tighten"]["filler_words"] = ["um"]
    defaults["tighten"]["discourse_markers"] = []
    defaults["tighten"]["isolated_filler_candidates"] = True
    defaults["tighten"]["filler_room_tone_replace"] = True
    defaults["tighten"]["min_gap_after_filler_sec"] = 0.28
    defaults["tighten"]["max_pause_sec"] = 99.0
    defaults["tighten"]["breath_handling"]["enabled"] = False
    analyze_fillers_and_pauses(project, project.transcripts[0], defaults)

    filler_decisions = [d for d in project.edit_decisions if d.reason.startswith("filler:um")]
    assert len(filler_decisions) == 1
    dec = filler_decisions[0]
    assert dec.replace_gap_sec is not None and dec.replace_gap_sec >= 0.28
    # Pacing re-anchored the span well outside [1.5, 1.7] across the hesitation air.
    assert dec.end - dec.start > 0.7
    assert dec.boundary_mode is not None and "+pacing_reanchor" in dec.boundary_mode
    assert dec.cut_confidence is not None and 0.0 <= dec.cut_confidence < 1.0

    # 2) Cached track-local baseline calibration runs once per TrackAudioCache
    cache = decode_track(tmp_path / "raw" / "host.wav")
    calls = 0
    real_baseline = join_continuity._natural_baseline_p95

    def counted_baseline(samples: np.ndarray, sr: int, cfg: JoinContinuityConfig) -> float | None:
        nonlocal calls
        calls += 1
        return real_baseline(samples, sr, cfg)

    monkeypatch.setattr(join_continuity, "_natural_baseline_p95", counted_baseline)
    cal_cfg = JoinContinuityConfig(calibrate=True, sample_rate=16_000)
    reports = [
        assess_proposed_cut(
            project,
            "host",
            s,
            e,
            timebase="source",
            config=cal_cfg,
            defaults=defaults,
            audio_caches={"host": cache},
        )
        for s, e in ((1.1, 1.6), (1.6, 2.6), (2.6, 4.6))
    ]
    assert calls == 1
    assert all(r.calibrated for r in reports)
    assert all(r.natural_p95 is not None for r in reports)
    assert reports[0].natural_p95 == reports[1].natural_p95 == reports[2].natural_p95


def test_boundary_snap_preserves_center_on_silence_or_tone_and_never_chews_prev_word(
    tmp_path: Path,
) -> None:
    """Padded envelope snapping must not drift -40 ms on constant tone or digital silence,
    and optimize_source_cut_range must not snap start backwards into a preceding kept word."""
    t = np.arange(int(2.0 * SR_48K), dtype=np.float64) / SR_48K
    tone = 0.25 * np.sin(2.0 * np.pi * 440.0 * t)
    tone_path = tmp_path / "tone.wav"
    _write_wav_24bit(tone_path, tone)
    cfg = InaudibleCutConfig(search_window_ms=40)
    assert _snap_boundary_to_waveform(tone_path, 0.7, config=cfg) == pytest.approx(0.7, abs=1e-4)

    silence_path = tmp_path / "silence.wav"
    _write_wav_24bit(silence_path, np.zeros(int(2.0 * SR_48K), dtype=np.float64))
    assert _snap_boundary_to_waveform(silence_path, 0.7, config=cfg) == pytest.approx(0.7, abs=1e-9)

    rng = np.random.default_rng(606)
    noise = rng.normal(0.0, 10.0 ** (-58.0 / 20.0), int(3.0 * SR_48K))
    words = [
        TranscriptWord(text="hello", start=0.0, end=0.5),
        TranscriptWord(text="world", start=2.0, end=2.5),
    ]
    project = _make_project(tmp_path / "prev_word", noise, words=words)
    opt = optimize_source_cut_range(
        project, "host", 0.5, 1.65, config=cfg, defaults=load_defaults()
    )
    assert opt.start >= 0.5 - 1e-9

    # Mostly-silent gated track must not calibrate against a degenerate 0.0 natural_p95.
    gated = np.zeros(int(5.0 * SR_48K), dtype=np.float64)
    lo, hi = int(0.5 * SR_48K), int(0.7 * SR_48K)
    gated[lo:hi] = _harmonic_voice(hi - lo, f0=140.0, level_db=-18.0)
    gated_proj = _make_project(tmp_path / "gated", gated)
    gated_cache = decode_track(tmp_path / "gated" / "raw" / "host.wav")
    assert (
        join_continuity._natural_baseline_p95(
            gated_cache.waveform.samples,
            gated_cache.waveform.sample_rate,
            JoinContinuityConfig(calibrate=True).at_levels(gated_cache.profile),
        )
        is None
    )
    assert gated_proj.tracks[0].id == "host"


def test_pacing_reanchor_coalesces_adjacent_fillers_and_nl_cuts_without_tagging_pauses(
    tmp_path: Path,
) -> None:
    """+pacing_reanchor must coalesce with base boundary_mode on adjacent fillers and NL cuts,
    and pure pause trims must never receive +pacing_reanchor."""
    from podcast_mcp.edits.cut_application import approve_edits
    from podcast_mcp.edits.tighten.propose import propose_tighten_edits
    from podcast_mcp.edits.transcript_cuts import add_remove_decision, coalesce_edits
    from podcast_mcp.models import CutIntent

    rng = np.random.default_rng(707)
    n = int(9.0 * SR_48K)
    samples = rng.normal(0.0, 10.0 ** (-56.0 / 20.0), n)
    spans = [
        ("hello", 0.10, 0.45),
        ("okay", 3.10, 3.45),
        ("um", 5.60, 5.80),
        ("uh", 5.85, 6.05),
        ("world", 6.55, 7.00),
    ]
    for _text, s, e in spans:
        lo, hi = int(s * SR_48K), int(e * SR_48K)
        samples[lo:hi] += _harmonic_voice(hi - lo, f0=155.0, level_db=-16.0)
    words = [TranscriptWord(text=t, start=s, end=e) for t, s, e in spans]
    project = _make_project(tmp_path / "coalesce", samples, words=words)
    defaults = load_defaults()
    defaults["tighten"]["breath_handling"]["enabled"] = False
    defaults["tighten"]["filler_room_tone_replace"] = True

    proposal = propose_tighten_edits(project, defaults, replace_existing=True)
    pause_decisions = [d for d in proposal.decisions if d.reason.startswith("pause:")]
    assert pause_decisions
    assert all("+pacing_reanchor" not in (d.boundary_mode or "") for d in pause_decisions), [
        d.boundary_mode for d in pause_decisions
    ]

    filler_decisions = [d for d in proposal.decisions if d.reason.startswith("filler:")]
    # Adjacent "um" (unexpanded after >2s pause) + "uh" (expanded) must coalesce into 1 cut.
    assert len(filler_decisions) == 1
    assert filler_decisions[0].boundary_mode is not None
    assert "+pacing_reanchor" in filler_decisions[0].boundary_mode

    # Overlapping NL remove decision with base boundary_mode must coalesce cleanly and approve.
    nl_project = _make_project(tmp_path / "nl_overlap", samples, words=words)
    propose_tighten_edits(nl_project, defaults, replace_existing=True)
    fillers = [d for d in nl_project.edit_decisions if d.reason.startswith("filler:")]
    assert len(fillers) == 1
    nl_dec = add_remove_decision(
        nl_project,
        "host",
        5.65,
        6.00,
        reason="nl:test",
        defaults=defaults,
        use_inaudible_opt=True,
    )
    assert nl_dec.id
    coalesce_edits(nl_project, defaults=defaults)
    pending_fillers = [
        d for d in nl_project.edit_decisions if not d.applied and d.start >= 5.3 and d.end <= 6.7
    ]
    assert len(pending_fillers) == 1
    pending_fillers[0].boundary_intent = CutIntent.HUMAN_BOUNDARIES
    applied = approve_edits(
        nl_project,
        [pending_fillers[0].id],
        defaults=defaults,
    )
    assert applied == 1
    final_dur = max(c.timeline_end for c in nl_project.clips)
    assert final_dur <= 9.0 + 1e-6
