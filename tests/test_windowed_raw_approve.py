"""Parity and zero-whole-decode tests for windowed unchained approve/prefix paths (#7396)."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import cut_proof, cut_source_remove, verdict_cache
from podcast_mcp.edits.audio_cache import record_track_level_profiles
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.cut_prefix import apply_prefix_edits
from podcast_mcp.engines import audio_audit, decode_memo, level_profile, ungated_audio
from podcast_mcp.engines.audio_audit import build_track_rms_caches
from podcast_mcp.engines.level_profile import LevelProfile
from podcast_mcp.engines.pcm_cache import TrackRmsCache
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.windowed_raw_rms import windowed_raw_track_cache
from podcast_mcp.engines.windowed_rms import TimelineWindow, WindowedTrackRmsCache, WindowMiss
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)

SR = 48_000
SECONDS = 40
BASE = LevelProfile(-60.0, -20.0, -12.0)


def _clear_process_audio() -> None:
    level_profile._FILE_PROFILES.clear()
    decode_memo._MEMO.clear() if hasattr(decode_memo, "_MEMO") else None
    ungated_audio._CACHE.clear() if hasattr(ungated_audio, "_CACHE") else None


def _write_wav(path: Path, samples: np.ndarray, *, rate: int = SR, channels: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm.tobytes())


def _project(
    tmp_path: Path, *, cuts: tuple[float, ...] = (12.0, 13.5, 28.0), seconds: int = SECONDS
) -> EpisodeProject:
    rng = np.random.default_rng(19)
    t = np.arange(seconds * SR) / SR
    project = EpisodeProject.create("raw_win", str(tmp_path))
    for tid in ("host", "guest"):
        sig = rng.normal(0.0, 0.0005, seconds * SR)
        for center in (8.0, 20.0, 32.0):
            mask = (t >= center) & (t < center + 1.0)
            sig[mask] += 0.12 * np.sin(2.0 * np.pi * 240.0 * t[mask])
        wav = tmp_path / "raw" / f"{tid}.wav"
        _write_wav(wav, sig)
        project.timeline.tracks.append(
            Track(
                id=tid,
                label=tid.title(),
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=seconds, sample_rate=SR),
            )
        )
        project.clips.append(
            Clip(
                id=f"{tid}_full",
                track_id=tid,
                source_start=0.0,
                source_end=seconds,
                timeline_start=0.0,
            )
        )
        words = [
            TranscriptWord(
                text="um" if tid == "host" and s in cuts else f"w{i}", start=s, end=s + 0.35
            )
            for i, s in enumerate(
                tuple(sorted({c for c in cuts} | {8.0, 20.0, 32.0}))
                if tid == "host"
                else (8.0, 20.0, 32.0)
            )
        ]
        project.transcripts.append(Transcript(track_id=tid, words=words))
    project.timeline.duration_sec = seconds
    project.edit_decisions = [
        EditDecision(
            id=f"c{i}",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=s,
            end=s + 0.35,
            reason="filler:um",
            applied=False,
        )
        for i, s in enumerate(cuts)
    ]
    return project


def _bits(arr: np.ndarray) -> np.ndarray:
    return np.ascontiguousarray(arr, dtype=np.float32).view(np.uint32)


@pytest.mark.parametrize("scale", [1.0, 1.0008])
@pytest.mark.parametrize("channels", [1, 2])
def test_windowed_raw_track_cache_matches_whole_build_bit_for_bit(
    tmp_path: Path, scale: float, channels: int
) -> None:
    rng = np.random.default_rng(42)
    t = np.arange(SECONDS * SR) / SR
    mono = rng.normal(0.0, 0.02, SECONDS * SR) * (0.5 + 0.5 * np.sin(2 * np.pi * 2 * t))
    if channels == 2:
        right = mono * 0.7 + rng.normal(0.0, 0.005, SECONDS * SR)
        samples = np.stack([mono, right], axis=1)
    else:
        samples = mono
    wav = tmp_path / "raw" / "host.wav"
    _write_wav(wav, samples, channels=channels)

    project = EpisodeProject.create("clips", str(tmp_path))
    project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(
                path="raw/host.wav", duration_sec=SECONDS, sample_rate=SR, channels=channels
            ),
        )
    ]
    # Split clips, gap, back-to-back ripple join, and optional clock drift
    project.clips = [
        Clip(
            id="a",
            track_id="host",
            source_start=1.0,
            source_end=10.0,
            timeline_start=0.5,
            time_scale=scale,
        ),
        Clip(
            id="b",
            track_id="host",
            source_start=12.5,
            source_end=22.0,
            timeline_start=0.5 + (9.0 * scale),
            time_scale=scale,
        ),
        Clip(
            id="c",
            track_id="host",
            source_start=25.0,
            source_end=35.0,
            timeline_start=22.0,
            time_scale=scale,
        ),
    ]
    project.timeline.duration_sec = 32.0
    defaults = load_defaults()
    _clear_process_audio()

    whole = build_track_rms_caches(
        project, track_ids=["host"], unprocessed=True, share_recording_reads=True, defaults=defaults
    ).caches["host"]
    _clear_process_audio()

    for win_lo, win_hi in [(0.0, 6.0), (7.5, 13.5), (17.0, 26.0), (28.0, 35.0)]:
        wset = build_track_rms_caches(
            project,
            track_ids=["host"],
            unprocessed=True,
            window=TimelineWindow(win_lo, win_hi, {"host": BASE}),
            defaults=defaults,
        )
        got = wset.caches["host"]
        assert isinstance(got, WindowedTrackRmsCache)
        assert got.total_size == whole.samples.size
        assert got.profile == BASE
        lo_read, hi_read = max(0.0, win_lo + 0.1), min(32.5, win_hi - 0.1)
        assert np.array_equal(
            _bits(got.window(lo_read, hi_read)), _bits(whole.window(lo_read, hi_read))
        )
        with pytest.raises(WindowMiss):
            _ = got.samples
        with pytest.raises(WindowMiss):
            _ = got.speech_profile


def test_windowed_raw_track_cache_returns_none_for_unreadable_or_native_rate(
    tmp_path: Path,
) -> None:
    wav8 = tmp_path / "raw" / "eight.wav"
    _write_wav(wav8, np.zeros(8000 * 4), rate=8000)
    proj = EpisodeProject.create("edge", str(tmp_path))
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/eight.wav", duration_sec=4.0, sample_rate=8000),
        )
    ]
    proj.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=4.0, timeline_start=0.0)
    ]
    spans = SessionTimeline(proj).lane_clip_spans("host")
    assert (
        windowed_raw_track_cache(spans, [wav8], TimelineWindow(0.5, 2.0, {"host": BASE}), BASE)
        is None
    )
    # Out-of-bounds source clip also falls back cleanly
    wav48 = tmp_path / "raw" / "short.wav"
    _write_wav(wav48, np.zeros(SR * 4), rate=SR)
    proj.clips = [
        Clip(id="bad", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0)
    ]
    spans_bad = SessionTimeline(proj).lane_clip_spans("host")
    assert (
        windowed_raw_track_cache(spans_bad, [wav48], TimelineWindow(0.5, 2.0, {"host": BASE}), BASE)
        is None
    )


def test_one_cut_approve_and_prefix_skip_whole_decodes_when_level_profiles_warm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "0")
    proj_approve = _project(tmp_path / "app", cuts=(12.0,), seconds=70)
    record_track_level_profiles(proj_approve)
    proj_prefix = _project(tmp_path / "pfx", cuts=(12.0,), seconds=70)
    record_track_level_profiles(proj_prefix)
    _clear_process_audio()

    def forbid(*args, **kwargs):
        raise AssertionError("unexpected whole-track source cache or recording decode")

    monkeypatch.setattr(cut_source_remove, "shared_source_audio_caches", forbid)
    monkeypatch.setattr(cut_proof, "shared_timeline_rms_caches", forbid)
    monkeypatch.setattr(TrackRmsCache, "from_recording", classmethod(lambda cls, *a, **k: forbid()))
    monkeypatch.setattr(ungated_audio, "raw_tracks_on_timeline", forbid)

    defaults = load_defaults()
    assert approve_edits(proj_approve, ["c0"], defaults=defaults) == 1
    assert apply_prefix_edits(proj_prefix, "filler:", config_key="tighten", defaults=defaults) == 1


def test_pause_cut_still_reads_source_audio_caches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "0")
    proj = _project(tmp_path, cuts=())
    proj.edit_decisions = [
        EditDecision(
            id="p0",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=12.0,
            end=13.5,
            reason="pause:1.5s",
            applied=False,
        )
    ]
    calls = 0
    real = cut_source_remove.shared_source_audio_caches

    def spy(p: EpisodeProject):
        nonlocal calls
        calls += 1
        return real(p)

    monkeypatch.setattr(cut_source_remove, "shared_source_audio_caches", spy)
    approve_edits(proj, ["p0"], defaults=load_defaults())
    assert calls == 1


def test_multi_cut_approve_and_prefix_unchained_match_whole_rebuilds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "0")
    defaults = load_defaults()

    win_proj = _project(tmp_path / "win_app")
    whole_proj = _project(tmp_path / "whole_app")
    assert approve_edits(win_proj, ["c0", "c1", "c2"], defaults=defaults) == 3
    monkeypatch.setattr(audio_audit, "windowed_raw_track_cache", lambda *a, **k: None)
    assert approve_edits(whole_proj, ["c0", "c1", "c2"], defaults=defaults) == 3
    assert [
        (c.track_id, c.source_start, c.source_end, c.timeline_start, c.fade_in_ms, c.fade_out_ms)
        for c in win_proj.clips
    ] == [
        (c.track_id, c.source_start, c.source_end, c.timeline_start, c.fade_in_ms, c.fade_out_ms)
        for c in whole_proj.clips
    ]

    pfx_win = _project(tmp_path / "win_pfx")
    record_track_level_profiles(pfx_win)
    _clear_process_audio()
    assert apply_prefix_edits(pfx_win, "filler:", config_key="tighten", defaults=defaults) == 3
    assert [
        (c.track_id, c.source_start, c.source_end, c.timeline_start, c.fade_in_ms, c.fade_out_ms)
        for c in pfx_win.clips
    ] == [
        (c.track_id, c.source_start, c.source_end, c.timeline_start, c.fade_in_ms, c.fade_out_ms)
        for c in whole_proj.clips
    ]


def test_cold_profile_approve_falls_back_to_whole_build_without_error(tmp_path: Path) -> None:
    proj = _project(tmp_path, cuts=(12.0,))
    _clear_process_audio()
    assert approve_edits(proj, ["c0"], defaults=load_defaults()) == 1


def test_non_pause_empty_pause_map_keeps_acoustics_window_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.edits import windowed_source_cache

    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "0")
    proj = _project(tmp_path, cuts=(12.0,), seconds=70)
    record_track_level_profiles(proj)
    _clear_process_audio()

    seen_bounds: list[dict[Path, tuple[float, float] | None]] = []
    real = windowed_source_cache.effect_source_cache

    def spy(*args, **kwargs):
        seen_bounds.append(dict(kwargs.get("window_bounds", {})))
        return real(*args, **kwargs)

    monkeypatch.setattr(windowed_source_cache, "effect_source_cache", spy)
    assert approve_edits(proj, ["c0"], defaults=load_defaults()) == 1
    assert seen_bounds and all(bounds for bounds in seen_bounds)


def test_missing_media_path_returns_none_from_recorded_profile_and_skips_in_rms_build(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "raw" / "missing.wav"
    assert (
        level_profile.recorded_file_profile(missing, 8000, record_dir=tmp_path, hold=True) is None
    )
    proj = EpisodeProject.create("missing", str(tmp_path))
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/missing.wav", duration_sec=4.0, sample_rate=SR),
        )
    ]
    built = build_track_rms_caches(
        proj,
        track_ids=["host"],
        unprocessed=True,
        share_recording_reads=True,
        defaults=load_defaults(),
    )
    assert built.caches == {}
