"""One join is rated from a few slices of a long recording, exactly as from the whole of it (#6503)."""

from __future__ import annotations

import os
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import join_continuity as jc
from podcast_mcp.edits import recording_slices as rs
from podcast_mcp.edits.recording_slices import RecordingSlices, join_samples, once_per_recording
from podcast_mcp.engines.windowed_rms import WindowedTrackRmsCache
from podcast_mcp.models import Clip, EpisodeProject, MediaAsset, Track, TrackRole, load_project
from podcast_mcp.util.tracks import track_audio_path

RATE = 16_000
SECONDS = 64.0


def _record(path: Path, *, rate: int, channels: int, seconds: float = SECONDS) -> None:
    """Noise that swells and fades like speech, so every join has something to rate."""
    rng = np.random.default_rng(7)
    t = np.arange(int(rate * seconds)) / rate
    swell = 0.02 + 0.2 * np.clip(np.sin(2 * np.pi * 0.7 * t), 0.0, None)
    tone = np.sin(2 * np.pi * 180.0 * t)
    audio = np.stack(
        [swell * (tone + 0.4 * rng.standard_normal(t.size)) for _ in range(channels)], axis=1
    )
    with wave.open(str(path), "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())


@pytest.fixture
def project(minimal_project: Path, monkeypatch: pytest.MonkeyPatch) -> EpisodeProject:
    monkeypatch.setattr(rs, "MIN_SLICED_RECORDING_SEC", 60.0)
    project = load_project(minimal_project)
    recording = project.workspace_path() / "raw" / "host.wav"
    recording.parent.mkdir(parents=True, exist_ok=True)
    media = MediaAsset(path="raw/host.wav", duration_sec=SECONDS)
    project.tracks = [Track(id="host", label="Host", role=TrackRole.DIALOGUE, media=media)]
    _record(recording, rate=48_000, channels=1)
    project.clips = [
        Clip(id="a", track_id="host", source_start=0.0, source_end=20.0, timeline_start=0.0),
        Clip(id="b", track_id="host", source_start=21.3, source_end=SECONDS, timeline_start=20.0),
    ]
    return project


def _whole(project: EpisodeProject) -> np.ndarray:
    return jc._resolve_source_samples(project, "host", RATE)


def _never(*_args: object) -> np.ndarray:
    raise AssertionError("the whole recording was decoded")


@pytest.mark.parametrize(("rate", "channels"), [(48_000, 2), (32_000, 2), (44_100, 1), (RATE, 1)])
def test_slices_are_the_whole_decode(project: EpisodeProject, rate: int, channels: int) -> None:
    _record(track_audio_path(project, "host"), rate=rate, channels=channels)
    slices = join_samples(project, "host", RATE, _never)
    whole = _whole(project)
    assert isinstance(slices, RecordingSlices)
    assert slices.size == whole.size
    end = whole.size
    for lo, hi in [(0, 720), (5, 6), (300_000, 300_720), (300_100, 300_900), (end - 720, end)]:
        np.testing.assert_array_equal(slices[lo:hi], whole[lo:hi])
    past = slice(end - 100, end + 900)
    np.testing.assert_array_equal(slices[past], whole[past])
    assert slices[end : end + 720].size == slices[9:3].size == slices[end - 50 : 3].size == 0


@pytest.mark.parametrize("join_sec", [0.01, 5.0, 20.0, 33.337, 62.65])
def test_a_join_rates_the_same_without_the_whole_recording(
    project: EpisodeProject, join_sec: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    def rate() -> dict[str, object]:
        return jc.assess_existing_join(
            project, "host", join_sec, defaults=load_defaults()
        ).to_dict()

    with monkeypatch.context() as patch:
        patch.setattr(jc, "join_samples", lambda p, tid, sr, full: full(p, tid, sr))
        expected = rate()
    assert expected["natural_p95"] is not None
    monkeypatch.setattr(jc, "_resolve_source_samples", _never)
    assert rate() == expected


def test_a_stereo_recording_gets_the_same_verdict(
    project: EpisodeProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record(track_audio_path(project, "host"), rate=48_000, channels=2)
    defaults = load_defaults()
    sliced = jc.assess_existing_join(project, "host", 20.0, defaults=defaults)
    monkeypatch.setattr(jc, "join_samples", lambda p, tid, sr, full: full(p, tid, sr))
    whole = jc.assess_existing_join(project, "host", 20.0, defaults=defaults)
    assert sliced.to_dict() == whole.to_dict()


def test_a_slice_that_cannot_be_read_decodes_the_whole_recording_once(
    project: EpisodeProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    whole = _whole(project)
    decodes: list[int] = []

    def full(*_args: object) -> np.ndarray:
        decodes.append(1)
        return whole

    slices = join_samples(project, "host", RATE, full)
    assert not decodes
    monkeypatch.setattr(rs, "windowed_recording_rms_cache", lambda *_a, **_k: None)
    for lo in (400_000, 500_000):
        np.testing.assert_array_equal(slices[lo : lo + 720], whole[lo : lo + 720])
    assert decodes == [1]


def test_a_short_or_compressed_recording_is_decoded_at_once(
    project: EpisodeProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = track_audio_path(project, "host")
    _record(path, rate=48_000, channels=1, seconds=2.0)
    assert isinstance(join_samples(project, "host", RATE, jc._resolve_source_samples), np.ndarray)

    _record(path, rate=48_000, channels=1)
    assert isinstance(join_samples(project, "host", RATE, _never), RecordingSlices)
    monkeypatch.setattr(rs, "primary_track_recording", lambda *_a: (path, path))
    filled = np.zeros(4, dtype=np.float32)
    assert join_samples(project, "host", RATE, lambda *_a: filled) is filled
    gone = path.with_name("gone.wav")
    monkeypatch.setattr(rs, "primary_track_recording", lambda *_a: (gone, None))
    assert join_samples(project, "host", RATE, lambda *_a: filled) is filled


@pytest.mark.parametrize("claimed_bytes", [0xFFFFFFFF, 2 * RATE * 100])
@pytest.mark.parametrize("rate", [RATE, 48_000])
def test_a_header_that_claims_more_audio_than_the_file_has_is_not_sliced(
    project: EpisodeProject, rate: int, claimed_bytes: int
) -> None:
    path = track_audio_path(project, "host")
    _record(path, rate=rate, channels=1)
    payload = bytearray(path.read_bytes())
    assert payload[36:40] == b"data"
    payload[40:44] = (min(claimed_bytes * rate // RATE, 0xFFFFFFFF)).to_bytes(4, "little")
    path.write_bytes(payload)
    samples = join_samples(project, "host", RATE, jc._resolve_source_samples)
    assert isinstance(samples, np.ndarray)
    assert samples.size == RATE * SECONDS


def test_a_decode_already_held_is_reused(
    project: EpisodeProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = np.zeros(4, dtype=np.float32)
    monkeypatch.setattr(rs, "decode_held", lambda _path, rate: rate == RATE)
    assert join_samples(project, "host", RATE, lambda *_a: held) is held


def test_the_natural_baseline_is_kept_until_the_recording_changes(project: EpisodeProject) -> None:
    runs: list[int] = []

    def compute() -> None:
        runs.append(1)

    def read() -> RecordingSlices:
        slices = join_samples(project, "host", RATE, _never)
        assert isinstance(slices, RecordingSlices)
        return slices

    config = ("this test", project.workspace_path())
    assert once_per_recording(read(), config, compute) is None
    assert once_per_recording(read(), config, compute) is None
    assert len(runs) == 1
    once_per_recording(read(), (*config, "other"), compute)
    os.utime(track_audio_path(project, "host"), ns=(1, 1))
    once_per_recording(read(), config, compute)
    assert len(runs) == 3
    once_per_recording(np.zeros(3), config, compute)
    assert len(runs) == 4


def test_assess_existing_join_seeds_join_window_and_avoids_zero_read(
    project: EpisodeProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[float, float]] = []
    real_window = rs.windowed_recording_rms_cache

    def spy_window(
        path: Path, start_sec: float, end_sec: float, **kwargs: Any
    ) -> WindowedTrackRmsCache | None:
        calls.append((start_sec, end_sec))
        return real_window(path, start_sec, end_sec, **kwargs)

    monkeypatch.setattr(rs, "windowed_recording_rms_cache", spy_window)
    cfg = jc.JoinContinuityConfig.from_defaults(load_defaults())
    no_cal = jc.JoinContinuityConfig(**{**cfg.__dict__, "calibrate": False})

    sliced = jc.assess_existing_join(project, "host", 20.0, config=no_cal, defaults=load_defaults())
    assert len(calls) == 2
    assert calls[0][0] > 19.0 and calls[0][1] > 21.0
    assert (0.0, 0.0) not in calls
    assert calls[1][0] > 60.0

    monkeypatch.setattr(jc, "join_samples", lambda p, tid, sr, full: full(p, tid, sr))
    whole = jc.assess_existing_join(project, "host", 20.0, config=no_cal, defaults=load_defaults())
    assert sliced.to_dict() == whole.to_dict()


def test_assess_existing_join_caps_seed_window_on_wide_gap(
    project: EpisodeProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    project.clips[1].source_start = 42.0
    calls: list[tuple[float, float]] = []
    real_window = rs.windowed_recording_rms_cache

    def spy_window(
        path: Path, start_sec: float, end_sec: float, **kwargs: Any
    ) -> WindowedTrackRmsCache | None:
        calls.append((start_sec, end_sec))
        return real_window(path, start_sec, end_sec, **kwargs)

    monkeypatch.setattr(rs, "windowed_recording_rms_cache", spy_window)
    cfg = jc.JoinContinuityConfig.from_defaults(load_defaults())
    no_cal = jc.JoinContinuityConfig(**{**cfg.__dict__, "calibrate": False})

    sliced = jc.assess_existing_join(project, "host", 20.0, config=no_cal, defaults=load_defaults())
    assert calls[0][1] - calls[0][0] < 2.0
    assert calls[0][0] < 20.0 < calls[0][1]

    monkeypatch.setattr(jc, "join_samples", lambda p, tid, sr, full: full(p, tid, sr))
    whole = jc.assess_existing_join(project, "host", 20.0, config=no_cal, defaults=load_defaults())
    assert sliced.to_dict() == whole.to_dict()
