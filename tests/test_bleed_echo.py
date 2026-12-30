"""Tier A fixtures for the same-room bleed echo profile (#775)."""

from __future__ import annotations

import wave
from dataclasses import replace
from itertools import permutations
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.audition_context import AuditionOptions
from podcast_mcp.engines import bleed_echo
from podcast_mcp.engines.bleed_echo import (
    EchoConfig,
    EchoPairProfile,
    echo_open_fallback,
    echo_pair_profile,
    echo_profiles,
    echo_risk_pairs,
)
from podcast_mcp.engines.level_profile import track_profile
from podcast_mcp.engines.window_render import RenderedLaneWindow
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
)
from podcast_mcp.util.dsp import frame_rms_db

RATE = 8000


def _speech_like(seconds: float, *, seed: int, gaps: bool = True) -> np.ndarray:
    """Wideband noise with syllable-rate amplitude bursts and pauses.

    Each seed gets its own burst and pause phase, so two speakers never share an
    envelope; only a delayed copy shares the waveform.
    """
    rng = np.random.default_rng(seed)
    n = int(seconds * RATE)
    noise = rng.normal(0, 1.0, n)
    noise = np.convolve(noise, np.ones(2) / 2.0, mode="same")
    t = np.arange(n) / RATE
    burst_phase, gap_phase = rng.uniform(0.0, 2 * np.pi, 2)
    envelope = 0.5 + 0.5 * np.sin(2 * np.pi * 4.0 * t + burst_phase)
    if gaps:
        envelope *= (np.sin(2 * np.pi * 0.5 * t + gap_phase) > -0.3).astype(np.float64)
    out = noise * envelope
    return (0.2 * out / (np.max(np.abs(out)) or 1.0)).astype(np.float32)


def _at_voice(samples: np.ndarray) -> tuple[np.ndarray, float]:
    """A track as the bleed path reads it: at its own voice level, and that level."""
    profile = track_profile(samples, RATE)
    return samples * np.float32(profile.voice_gain), profile.path_reference_db


def _pair(source: np.ndarray, bleed: np.ndarray, **kwargs):
    (src, src_voice), (bld, bld_voice) = _at_voice(source), _at_voice(bleed)
    return echo_pair_profile(src, bld, sample_rate=RATE, gap_db=bld_voice - src_voice, **kwargs)


def _risk_pairs(tracks: dict[str, np.ndarray]):
    from podcast_mcp.engines.bleed_echo import echo_risk_pairs

    read = {tid: _at_voice(samples) for tid, samples in tracks.items()}
    return echo_risk_pairs(
        {tid: r[0] for tid, r in read.items()},
        {tid: r[1] for tid, r in read.items()},
        sample_rate=RATE,
    )


def _delayed_copy(source: np.ndarray, *, delay_samples: int, gain_db: float) -> np.ndarray:
    gain = 10 ** (gain_db / 20.0)
    out = np.zeros_like(source)
    out[delay_samples:] = source[: source.size - delay_samples] * gain
    return out


def test_delayed_attenuated_copy_is_an_echo_risk_with_its_lag_and_level() -> None:
    source = _speech_like(20.0, seed=1)
    bleed = _delayed_copy(source, delay_samples=64, gain_db=-14.0)  # 8.0 ms at 8 kHz
    bleed += _speech_like(20.0, seed=9, gaps=False) * 0.002
    cfg = EchoConfig()
    profile = _pair(
        source,
        bleed,
        t0=100.0,
        source_track_id="a",
        bleed_track_id="b",
        config=cfg,
    )
    assert profile.echo_risk(cfg) is True
    assert profile.lag_ms == pytest.approx(8.0, abs=0.25)
    assert profile.level_db == pytest.approx(-14.0, abs=1.0)
    assert profile.consistent_frames >= 0.9 * profile.copy_frames
    assert profile.copy_frames >= 100
    assert all(100.0 <= t <= 120.0 for t in profile.examples)
    assert len(profile.examples) == 3
    # The null (the same pair shifted by seconds) sees chance clusters only.
    assert profile.null_runs == 8
    assert profile.null_consistent_rate is not None
    assert profile.consistent_rate >= 4 * profile.null_consistent_rate
    assert profile.null_ratio is not None and profile.null_ratio >= 4.0
    assert profile.p_value is not None and profile.p_value < 1e-9
    d = profile.to_dict(cfg)
    assert d["source_track_id"] == "a"
    assert d["bleed_track_id"] == "b"
    assert d["span_start"] == 100.0
    assert d["thresholds"] == {
        "copy_ncc": 0.25,
        "min_copy_frames": 20,
        "min_consistent_frames": 12,
        "lag_tolerance_ms": 1.5,
        "null_p_max": 0.001,
        "null_margin": 1.5,
    }
    assert set(d) >= {
        "copy_rate",
        "consistent_rate",
        "null_copy_rate",
        "null_consistent_rate",
        "null_ratio",
        "p_value",
    }


