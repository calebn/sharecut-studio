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
from podcast_mcp.edits.cut_source_remove import precompute_verdicts
from podcast_mcp.edits.source_removals import ScopeChangedAtApproval
from podcast_mcp.engines import audio_audit, decode_memo, level_profile, ungated_audio
from podcast_mcp.engines.audio_audit import build_track_rms_caches
from podcast_mcp.engines.level_profile import LevelProfile
from podcast_mcp.engines.pcm_cache import TrackRmsCache
from podcast_mcp.engines.play_audit import stem_path, write_stem_hash
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.windowed_raw_rms import (
    _read_raw_window_slice,
    untouched_recording_spans,
    wav_non_native_info,
    windowed_raw_track_cache,
    windowed_wav_cache,
)
from podcast_mcp.engines.windowed_rms import TimelineWindow, WindowedTrackRmsCache, WindowMiss
from podcast_mcp.models import (
    Clip,
    ClipBleedRestore,
    ClipJoinMode,
    ClipMuteRegion,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.timeline import ClipTiming, SourceSpan
from podcast_mcp.util.batch_scope import batch_scope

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
    timing = ClipTiming(drift_ppm=round((scale - 1.0) * 1e6), steps=[]) if scale != 1.0 else None
    project.clips = [
        Clip(
            id="a",
            track_id="host",
            source_start=1.0,
            source_end=10.0,
            timeline_start=0.5,
            timing=timing,
        ),
        Clip(
            id="b",
            track_id="host",
            source_start=12.5,
            source_end=22.0,
            timeline_start=0.5 + (9.0 * scale),
            timing=timing,
        ),
        Clip(
            id="c",
            track_id="host",
            source_start=25.0,
            source_end=35.0,
            timeline_start=22.0,
            timing=timing,
        ),
    ]
    assert all(c.time_scale == pytest.approx(scale) for c in project.clips)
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
    assert level_profile.recorded_file_profile(missing, 8000, record_dir=None, hold=False) is None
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


def test_build_track_rms_caches_windows_fresh_unchained_stem(tmp_path: Path) -> None:
    rng = np.random.default_rng(7)
    t = np.arange(16 * SR) / SR
    sig = 0.08 * np.sin(2.0 * np.pi * 220.0 * t) + rng.normal(0.0, 0.002, 16 * SR)
    proj = EpisodeProject.create("stem_win", str(tmp_path))
    _write_wav(tmp_path / "raw" / "host.wav", sig)
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=16.0, sample_rate=SR),
        )
    ]
    proj.timeline.duration_sec = 16.0
    defaults = load_defaults()
    stem = stem_path(proj, "host")
    _write_wav(stem, sig)
    write_stem_hash(proj, "host", defaults=defaults)
    _clear_process_audio()

    whole = build_track_rms_caches(
        proj, track_ids=["host"], unprocessed=True, defaults=defaults
    ).caches["host"]
    _clear_process_audio()
    win = build_track_rms_caches(
        proj,
        track_ids=["host"],
        unprocessed=True,
        window=TimelineWindow(4.0, 11.0, {"host": BASE}),
        defaults=defaults,
    ).caches["host"]
    assert isinstance(win, WindowedTrackRmsCache)
    assert win.total_size == whole.samples.size
    assert np.array_equal(_bits(win.window(4.5, 10.5)), _bits(whole.window(4.5, 10.5)))


