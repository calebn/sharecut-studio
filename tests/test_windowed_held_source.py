"""Parity and fallback tests for windowed held-source audio checks (#4461)."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import (
    cut_effects,
    cut_safety,
    cut_trim,
    windowed_source_cache,
)
from podcast_mcp.edits.audio_cache import (
    JUMP_SAMPLE_RATE,
    WAVEFORM_SAMPLE_RATE,
    TrackAudioCache,
    recording_audio_cache,
)
from podcast_mcp.edits.ripple import plan_trim
from podcast_mcp.engines.level_profile import SILENT
from podcast_mcp.engines.pcm_cache import TrackRmsCache
from podcast_mcp.engines.windowed_rms import WindowedTrackRmsCache
from podcast_mcp.models import (
    Clip,
    CutIntent,
    EditMode,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)


def _write_wav(path: Path, samples: np.ndarray, *, sample_rate: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    channels = 1 if samples.ndim == 1 else samples.shape[1]
    pcm = np.clip(np.rint(samples * 32767.0), -32768, 32767).astype("<i2").tobytes()
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return path


def _synthetic_dialogue(
    seconds: float, *, sample_rate: int, channels: int = 1, seed: int = 19
) -> np.ndarray:
    """Room noise with voiced speech bursts and a breath-like unvoiced burst."""
    n = round(seconds * sample_rate)
    rng = np.random.default_rng(seed)
    audio = rng.normal(0.0, 0.0005, (n, channels))
    t = np.arange(n, dtype=np.float64) / sample_rate
    for start, dur, f0 in ((2.0, 1.0, 155.0), (10.0, 1.2, 180.0), (20.0, 0.8, 140.0)):
        lo = round(start * sample_rate)
        hi = min(n, round((start + dur) * sample_rate))
        if hi > lo:
            voiced = (
                0.22 * np.sin(2 * np.pi * f0 * t[lo:hi])
                + 0.11 * np.sin(2 * np.pi * 2 * f0 * t[lo:hi])
                + 0.05 * np.sin(2 * np.pi * 3 * f0 * t[lo:hi])
            )
            audio[lo:hi] += voiced[:, None]
    # Add a soft unvoiced breath-like burst at 14.0..14.25 s.
    b0, b1 = round(14.0 * sample_rate), min(n, round(14.25 * sample_rate))
    if b1 > b0:
        audio[b0:b1] += rng.normal(0.0, 0.012, (b1 - b0, channels))
    return audio[:, 0] if channels == 1 else audio


def _make_project(
    tmp_path: Path, *, seconds: float, sample_rate: int, channels: int = 1
) -> tuple[EpisodeProject, Path]:
    wav = _write_wav(
        tmp_path / "raw" / "host.wav",
        _synthetic_dialogue(seconds, sample_rate=sample_rate, channels=channels),
        sample_rate=sample_rate,
    )
    project = EpisodeProject.create("windowed-held", str(tmp_path))
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=seconds),
        )
    ]
    project.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=seconds, timeline_start=0.0)
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=2.0, end=3.0),
                TranscriptWord(text="middle", start=10.0, end=11.2),
                TranscriptWord(text="closing", start=20.0, end=20.8),
            ],
        )
    ]
    return project, wav


@pytest.mark.parametrize("sample_rate", [16000, 44100, 48000])
@pytest.mark.parametrize("channels", [1, 2])
def test_windowed_assess_held_source_matches_full_cache(
    tmp_path: Path, sample_rate: int, channels: int
) -> None:
    project, wav = _make_project(tmp_path, seconds=25.0, sample_rate=sample_rate, channels=channels)
    defaults = load_defaults()
    full_cache = recording_audio_cache(wav)

    spans = [
        (0.0, 0.5),  # start of file in silence
        (5.0, 6.0),  # silence between words
        (10.3, 10.7),  # straddling voiced speech + word_edge
        (14.05, 14.2),  # breath region
        (24.2, 25.0),  # tail up to EOF
        (26.0, 27.0),  # past EOF -> audio_unavailable
    ]
    for start, end in spans:
        windowed = windowed_source_cache.windowed_recording_audio_cache(
            project, wav, start, end, min_duration_sec=0.0, max_window_fraction=1.0
        )
        assert windowed is not None
        got = cut_safety.assess_held_source(
            project, "host", start, end, defaults=defaults, audio_cache=windowed
        )
        expected = cut_safety.assess_held_source(
            project, "host", start, end, defaults=defaults, audio_cache=full_cache
        )
        assert got == expected, f"mismatch at ({start}, {end}) sr={sample_rate} ch={channels}"


def test_complete_effect_acoustics_falls_back_on_window_miss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, wav = _make_project(tmp_path, seconds=25.0, sample_rate=16000)
    candidate = project.model_copy(deep=True)
    candidate.clips[0].source_start = 10.5
    effects = cut_effects.completed_audio_effects(
        project, candidate, frozenset({"trim-1"}), defaults=load_defaults()
    )
    expected = cut_safety.complete_effect_acoustics(project, effects, defaults=load_defaults())

    # Inject a deliberately too-narrow windowed cache to force WindowMiss -> full fallback.
    narrow = WindowedTrackRmsCache(
        np.zeros(160, dtype=np.float32),
        first_index=0,
        total_size=25 * WAVEFORM_SAMPLE_RATE,
        sample_rate=WAVEFORM_SAMPLE_RATE,
        profile=SILENT,
    )
    tiny_cache = TrackAudioCache(
        jump=WindowedTrackRmsCache(
            np.empty(0, dtype=np.float32),
            first_index=0,
            total_size=25 * JUMP_SAMPLE_RATE,
            sample_rate=JUMP_SAMPLE_RATE,
            profile=SILENT,
        ),
        waveform=narrow,
    )
    full_fallbacks: list[Path] = []
    real_full = cut_safety.recording_audio_cache

    def counted_full(path: Path) -> TrackAudioCache:
        full_fallbacks.append(path)
        return real_full(path)

    monkeypatch.setattr(cut_safety, "recording_audio_cache", counted_full)
    monkeypatch.setattr(
        windowed_source_cache, "windowed_recording_audio_cache", lambda *_a, **_k: tiny_cache
    )
    monkeypatch.setattr(windowed_source_cache, "MIN_WINDOWED_RECORDING_SEC", 0.0)

    got = cut_safety.complete_effect_acoustics(project, effects, defaults=load_defaults())
    assert got == expected
    assert full_fallbacks == [wav.resolve()]


def test_long_recording_apply_trim_uses_windowed_read_without_full_decode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, wav = _make_project(tmp_path, seconds=65.0, sample_rate=16000)
    defaults = load_defaults()
    full_cache = recording_audio_cache(wav)

    # 1. Safe trim in quiet air (5.0 -> 6.0 s) succeeds with zero full-file decodes.
    monkeypatch.setattr(
        TrackRmsCache,
        "from_recording",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("must not decode full recording")),
    )
    plan_safe = plan_trim(project, "c1", "in", 5.5, mode=EditMode.RIPPLE)
    holds_safe = cut_trim.trim_holds(
        project, plan_safe, application_intent=CutIntent.PROGRAMMATIC, defaults=defaults
    )
    assert holds_safe == []

    # 2. Trim cutting through voiced speech at 10.5 s refuses with the exact same hold as full decode.
    plan_voiced = plan_trim(project, "c1", "in", 10.5, mode=EditMode.RIPPLE)
    holds_windowed = cut_trim.trim_holds(
        project, plan_voiced, application_intent=CutIntent.PROGRAMMATIC, defaults=defaults
    )
    assert holds_windowed
    expected_acoustics = cut_safety.assess_held_source(
        project, "host", 0.0, 10.5, defaults=defaults, audio_cache=full_cache
    )
    assert expected_acoustics.needs_review
    assert any(flag in (holds_windowed[0].detail or "") for flag in expected_acoustics.flags)


def test_peer_profile_prefetch_runs_for_ripple_trim_and_not_general_voice_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.edits import speech_energy_guard
    from podcast_mcp.engines.level_profile import _FILE_PROFILES

    project, _ = _make_project(tmp_path, seconds=25.0, sample_rate=16000)
    guest_wav = _write_wav(
        tmp_path / "raw" / "guest.wav",
        _synthetic_dialogue(25.0, sample_rate=16000, seed=29),
        sample_rate=16000,
    )
    project.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=25.0),
        )
    )
    project.clips.append(
        Clip(id="c2", track_id="guest", source_start=0.0, source_end=25.0, timeline_start=0.0)
    )
    defaults = load_defaults()
    _FILE_PROFILES.clear()

    pool_sizes: list[int | None] = []
    real_run_parallel = windowed_source_cache.run_parallel

    def spy_parallel(*args, **kwargs):
        pool_sizes.append(kwargs.get("max_workers"))
        return real_run_parallel(*args, **kwargs)

    monkeypatch.setattr(windowed_source_cache, "run_parallel", spy_parallel)

    # General _voice_refs must not spawn a prefetch pool.
    speech_energy_guard._voice_refs(project, ["host", "guest"], None)
    assert pool_sizes == []

    # Ripple TrimClipEdge prefetches missing 8 kHz peer profiles in parallel.
    _FILE_PROFILES.clear()
    plan = plan_trim(project, "c1", "in", 0.5, mode=EditMode.RIPPLE)
    cut_trim.trim_holds(project, plan, application_intent=CutIntent.PROGRAMMATIC, defaults=defaults)
    assert guest_wav.exists()
    assert pool_sizes == [2]


def test_complete_effect_acoustics_prefetches_profiles_and_windows_in_parallel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.engines.level_profile import _FILE_PROFILES
    from podcast_mcp.util.batch_scope import batch_scope

    project, host_wav = _make_project(tmp_path, seconds=70.0, sample_rate=48_000)
    guest_wav = _write_wav(
        tmp_path / "raw" / "guest.wav",
        _synthetic_dialogue(70.0, sample_rate=48_000, seed=31),
        sample_rate=48_000,
    )
    project.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=70.0),
        )
    )
    project.clips.append(
        Clip(id="c2", track_id="guest", source_start=0.0, source_end=70.0, timeline_start=0.0)
    )
    candidate = project.model_copy(deep=True)
    # Trim both tracks at 5.5s so complete_effect_acoustics has eligible effects on 2 recordings.
    for clip in candidate.clips:
        clip.source_start = 5.5
    defaults = load_defaults()
    effects = cut_effects.completed_audio_effects(
        project, candidate, frozenset({"trim-both"}), defaults=defaults
    )
    assert len({e.recording for e in effects}) == 2

    _FILE_PROFILES.clear()
    parallel_calls: list[tuple[int, int | None]] = []
    real_run_parallel = windowed_source_cache.run_parallel

    def spy_parallel(items, fn, *, max_workers=None):
        parallel_calls.append((len(items), max_workers))
        return real_run_parallel(items, fn, max_workers=max_workers)

    monkeypatch.setattr(windowed_source_cache, "run_parallel", spy_parallel)

    with batch_scope():
        prefetched_holds = cut_safety.complete_effect_acoustics(project, effects, defaults=defaults)

    # Stage A (2 missing 16 kHz profiles) + Stage B (2 distinct bounded windows).
    assert len(parallel_calls) == 2
    assert parallel_calls[0][0] == 2
    assert parallel_calls[1][0] == 2
    assert host_wav.exists() and guest_wav.exists()

    # Parity with un-prefetched execution.
    monkeypatch.setattr(windowed_source_cache, "prefetch_effect_windows", lambda *_a, **_k: {})
    with batch_scope():
        serial_holds = cut_safety.complete_effect_acoustics(project, effects, defaults=defaults)
    assert prefetched_holds == serial_holds

    # Error resilience: a missing recording during prefetch never crashes and still marks audio_unavailable.
    monkeypatch.undo()
    guest_wav.unlink()
    _FILE_PROFILES.clear()
    with batch_scope():
        missing_holds = cut_safety.complete_effect_acoustics(project, effects, defaults=defaults)
    assert any(h.detail and "audio_unavailable" in h.detail for h in missing_holds)