def _wandering_voice(seed: int, f0: float, level: float) -> np.ndarray:
    """A harmonic voice whose pitch drifts slowly and independently per seed."""
    rng = np.random.default_rng(seed)
    n = 20 * RATE
    f0_track = f0 * (1 + 0.08 * np.cumsum(rng.normal(0, 0.002, n)))
    phase = 2 * np.pi * np.cumsum(f0_track) / RATE
    tone = sum(np.sin(k * phase) / k for k in range(1, 12))
    return (level * tone / np.max(np.abs(tone))).astype(np.float32)


def test_same_pitch_independent_voices_beat_no_null() -> None:
    """Two harmonic voices at the same pitch correlate at any time shift, so the null
    rate rises with them and the pair is not an echo."""
    a = _wandering_voice(1, 118.0, 0.2)
    b = _wandering_voice(5, 118.0, 0.05)
    cfg = EchoConfig()
    profile = _pair(a, b, t0=0.0, source_track_id="a", bleed_track_id="b", config=cfg)
    assert profile.copy_frames >= cfg.min_copy_frames
    assert profile.null_consistent_rate is not None
    assert profile.p_value is not None and profile.p_value > cfg.null_p_max
    assert profile.echo_risk(cfg) is False


def test_binomial_tail_matches_known_values() -> None:
    from podcast_mcp.engines.bleed_echo import binomial_tail

    assert binomial_tail(0, 10, 0.3) == 1.0
    assert binomial_tail(11, 10, 0.3) == 0.0
    assert binomial_tail(10, 10, 0.5) == pytest.approx(0.5**10)
    # P(X >= 12 | n=307, p=0.0215): the remote pair's best span stays chance-level.
    assert binomial_tail(12, 307, 0.0215) == pytest.approx(0.035, abs=0.005)
    # P(X >= 37 | n=621, p=0.0247): the same-room pair over 0-600 s.
    assert binomial_tail(37, 621, 0.0247) == pytest.approx(1.3e-6, rel=0.1)


def test_log_binomial_tail_ranks_tails_that_underflow() -> None:
    from podcast_mcp.engines.bleed_echo import binomial_tail
    from podcast_mcp.engines.bleed_echo_lag import log_binomial_tail

    assert log_binomial_tail(0, 10, 0.3) == 0.0
    assert log_binomial_tail(11, 10, 0.3) == -np.inf
    assert log_binomial_tail(37, 621, 0.0247) == pytest.approx(
        np.log(binomial_tail(37, 621, 0.0247))
    )
    assert binomial_tail(2561, 3586, 0.0216) == 0.0
    deep = log_binomial_tail(2561, 3586, 0.0216)
    assert np.isfinite(deep)
    assert deep < log_binomial_tail(631, 3586, 0.0116) < 0.0


def _drifting_copy(source: np.ndarray, *, lag_ms: float, ppm: float, gain_db: float) -> np.ndarray:
    """``source`` heard ``lag_ms`` late on a recorder whose clock runs ``ppm`` slow."""
    t = np.arange(source.size) / RATE
    late = t - (lag_ms / 1000.0 + ppm * 1e-6 * t)
    return (np.interp(late, t, source, left=0.0, right=0.0) * 10 ** (gain_db / 20.0)).astype(
        np.float32
    )


@pytest.mark.parametrize("ppm", [80.0, -50.0])
def test_bleed_under_clock_drift_is_found_on_its_drift_line(ppm: float) -> None:
    """Ten minutes at 80 ppm spread the lag over 48 ms, 32 times the steady tolerance."""
    host = _speech_like(600.0, seed=1)
    guest = _speech_like(600.0, seed=2) + _drifting_copy(host, lag_ms=60.0, ppm=ppm, gain_db=-22.0)
    cfg = EchoConfig()
    profile = _pair(host, guest, t0=0.0, source_track_id="host", bleed_track_id="guest", config=cfg)
    assert profile.echo_risk(cfg) is True
    assert profile.drift_ppm == pytest.approx(ppm, abs=5.0)
    assert profile.consistent_frames >= 0.6 * profile.copy_frames
    # lag_ms is the line's lag at lag_at_sec, the consistent copies' median time.
    assert profile.lag_at_sec is not None and 100.0 < profile.lag_at_sec < 500.0
    assert profile.lag_ms == pytest.approx(60.0 + ppm * 1e-3 * profile.lag_at_sec, abs=1.0)
    steady = _pair(
        host,
        guest,
        t0=0.0,
        source_track_id="host",
        bleed_track_id="guest",
        config=EchoConfig(max_drift_ppm=0.0),
    )
    assert steady.drift_ppm == 0.0 and steady.lag_at_sec is None
    assert steady.consistent_frames < 0.2 * steady.copy_frames
    assert profile.to_dict(cfg)["drift_ppm"] == pytest.approx(ppm, abs=5.0)