def test_windowed_raw_track_cache_held_and_empty_spans_parity(tmp_path: Path) -> None:
    rng = np.random.default_rng(11)
    t = np.arange(12 * SR) / SR
    sig = 0.1 * np.sin(2.0 * np.pi * 180.0 * t) + rng.normal(0.0, 0.003, 12 * SR)
    wav = tmp_path / "raw" / "host.wav"
    _write_wav(wav, sig)

    proj = EpisodeProject.create("held", str(tmp_path))
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=12.0, sample_rate=SR),
        )
    ]
    proj.timeline.duration_sec = 12.0
    _clear_process_audio()

    win_cold_empty = windowed_raw_track_cache([], [wav], TimelineWindow(2.0, 6.0, {}), BASE)
    assert win_cold_empty is not None
    whole = TrackRmsCache.from_recording(wav)

    # Populate held_mono_full inside batch_scope, then verify empty spans and clipped/scaled spans.
    with batch_scope():
        ungated_audio.load_mono_full(wav, sample_rate=8000)
        assert ungated_audio.held_mono_full(wav, sample_rate=8000) is not None
        win_held_empty = windowed_raw_track_cache([], [wav], TimelineWindow(2.0, 6.0, {}), BASE)
        assert win_held_empty is not None
        assert np.array_equal(_bits(win_held_empty.window(2.2, 5.8)), _bits(whole.window(2.2, 5.8)))
        assert np.array_equal(_bits(win_cold_empty.window(2.2, 5.8)), _bits(whole.window(2.2, 5.8)))

        timing = ClipTiming(drift_ppm=800, steps=[])
        proj.clips = [
            Clip(
                id="c1",
                track_id="host",
                source_start=0.5,
                source_end=4.0,
                timeline_start=0.0,
            ),
            Clip(
                id="c2",
                track_id="host",
                source_start=5.0,
                source_end=10.0,
                timeline_start=4.5,
                timing=timing,
            ),
        ]
        spans = SessionTimeline(proj).lane_clip_spans("host")
        win_held_spans = windowed_raw_track_cache(
            spans, [wav, wav], TimelineWindow(1.0, 8.0, {}), BASE
        )
        assert win_held_spans is not None
        defaults = load_defaults()
        whole_clips = build_track_rms_caches(
            proj, track_ids=["host"], unprocessed=True, defaults=defaults
        ).caches["host"]
        assert np.array_equal(
            _bits(win_held_spans.window(1.2, 7.8)), _bits(whole_clips.window(1.2, 7.8))
        )


def test_windowed_raw_rms_edge_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mp3 = tmp_path / "raw" / "clip.mp3"
    mp3.parent.mkdir(parents=True, exist_ok=True)
    mp3.write_bytes(b"not-a-wav")
    assert wav_non_native_info(mp3, 8000) is None
    assert windowed_wav_cache(mp3, 0.0, 1.0, BASE) is None

    corrupt = tmp_path / "raw" / "corrupt.wav"
    corrupt.write_bytes(b"RIFF\x00\x00\x00\x00BAD")
    assert wav_non_native_info(corrupt, 8000) is None

    empty_wav = tmp_path / "raw" / "empty.wav"
    _write_wav(empty_wav, np.zeros(0), rate=SR)
    assert wav_non_native_info(empty_wav, 8000) is None

    wav = tmp_path / "raw" / "host.wav"
    _write_wav(wav, np.zeros(SR * 4), rate=SR)
    assert _read_raw_window_slice(corrupt, 0, 100, BASE) is None
    with batch_scope():
        ungated_audio.load_mono_full(wav, sample_rate=8000)
        assert _read_raw_window_slice(wav, -1, 100, BASE) is None
        assert _read_raw_window_slice(wav, 0, 999_999, BASE) is None

    # Negative timeline_start / zero-total-size / sub-sample zero-cell guards
    proj = EpisodeProject.create("guards", str(tmp_path))
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=4.0, sample_rate=SR),
        )
    ]
    proj.clips = [
        Clip(id="neg", track_id="host", source_start=0.0, source_end=1.0, timeline_start=-0.5)
    ]
    assert (
        windowed_raw_track_cache(
            SessionTimeline(proj).lane_clip_spans("host"), [wav], TimelineWindow(0.0, 1.0, {}), BASE
        )
        is None
    )

    proj.clips = [
        Clip(id="tiny", track_id="host", source_start=0.0, source_end=1e-6, timeline_start=0.0)
    ]
    assert (
        windowed_raw_track_cache(
            SessionTimeline(proj).lane_clip_spans("host"), [wav], TimelineWindow(0.0, 1.0, {}), BASE
        )
        is None
    )

    # Zero-cell skipped in loop + slice returning None mid-loop (unscaled & scaled)
    proj.clips = [
        Clip(id="sub", track_id="host", source_start=0.0, source_end=1e-6, timeline_start=0.1),
        Clip(id="ok", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.5),
    ]
    win_sub = windowed_raw_track_cache(
        SessionTimeline(proj).lane_clip_spans("host"),
        [wav, wav],
        TimelineWindow(0.0, 1.0, {}),
        BASE,
    )
    assert win_sub is not None

    monkeypatch.setattr(
        "podcast_mcp.engines.windowed_raw_rms._read_raw_window_slice",
        lambda *a, **k: None,
    )
    assert (
        windowed_raw_track_cache(
            SessionTimeline(proj).lane_clip_spans("host"),
            [wav, wav],
            TimelineWindow(0.5, 1.5, {}),
            BASE,
        )
        is None
    )
    proj.clips = [
        Clip(
            id="scaled",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
            timing=ClipTiming(drift_ppm=800, steps=[]),
        )
    ]
    assert (
        windowed_raw_track_cache(
            SessionTimeline(proj).lane_clip_spans("host"),
            [wav],
            TimelineWindow(0.0, 1.0, {}),
            BASE,
        )
        is None
    )