def test_drift_search_does_not_flag_unrelated_speech() -> None:
    """A 300 s unrelated pair where the best of the drift lines holds 35 frames to the
    steady lag's 21: scored against a null searched the same way, it stays chance."""
    host = _speech_like(300.0, seed=1)
    guest = _speech_like(300.0, seed=2)
    cfg = EchoConfig()
    profile = _pair(host, guest, t0=0.0, source_track_id="host", bleed_track_id="guest", config=cfg)
    assert profile.echo_risk(cfg) is False
    assert profile.null_ratio is not None and profile.null_ratio < cfg.null_margin


def test_unrelated_quiet_speech_is_not_an_echo_risk() -> None:
    source = _speech_like(20.0, seed=1)
    other = _speech_like(20.0, seed=2) * 0.2
    cfg = EchoConfig()
    profile = _pair(source, other, t0=0.0, source_track_id="a", bleed_track_id="b", config=cfg)
    assert profile.echo_risk(cfg) is False
    assert profile.consistent_frames < cfg.min_consistent_frames


def test_gated_silence_never_dominates() -> None:
    source = _speech_like(5.0, seed=1)
    silent = np.zeros_like(source)
    profile = _pair(source, silent, t0=0.0, source_track_id="a", bleed_track_id="b")
    assert profile.dominated_frames == 0
    assert profile.copy_frames == 0
    assert profile.lag_ms is None
    assert profile.examples == ()


def _write_wav(path: Path, samples: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(pcm.tobytes())


def _window_renders(
    tmp_path: Path, stems: dict[str, np.ndarray], start: float, end: float
) -> dict[str, RenderedLaneWindow]:
    """What ``fresh=True`` hands the context: one rendered lane per track, cut to the window."""
    lanes: dict[str, RenderedLaneWindow] = {}
    for tid, samples in stems.items():
        path = tmp_path / "renders" / f"{tid}.wav"
        _write_wav(path, samples[round(start * RATE) : round(end * RATE)])
        lanes[tid] = RenderedLaneWindow.read(path, start, end)
    return lanes


def _stem_project(tmp_path: Path, stems: dict[str, np.ndarray]) -> EpisodeProject:
    project = EpisodeProject.create("echo", str(tmp_path))
    project.ensure_dirs()
    for tid, samples in stems.items():
        duration = samples.size / RATE
        _write_wav(tmp_path / "raw" / f"{tid}.wav", samples)
        _write_wav(project.artifacts_dir() / "tracks" / f"{tid}.wav", samples)
        project.timeline.tracks.append(
            Track(
                id=tid,
                label=tid,
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=duration),
            )
        )
        project.timeline.clips.append(
            Clip(
                id=f"c_{tid}",
                track_id=tid,
                source_start=0.0,
                source_end=duration,
                timeline_start=0.0,
            )
        )
    return project


def test_echo_profiles_measure_fresh_stems_and_skip_stale_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _speech_like(20.0, seed=3)
    guest = _delayed_copy(host, delay_samples=24, gain_db=-18.0) + _speech_like(20.0, seed=4) * 0.05
    remote = _speech_like(20.0, seed=5)
    project = _stem_project(tmp_path, {"host": host, "guest": guest, "remote": remote})
    monkeypatch.setattr(bleed_echo, "stem_is_fresh", lambda _p, tid, **_kw: tid != "remote")
    bleed_echo._cached_profiles.cache_clear()

    profiles, skipped = echo_profiles(project, start_sec=3.0, end_sec=6.0, defaults=load_defaults())
    assert skipped == ["remote"]
    by_pair = {(p.source_track_id, p.bleed_track_id): p for p in profiles}
    assert set(by_pair) == {("host", "guest"), ("guest", "host")}
    cfg = EchoConfig()
    assert by_pair[("host", "guest")].echo_risk(cfg) is True
    assert by_pair[("host", "guest")].lag_ms == pytest.approx(3.0, abs=0.25)
    assert by_pair[("host", "guest")].level_db == pytest.approx(-18.0, abs=1.5)
    assert by_pair[("host", "guest")].span_start == 0.0
    assert by_pair[("host", "guest")].span_end == pytest.approx(20.0, abs=0.01)
    assert by_pair[("guest", "host")].echo_risk(cfg) is False