def test_multi_clip_one_cut_approve_hits_first_window_and_matches_whole_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "0")
    defaults = load_defaults()

    proj = _project(tmp_path / "win", cuts=(28.0,), seconds=70)
    # Contiguous untouched split clips tiling 0..70s cleanly with zero removed audio.
    proj.clips = [
        Clip(id="h0", track_id="host", source_start=0.0, source_end=20.0, timeline_start=0.0),
        Clip(id="h1", track_id="host", source_start=20.0, source_end=45.0, timeline_start=20.0),
        Clip(id="h2", track_id="host", source_start=45.0, source_end=70.0, timeline_start=45.0),
        Clip(id="g0", track_id="guest", source_start=0.0, source_end=35.0, timeline_start=0.0),
        Clip(id="g1", track_id="guest", source_start=35.0, source_end=70.0, timeline_start=35.0),
    ]
    record_track_level_profiles(proj)
    whole_proj = proj.model_copy(deep=True)
    _clear_process_audio()

    # 1-cut approve on an untouched multi-clip split project hits _first_window with zero whole decodes.
    def forbid(*_args, **_kwargs):
        raise AssertionError("unexpected whole-track decode on multi-clip 1-cut approve")

    first_hits: list[bool] = []
    real_first = cut_proof.CarriedTimelineRms._first_window

    def spy_first(*args):
        found = real_first(*args)
        first_hits.append(found is not None)
        return found

    monkeypatch.setattr(cut_proof.CarriedTimelineRms, "_first_window", spy_first)
    monkeypatch.setattr(cut_proof, "shared_timeline_rms_caches", forbid)
    monkeypatch.setattr(TrackRmsCache, "from_recording", classmethod(lambda cls, *a, **k: forbid()))
    monkeypatch.setattr(ungated_audio, "raw_tracks_on_timeline", forbid)

    assert approve_edits(proj, ["c0"], defaults=defaults) == 1
    assert first_hits == [True]

    # Compare against whole build on identical starting state.
    monkeypatch.undo()
    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "0")
    monkeypatch.setattr(cut_proof.CarriedTimelineRms, "_first_window", lambda *_a: None)
    _clear_process_audio()
    assert approve_edits(whole_proj, ["c0"], defaults=defaults) == 1
    assert [
        (c.track_id, c.source_start, c.source_end, c.timeline_start, c.fade_in_ms, c.fade_out_ms)
        for c in proj.clips
    ] == [
        (c.track_id, c.source_start, c.source_end, c.timeline_start, c.fade_in_ms, c.fade_out_ms)
        for c in whole_proj.clips
    ]


def test_multi_clip_raw_window_falls_back_on_low_coverage_overlap_or_drift(tmp_path: Path) -> None:
    proj = _project(tmp_path, cuts=(), seconds=60)
    record_track_level_profiles(proj)
    record_dir = proj.artifacts_dir() / "level_profiles"

    # 1. Any <100% coverage (including 86.7% [0..52] of 60s) falls back to None.
    proj.clips = [
        Clip(id="short", track_id="host", source_start=0.0, source_end=20.0, timeline_start=0.0)
    ]
    assert cut_proof._raw_recording_window(proj, "host", 2.0, 8.0, record_dir) is None
    proj.clips = [
        Clip(id="tail_cut", track_id="host", source_start=0.0, source_end=52.0, timeline_start=0.0)
    ]
    assert cut_proof._raw_recording_window(proj, "host", 2.0, 8.0, record_dir) is None

    # 2. Overlapping timeline clips fall back to None.
    proj.clips = [
        Clip(id="a", track_id="host", source_start=0.0, source_end=32.0, timeline_start=0.0),
        Clip(id="b", track_id="host", source_start=28.0, source_end=60.0, timeline_start=28.0),
    ]
    assert cut_proof._raw_recording_window(proj, "host", 2.0, 8.0, record_dir) is None

    # 3. Drifting time_scale != 1.0 falls back to None.
    proj.clips = [
        Clip(
            id="drift",
            track_id="host",
            source_start=0.0,
            source_end=60.0,
            timeline_start=0.0,
            timing=ClipTiming(drift_ppm=800, steps=[]),
        )
    ]
    assert cut_proof._raw_recording_window(proj, "host", 2.0, 8.0, record_dir) is None

    # 4. Ripple cut with missing audio ([0..18] + [20..60]) falls back to None.
    proj.clips = [
        Clip(id="a", track_id="host", source_start=0.0, source_end=18.0, timeline_start=0.0),
        Clip(id="b", track_id="host", source_start=20.0, source_end=60.0, timeline_start=18.0),
    ]
    assert cut_proof._raw_recording_window(proj, "host", 2.0, 8.0, record_dir) is None

    # 5. Gap in timeline ([0..20] + [22..60]) falls back to None.
    proj.clips = [
        Clip(id="a", track_id="host", source_start=0.0, source_end=20.0, timeline_start=0.0),
        Clip(id="b", track_id="host", source_start=22.0, source_end=60.0, timeline_start=22.0),
    ]
    assert cut_proof._raw_recording_window(proj, "host", 2.0, 8.0, record_dir) is None

    # 6. Exact 100% contiguous multi-clip tiling succeeds.
    proj.clips = [
        Clip(id="a", track_id="host", source_start=0.0, source_end=20.0, timeline_start=0.0),
        Clip(id="b", track_id="host", source_start=20.0, source_end=60.0, timeline_start=20.0),
    ]
    win = cut_proof._raw_recording_window(proj, "host", 2.0, 8.0, record_dir)
    assert isinstance(win, WindowedTrackRmsCache)