def test_echo_profiles_need_two_fresh_stems(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _stem_project(
        tmp_path, {"host": _speech_like(5.0, seed=3), "guest": _speech_like(5.0, seed=4)}
    )
    monkeypatch.setattr(bleed_echo, "stem_is_fresh", lambda _p, tid, **_kw: tid == "host")
    assert echo_profiles(project, start_sec=0.0, end_sec=1.0, defaults=load_defaults()) == (
        [],
        ["guest"],
    )


@pytest.mark.parametrize("window_render", [False, True], ids=["stems", "window_render"])
def test_audition_context_reports_echo_risk_with_a_listen_at_the_strongest_example(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, window_render: bool
) -> None:
    """A fresh window render (``fresh=True``) still runs the echo check on the fresh stems (#5604)."""
    from podcast_mcp.edits.audition_context import build_audition_context

    host = _speech_like(20.0, seed=3)
    guest = _delayed_copy(host, delay_samples=24, gain_db=-18.0) + _speech_like(20.0, seed=4) * 0.05
    project = _stem_project(tmp_path, {"host": host, "guest": guest})
    monkeypatch.setattr(bleed_echo, "stem_is_fresh", lambda _p, _tid, **_kw: True)
    monkeypatch.setattr(
        "podcast_mcp.edits.audio_quality.audio_diagnostics_report",
        lambda *_a, **_k: {"astats": {}, "hum": {}},
    )
    bleed_echo._cached_profiles.cache_clear()

    lanes = (
        _window_renders(tmp_path, {"host": host, "guest": guest}, 3.0, 6.0)
        if window_render
        else None
    )
    ctx = build_audition_context(
        project,
        3.0,
        6.0,
        options=AuditionOptions(include_prosody=False, rendered_lanes=lanes),
        defaults=load_defaults(),
    )
    (hyp,) = [h for h in ctx["hypotheses"] if h["code"] == "echo_risk"]
    assert hyp["tracks"] == ["host", "guest"]
    assert hyp["severity"] == "warn"
    assert hyp["evidence"]["lag_ms"] == pytest.approx(3.0, abs=0.25)
    assert hyp["evidence"]["level_db"] == pytest.approx(-18.0, abs=1.5)
    # Measured over the stems' analysis span, not the 3.0-6.0 s window a render covers.
    assert (hyp["evidence"]["span_start"], hyp["evidence"]["span_end"]) == (0.0, 20.0)
    assert hyp["next"]["fix"] == {"skill": "podcast-mute-bleed", "autonomy": "needs_approval"}
    assert hyp["next"]["tools"] == [
        "play_compose_tool",
        "debleed_tracks_tool",
        "diagnose_bleed_tool",
    ]
    warning = next(w for w in ctx["warnings"] if w.startswith("echo_risk:"))
    assert "guest carries host's voice" in warning
    assert "podcast-mute-bleed" in warning
    listen = next(
        s for s in ctx["suggested_listen"] if s.get("why", "").startswith("Hear host doubled")
    )
    assert listen["track_ids"] == ["host", "guest"]
    assert listen["tier"] == "processed"
    assert listen["end"] - listen["start"] == pytest.approx(3.0)
    assert hyp["next"]["listen"] == listen["id"]
    assert "echo_check_needs_fresh_stems" not in ctx["limits"]
    assert "echo_check_not_run_on_window_render" not in ctx["limits"]


def test_audition_context_marks_the_echo_check_skipped_on_stale_stems(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.edits.audition_context import build_audition_context

    project = _stem_project(
        tmp_path, {"host": _speech_like(5.0, seed=3), "guest": _speech_like(5.0, seed=4)}
    )
    monkeypatch.setattr(bleed_echo, "stem_is_fresh", lambda _p, _tid, **_kw: False)
    monkeypatch.setattr(
        "podcast_mcp.edits.audio_quality.audio_diagnostics_report",
        lambda *_a, **_k: {"astats": {}, "hum": {}},
    )
    ctx = build_audition_context(
        project, 0.0, 2.0, options=AuditionOptions(include_prosody=False), defaults=load_defaults()
    )
    assert "echo_check_needs_fresh_stems" in ctx["limits"]
    assert not [h for h in ctx["hypotheses"] if h["code"] == "echo_risk"]


@pytest.mark.parametrize("guest_gain_db", [0, 12, -12, 18, -18, 24, -24, 36, -36])
def test_two_mic_pairs_keep_direction_when_guest_gain_changes(guest_gain_db: float) -> None:
    host_own = _speech_like(20.0, seed=1)
    guest_own = _speech_like(20.0, seed=2)
    gain = 10 ** (guest_gain_db / 20.0)
    host = host_own + _delayed_copy(guest_own, delay_samples=64, gain_db=-12.0)
    guest = guest_own * gain + _delayed_copy(host_own, delay_samples=64, gain_db=-12.0) * gain
    flagged = _risk_pairs({"host": host.astype(np.float32), "guest": guest.astype(np.float32)})
    pairs = {(p.source_track_id, p.bleed_track_id): p.lag_ms for p in flagged}
    assert set(pairs) == {("host", "guest"), ("guest", "host")}
    assert pairs[("host", "guest")] == pytest.approx(8.0, abs=0.25)
    assert pairs[("guest", "host")] == pytest.approx(8.0, abs=0.25)


def _zoom_gain_copy(source: np.ndarray) -> np.ndarray:
    copy = np.zeros_like(source)
    copy[24:] = source[:-24]
    half = source.size // 2
    copy[:half] *= 10 ** (-18 / 20)
    copy[half:] *= 10 ** (1 / 20)
    return copy


def test_zoom_gain_copy_flags_only_guest_into_host() -> None:
    guest = _speech_like(20.0, seed=3, gaps=False)
    host = _zoom_gain_copy(guest)
    flagged = _risk_pairs({"guest": guest, "host": host})
    pairs = {(p.source_track_id, p.bleed_track_id): p.lag_ms for p in flagged}
    assert set(pairs) == {("guest", "host")}
    assert pairs[("guest", "host")] == pytest.approx(3.0, abs=0.25)


def test_echo_risk_pairs_flags_only_the_measured_direction() -> None:
    """Reconcile's whole-track measurement: the mic that carries a delayed copy is the
    bleed side of one directed pair, and independent voices produce no pair (#774)."""

    host = _speech_like(20.0, seed=3)
    guest = _delayed_copy(host, delay_samples=24, gain_db=-18.0) + _speech_like(20.0, seed=4) * 0.05
    remote = _speech_like(20.0, seed=5)
    flagged = _risk_pairs({"host": host, "guest": guest, "remote": remote})
    assert [(p.source_track_id, p.bleed_track_id) for p in flagged] == [("host", "guest")]
    assert flagged[0].lag_ms == pytest.approx(3.0, abs=0.25)
    assert flagged[0].span_start == 0.0
    assert flagged[0].span_end == pytest.approx(20.0, abs=0.01)
    assert _risk_pairs({"host": host, "remote": remote}) == []


def _frame_population(
    src_db: np.ndarray,
    bld_db: np.ndarray,
    partner: np.ndarray,
    cfg: EchoConfig,
    selected_n: int,
) -> str:
    n = min(src_db.size, bld_db.size)
    open_m = (src_db[:n] > -cfg.source_under_voice_db) & (
        bld_db[partner] > -cfg.open_under_voice_db
    )
    dominated = open_m & (src_db[:n] - bld_db[partner] >= cfg.dominance_db)
    if selected_n == int(open_m.sum()):
        return "open"
    if selected_n == int(dominated.sum()):
        return "dominated"
    return "other"


def test_one_way_null_uses_the_same_frames_as_observation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = _speech_like(20.0, seed=3)
    guest = _delayed_copy(host, delay_samples=24, gain_db=-18.0) + _speech_like(20.0, seed=4) * 0.05
    (src, src_voice), (bld, bld_voice) = _at_voice(host), _at_voice(guest)
    cfg = EchoConfig()
    frame = max(1, round(cfg.frame_sec * RATE))
    n_samples = min(src.size, bld.size)
    src_db = frame_rms_db(src[:n_samples], frame, frame)
    bld_db = frame_rms_db(bld[:n_samples], frame, frame)
    n = min(src_db.size, bld_db.size)
    idx = np.arange(n)
    use_open = echo_open_fallback(src_db, bld_db, idx, cfg=cfg)
    assert use_open
    obs_n, _ = bleed_echo._copy_rows(
        src,
        bld,
        src_db,
        bld_db,
        sample_rate=RATE,
        frame=frame,
        shift_frames=0,
        cfg=cfg,
        limit=None,
        use_open=use_open,
    )
    expected = _frame_population(src_db, bld_db, idx, cfg, obs_n)
    assert expected == "open"
    for shift_sec in cfg.null_shifts_sec:
        shift = round(shift_sec / cfg.frame_sec) % n if n else 0
        if shift == 0:
            continue
        partner = (idx + shift) % n
        selected_n, _ = bleed_echo._copy_rows(
            src,
            bld,
            src_db,
            bld_db,
            sample_rate=RATE,
            frame=frame,
            shift_frames=shift,
            cfg=cfg,
            limit=None,
            use_open=use_open,
        )
        if selected_n < cfg.null_min_dominated:
            continue
        assert _frame_population(src_db, bld_db, partner, cfg, selected_n) == expected
    policies: list[bool] = []
    real = bleed_echo.echo_dominated_frames

    def _record(
        src_db: np.ndarray,
        bld_db: np.ndarray,
        partner_index: np.ndarray,
        *,
        cfg: EchoConfig,
        use_open: bool,
    ) -> np.ndarray:
        policies.append(use_open)
        return real(src_db, bld_db, partner_index, cfg=cfg, use_open=use_open)

    monkeypatch.setattr(bleed_echo, "echo_dominated_frames", _record)
    echo_pair_profile(
        src,
        bld,
        sample_rate=RATE,
        t0=0.0,
        source_track_id="host",
        bleed_track_id="guest",
        gap_db=bld_voice - src_voice,
        config=cfg,
    )
    assert policies and all(policy is True for policy in policies)


def test_one_way_reverse_stays_voice_dominated() -> None:
    host = _speech_like(20.0, seed=3)
    guest = _delayed_copy(host, delay_samples=24, gain_db=-18.0) + _speech_like(20.0, seed=4) * 0.05
    (src, _), (bld, _) = _at_voice(guest), _at_voice(host)
    cfg = EchoConfig()
    frame = max(1, round(cfg.frame_sec * RATE))
    n_samples = min(src.size, bld.size)
    src_db = frame_rms_db(src[:n_samples], frame, frame)
    bld_db = frame_rms_db(bld[:n_samples], frame, frame)
    n = min(src_db.size, bld_db.size)
    assert echo_open_fallback(src_db, bld_db, np.arange(n), cfg=cfg) is False


def test_audition_context_exposes_long_delay_without_claiming_owner_absence(tmp_path, monkeypatch):
    from podcast_mcp.edits.audition_context import build_audition_context

    host = _speech_like(20.0, seed=23)
    guest = (
        _delayed_copy(host, delay_samples=1200, gain_db=-14) + _speech_like(20.0, seed=27) * 0.03
    )
    project = _stem_project(tmp_path, {"host": host, "guest": guest})
    monkeypatch.setattr(bleed_echo, "stem_is_fresh", lambda _p, _tid, **_kw: True)
    monkeypatch.setattr(
        "podcast_mcp.edits.audio_quality.audio_diagnostics_report",
        lambda *_a, **_k: {"astats": {}, "hum": {}},
    )
    bleed_echo._cached_profiles.cache_clear()
    context = build_audition_context(
        project, 1, 5, options=AuditionOptions(include_prosody=False), defaults=load_defaults()
    )
    hypothesis = next(
        h
        for h in context["hypotheses"]
        if h["code"] == "retained_bleed_misalignment" and h["tracks"] == ["host", "guest"]
    )
    assert hypothesis["evidence"]["long_delay_summary"]["owner_absence_proven"] is False
    assert hypothesis["evidence"]["long_delay_summary"]["lag_ms"] == pytest.approx(150, abs=1)
    assert hypothesis["next"]["fix"]["skill"] == "podcast-mute-bleed"
    assert "debleed_tracks_tool" in hypothesis["next"]["tools"]


def _pinned_tracks() -> dict[str, np.ndarray]:
    host = _speech_like(24.0, seed=3)
    guest = _delayed_copy(host, delay_samples=24, gain_db=-18.0) + _speech_like(24.0, seed=4) * 0.05
    guest = guest[: int(23.37 * RATE)]
    host[int(5 * RATE) : int(7 * RATE)] = 0.0
    guest[int(10 * RATE) : int(11 * RATE)] = 0.05
    return {"host": host, "guest": guest, "third": _speech_like(9.37, seed=8)}


def test_profiles_pinned() -> None:
    read = {tid: _at_voice(samples) for tid, samples in _pinned_tracks().items()}
    cfg = EchoConfig()
    profiles = [
        echo_pair_profile(
            read[a][0],
            read[b][0],
            sample_rate=RATE,
            t0=0.0,
            source_track_id=a,
            bleed_track_id=b,
            gap_db=read[b][1] - read[a][1],
            config=cfg,
        )
        for a, b in permutations(read, 2)
    ]
    assert profiles == [
        EchoPairProfile(
            source_track_id="host",
            bleed_track_id="guest",
            span_start=0.0,
            span_end=23.37,
            dominated_frames=236,
            copy_frames=236,
            consistent_frames=235,
            lag_ms=3.0,
            level_db=-18.000000554508645,
            examples=(1.2, 1.3, 1.5),
            null_runs=6,
            null_copy_rate=0.41884328358208955,
            null_consistent_rate=0.012126865671641791,
            long_delay_regions=(),
        ),
        EchoPairProfile(
            source_track_id="host",
            bleed_track_id="third",
            span_start=0.0,
            span_end=9.37,
            dominated_frames=26,
            copy_frames=4,
            consistent_frames=1,
            lag_ms=299.0,
            level_db=-23.47576253009973,
            examples=(1.15,),
            null_runs=7,
            null_copy_rate=0.31451612903225806,
            null_consistent_rate=0.06451612903225806,
            long_delay_regions=(),
        ),
        EchoPairProfile(
            source_track_id="guest",
            bleed_track_id="host",
            span_start=0.0,
            span_end=23.37,
            dominated_frames=229,
            copy_frames=216,
            consistent_frames=216,
            lag_ms=-3.0,
            level_db=18.000000536265453,
            examples=(1.6, 1.65, 1.75),
            null_runs=6,
            null_copy_rate=0.2772808586762075,
            null_consistent_rate=0.009838998211091235,
            long_delay_regions=(),
        ),
        EchoPairProfile(
            source_track_id="guest",
            bleed_track_id="third",
            span_start=0.0,
            span_end=9.37,
            dominated_frames=17,
            copy_frames=2,
            consistent_frames=1,
            lag_ms=-84.75,
            level_db=15.503269049507116,
            examples=(3.45,),
            null_runs=4,
            null_copy_rate=0.22950819672131148,
            null_consistent_rate=0.06557377049180328,
            long_delay_regions=(),
        ),
        EchoPairProfile(
            source_track_id="third",
            bleed_track_id="host",
            span_start=0.0,
            span_end=9.37,
            dominated_frames=27,
            copy_frames=0,
            consistent_frames=0,
            lag_ms=None,
            level_db=None,
            examples=(),
            null_runs=7,
            null_copy_rate=0.22580645161290322,
            null_consistent_rate=0.06451612903225806,
            long_delay_regions=(),
        ),
        EchoPairProfile(
            source_track_id="third",
            bleed_track_id="guest",
            span_start=0.0,
            span_end=9.37,
            dominated_frames=69,
            copy_frames=22,
            consistent_frames=2,
            lag_ms=177.875,
            level_db=-22.617854728794637,
            examples=(0.75, 5.25),
            null_runs=8,
            null_copy_rate=0.32784184514003295,
            null_consistent_rate=0.0214168039538715,
            long_delay_regions=(),
        ),
    ]
    risks = echo_risk_pairs(
        {tid: r[0] for tid, r in read.items()},
        {tid: r[1] for tid, r in read.items()},
        sample_rate=RATE,
    )
    assert repr(risks) == (
        "[EchoPairProfile(source_track_id='host', "
        "bleed_track_id='guest', "
        "span_start=0.0, "
        "span_end=23.37, "
        "dominated_frames=236, "
        "copy_frames=236, "
        "consistent_frames=235, "
        "lag_ms=3.0, "
        "level_db=-18.000000554508645, "
        "examples=(1.2, "
        "1.3, "
        "1.5), "
        "null_runs=6, "
        "null_copy_rate=0.41884328358208955, "
        "null_consistent_rate=0.012126865671641791, "
        "long_delay_regions=(), "
        "drift_ppm=0.0, "
        "lag_at_sec=None)]"
    )


def test_copy_rows_do_not_depend_on_the_chunk_size(monkeypatch: pytest.MonkeyPatch) -> None:
    host = _speech_like(20.0, seed=3)
    guest = _delayed_copy(host, delay_samples=24, gain_db=-18.0) + _speech_like(20.0, seed=4) * 0.05
    (src, _), (bld, _) = _at_voice(host), _at_voice(guest)
    cfg = EchoConfig()
    frame = max(1, round(cfg.frame_sec * RATE))
    src_db = frame_rms_db(src, frame, frame)
    bld_db = frame_rms_db(bld, frame, frame)

    def rows(shift_frames: int) -> tuple[int, list[tuple[int, float, float]]]:
        return bleed_echo._copy_rows(
            src,
            bld,
            src_db,
            bld_db,
            sample_rate=RATE,
            frame=frame,
            shift_frames=shift_frames,
            cfg=cfg,
            limit=None,
            use_open=True,
        )

    for shift_frames in (0, 37):
        batched = rows(shift_frames)
        assert batched[0] > bleed_echo._COPY_CHUNK
        assert batched[1]
        with monkeypatch.context() as patch:
            patch.setattr(bleed_echo, "_COPY_CHUNK", 1)
            assert rows(shift_frames) == batched


def test_full_track_levels_sliced_to_a_prefix_equal_the_prefix_levels() -> None:
    track = _speech_like(7.3, seed=5)
    frame = 400
    full = frame_rms_db(track, frame, frame)
    for n in (1, 5, full.size - 1, full.size):
        assert np.array_equal(full[:n], frame_rms_db(track[: n * frame], frame, frame))


def test_copy_rows_peaks_match_overlap_normalized_ncc() -> None:
    host = _speech_like(20.0, seed=3)
    guest = _delayed_copy(host, delay_samples=24, gain_db=-18.0) + _speech_like(20.0, seed=4) * 0.05
    (src, _), (bld, _) = _at_voice(host), _at_voice(guest)
    cfg = EchoConfig()
    frame = max(1, round(cfg.frame_sec * RATE))
    dominated, rows = bleed_echo._copy_rows(
        src,
        bld,
        frame_rms_db(src, frame, frame),
        frame_rms_db(bld, frame, frame),
        sample_rate=RATE,
        frame=frame,
        shift_frames=0,
        cfg=cfg,
        limit=None,
        use_open=True,
    )
    assert (dominated, len(rows)) == (240, 233)
    for row, expected in (
        (rows[0], (13, 3.0, 0.6416823726224352)),
        (rows[len(rows) // 2], (213, 3.0, 0.705351434741766)),
        (rows[-1], (396, 3.0, 1.0)),
    ):
        assert row[0] == expected[0]
        assert row[1:] == pytest.approx(expected[1:], rel=1e-9)


@pytest.mark.parametrize("delay_ms", [50.0, 150.0, 260.0, -150.0, -260.0])
def test_overlap_normalized_ncc_detects_lags_up_to_300ms(delay_ms: float) -> None:
    source = _speech_like(20.0, seed=11)
    offset = round(delay_ms * RATE / 1000.0)
    bleed = np.zeros_like(source)
    gain = 10 ** (-14.0 / 20.0)
    if offset > 0:
        bleed[offset:] = source[:-offset] * gain
    else:
        bleed[:offset] = source[-offset:] * gain
    bleed += _speech_like(20.0, seed=19, gaps=False) * 0.002
    cfg = EchoConfig()
    assert cfg.max_lag_sec == pytest.approx(0.30)
    profile = _pair(
        source,
        bleed,
        t0=0.0,
        source_track_id="a",
        bleed_track_id="b",
        config=cfg,
    )
    assert profile.echo_risk(cfg) is True
    assert profile.lag_ms == pytest.approx(delay_ms, abs=0.5)
    assert profile.level_db == pytest.approx(-14.0, abs=1.5)
    assert profile.consistent_frames >= cfg.min_consistent_frames
    assert profile.consistent_frames >= 0.8 * profile.copy_frames


def test_periodic_harmonic_burst_locks_to_zero_lag_over_300ms_window() -> None:
    """Periodic voiced bursts at 0 ms lag must not scatter across pitch-period multiples in ±300 ms."""
    rng = np.random.default_rng(42)
    n = RATE * 12
    source = rng.normal(0.0, 0.001, n).astype(np.float32)
    bleed = rng.normal(0.0, 0.001, n).astype(np.float32)
    t = np.arange(RATE, dtype=np.float64) / RATE
    burst = (
        0.30 * (0.6 * np.sin(2 * np.pi * 260.0 * t) + 0.4 * np.sin(2 * np.pi * 520.0 * t))
    ).astype(np.float32)
    source[6 * RATE : 7 * RATE] += burst
    bleed[6 * RATE : 7 * RATE] += np.float32(0.08) * burst
    cfg = EchoConfig()
    profile = _pair(
        source,
        bleed,
        t0=0.0,
        source_track_id="guest",
        bleed_track_id="host",
        config=cfg,
    )
    assert profile.echo_risk(cfg) is True
    assert profile.lag_ms == pytest.approx(0.0, abs=0.5)
    assert profile.consistent_frames == profile.copy_frames


def test_drift_fit_reports_the_lag_where_the_echo_has_copies():
    """An echo over the first 100 s of 600 s is read at its own middle, not the span's."""
    from podcast_mcp.engines.bleed_echo_lag import consistent_copies

    rng = np.random.default_rng(3)
    frame_sec = 0.1
    echo = [(i, 20.0 + 0.08 * (i * frame_sec - 50.0), 0.6) for i in range(1000)]
    noise = [(i, float(rng.uniform(-200.0, 200.0)), 0.3) for i in range(1000, 6000, 5)]
    fit = consistent_copies(echo + noise, EchoConfig(), frame_sec=frame_sec, drift=True)
    assert fit.mid_sec == pytest.approx(50.0, abs=1.0)
    assert fit.slope_ms_per_sec == pytest.approx(0.08, abs=0.002)
    lag = np.median([lag - fit.trend_ms(idx * frame_sec) for idx, lag, _ in fit.rows])
    assert lag == pytest.approx(20.0, abs=0.5)


def test_lag_phrase_names_where_a_drifting_lag_holds() -> None:
    base = EchoPairProfile("a", "b", 0.0, 600.0, 10, 10, 10, 32.0, -20.0, (), 0, None, None)
    assert base.lag_phrase() == "+32.0 ms lag"
    drifting = replace(base, drift_ppm=80.04, lag_at_sec=252.4)
    assert drifting.lag_phrase() == "+32.0 ms lag (at 252s, drifting +80 ppm)"
    assert replace(base, drift_ppm=0.004, lag_at_sec=252.4).lag_phrase() == "+32.0 ms lag"
    assert replace(base, lag_ms=None).lag_phrase() == "an unresolved lag"


def test_threaded_echo_profiles_keep_serial_values_and_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host, guest, third = (
        _speech_like(12.0, seed=1),
        _speech_like(12.0, seed=2),
        _speech_like(12.0, seed=3),
    )
    audio = {
        "host": host,
        "guest": guest + 0.3 * np.concatenate([np.zeros(48), host[:-48]]).astype(np.float32),
        "third": third,
    }
    voices = dict.fromkeys(audio, -20.0)
    cfg = EchoConfig()
    levels = bleed_echo._track_levels(audio, bleed_echo._frame_samples(cfg, RATE))

    def run(workers: int) -> tuple[EchoPairProfile, ...]:
        monkeypatch.setattr(bleed_echo, "ram_bounded_workers", lambda _items, _bytes: workers)
        return bleed_echo._profile_pairs(
            audio, voices, sample_rate=RATE, t0=0.0, cfg=cfg, levels=levels
        )

    serial = run(1)
    threaded = run(4)
    assert [(p.source_track_id, p.bleed_track_id) for p in threaded] == list(permutations(audio, 2))
    assert repr(threaded) == repr(serial)