def _adversarial_tail_cut_project(tmp_path: Path) -> EpisodeProject:
    """60s recording where loud [52..60] (-6 dBFS) was cut away, leaving [0..52] (86.7%) quiet."""
    seconds = 60
    rng = np.random.default_rng(7452)
    t = np.arange(seconds * SR) / SR

    host = rng.normal(0.0, 10 ** (-72.0 / 20.0), seconds * SR)
    host_amp = (10 ** (-18.0 / 20.0)) * np.sqrt(2.0)
    for start in (2.0, 6.0, 10.1, 15.0, 22.0, 30.0, 40.0, 48.0):
        dur = 0.8 if start == 10.1 else 1.0
        mask = (t >= start) & (t < start + dur)
        host[mask] += host_amp * np.sin(2.0 * np.pi * 220.0 * t[mask])

    guest = rng.normal(0.0, 10 ** (-80.0 / 20.0), seconds * SR)
    guest_speech_amp = (10 ** (-46.0 / 20.0)) * np.sqrt(2.0)
    for start in range(2, 50, 3):
        if 8 <= start <= 12:
            continue
        mask = (t >= start) & (t < start + 1.2)
        guest[mask] += guest_speech_amp * np.sin(2.0 * np.pi * 260.0 * t[mask])
    # Peer speech at -44 dBFS during the host cut [10.1..10.9].
    peer_mask = (t >= 10.1) & (t < 10.9)
    guest[peer_mask] += (
        (10 ** (-44.0 / 20.0)) * np.sqrt(2.0) * np.sin(2.0 * np.pi * 310.0 * t[peer_mask])
    )
    # Loud -6 dBFS tail [52..60] (13.3% of 60s) dominates the raw recording's 90th percentile.
    loud_mask = t >= 52.0
    guest[loud_mask] += (
        (10 ** (-6.0 / 20.0)) * np.sqrt(2.0) * np.sin(2.0 * np.pi * 280.0 * t[loud_mask])
    )

    project = EpisodeProject.create("tail_cut_adversarial", str(tmp_path))
    for tid, sig in (("host", host), ("guest", guest)):
        _write_wav(tmp_path / "raw" / f"{tid}.wav", sig)
        project.timeline.tracks.append(
            Track(
                id=tid,
                label=tid.title(),
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=seconds, sample_rate=SR),
            )
        )
        # Only [0..52] (86.7%) remains on the timeline after cutting away [52..60].
        project.clips.append(
            Clip(
                id=f"{tid}_kept",
                track_id=tid,
                source_start=0.0,
                source_end=52.0,
                timeline_start=0.0,
            )
        )
    project.timeline.duration_sec = 52.0
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=6.0, end=7.0),
                TranscriptWord(text="um", start=10.1, end=10.9),
                TranscriptWord(text="world", start=15.0, end=16.0),
            ],
        ),
        Transcript(
            track_id="guest",
            words=[
                TranscriptWord(text="quiet", start=2.0, end=3.2),
                TranscriptWord(text="reply", start=17.0, end=18.2),
            ],
        ),
    ]
    project.edit_decisions = [
        EditDecision(
            id="c0",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=10.1,
            end=10.9,
            reason="filler:um",
            scope="session",
            applied=False,
        )
    ]
    return project


def test_cut_tail_loud_recording_does_not_drop_peer_speech_hold_unchained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "1")
    monkeypatch.setenv(verdict_cache.VERIFY_ENV, "1")
    verdict_cache._STORE.clear()
    defaults = load_defaults()

    proj = _adversarial_tail_cut_project(tmp_path)
    record_track_level_profiles(proj)
    whole_proj = proj.model_copy(deep=True)
    strict_proj = proj.model_copy(deep=True)
    _clear_process_audio()

    # Precompute + approve with PODCAST_VERDICT_VERIFY=1 must never crash and must hold peer speech.
    assert precompute_verdicts(proj, ["c0"], defaults=defaults) == 1
    held_win: list = []
    assert approve_edits(proj, ["c0"], defaults=defaults, held_out=held_win) == 0
    assert len(held_win) == 1
    assert held_win[0].code == "peer_speech"
    assert "guest is speaking" in held_win[0].reason.lower()

    with pytest.raises(ScopeChangedAtApproval):
        approve_edits(strict_proj, ["c0"], defaults=defaults)

    # Whole build reaches the exact same peer-speech hold.
    verdict_cache._STORE.clear()
    monkeypatch.setattr(cut_proof.CarriedTimelineRms, "_first_window", lambda *_a: None)
    _clear_process_audio()
    held_whole: list = []
    assert approve_edits(whole_proj, ["c0"], defaults=defaults, held_out=held_whole) == 0
    assert [(h.code, h.reason) for h in held_whole] == [(h.code, h.reason) for h in held_win]


def test_untouched_recording_spans_strict_tiling_and_plain_clip_guards(tmp_path: Path) -> None:
    proj = _project(tmp_path, cuts=(), seconds=20)
    assert untouched_recording_spans((), 0) == (False, None)
    assert untouched_recording_spans((), 160_000) == (True, None)

    # Two contiguous split clips tile [0..20s] cleanly.
    proj.clips = [
        Clip(id="a", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0),
        Clip(id="b", track_id="host", source_start=10.0, source_end=20.0, timeline_start=10.0),
    ]
    spans = SessionTimeline(proj).lane_clip_spans("host")
    assert untouched_recording_spans(spans, 160_000, require_plain_clips=True) == (True, None)
    assert untouched_recording_spans(spans, 159_999, require_plain_clips=True) == (False, None)

    # Plain-clip modifiers pass with require_plain_clips=False and fail with require_plain_clips=True.
    modifiers = [
        {"fade_in_ms": 10},
        {"fade_out_ms": 10},
        {"gain_db": -3.0},
        {"mute_regions": [ClipMuteRegion(start_s=2.0, end_s=3.0)]},
        {
            "bleed_restore": ClipBleedRestore(
                source_sha256="0" * 64, regions=[SourceSpan(start_s=1.0, end_s=2.0)]
            )
        },
        {"join_in_mode": ClipJoinMode.CROSSFADE},
    ]
    for updates in modifiers:
        proj.clips = [
            Clip(
                id="a",
                track_id="host",
                source_start=0.0,
                source_end=10.0,
                timeline_start=0.0,
            ),
            Clip(
                id="b",
                track_id="host",
                source_start=10.0,
                source_end=20.0,
                timeline_start=10.0,
                **updates,
            ),
        ]
        mod_spans = SessionTimeline(proj).lane_clip_spans("host")
        assert untouched_recording_spans(mod_spans, 160_000, require_plain_clips=False) == (
            True,
            None,
        )
        assert untouched_recording_spans(mod_spans, 160_000, require_plain_clips=True) == (
            False,
            None,
        )


def test_build_track_rms_caches_reuses_recorded_profile_for_untouched_raw_tracks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    defaults = load_defaults()
    proj = _project(tmp_path, cuts=(), seconds=20)
    # Split guest into 4 contiguous tiling clips covering the full recording seamlessly.
    proj.clips = [
        Clip(
            id="host_full", track_id="host", source_start=0.0, source_end=20.0, timeline_start=0.0
        ),
        Clip(id="g0", track_id="guest", source_start=0.0, source_end=5.0, timeline_start=0.0),
        Clip(id="g1", track_id="guest", source_start=5.0, source_end=10.0, timeline_start=5.0),
        Clip(id="g2", track_id="guest", source_start=10.0, source_end=15.0, timeline_start=10.0),
        Clip(id="g3", track_id="guest", source_start=15.0, source_end=20.0, timeline_start=15.0),
    ]
    record_track_level_profiles(proj)
    _clear_process_audio()

    built = build_track_rms_caches(
        proj, unprocessed=True, share_recording_reads=True, defaults=defaults
    )
    assert built.caches["host"].recording_profile is not None
    assert built.caches["guest"].recording_profile is not None

    monkeypatch.setattr(
        "podcast_mcp.engines.pcm_cache.track_profile",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("should not recompute profile")),
    )
    assert built.caches["host"].profile is built.caches["host"].recording_profile
    assert built.caches["guest"].profile is built.caches["guest"].recording_profile

    # A faded or ignored-word track does not attach recording_profile blindly.
    proj.clips[0].fade_in_ms = 20
    proj.transcripts[1].words[0].ignored = True
    _clear_process_audio()
    built_modified = build_track_rms_caches(
        proj, unprocessed=True, share_recording_reads=True, defaults=defaults
    )
    assert built_modified.caches["host"].recording_profile is None
    assert built_modified.caches["guest"].recording_profile is None
