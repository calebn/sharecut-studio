"""Multichannel WAV decoding and pre-compression de-bleed channel behavior."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.align import read_wav_mono_window
from podcast_mcp.engines.debleed_pipeline import run_project_debleed, write_restored_debleed_wav
from podcast_mcp.engines.ungated_audio import load_wav_channels_window
from podcast_mcp.models import Clip, EpisodeProject, MediaAsset, Track, TrackRole
from test_wav_util import extensible_wav

RATE = 16_000


def _write_multichannel_wav(path: Path, samples: np.ndarray, sample_rate: int = RATE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(np.rint(samples * 32767.0), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(pcm.shape[1])
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm.tobytes())


def _read_multichannel_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as handle:
        ch = handle.getnchannels()
        raw = np.frombuffer(handle.readframes(handle.getnframes()), dtype="<i2")
        return raw.reshape(-1, ch)


@pytest.mark.parametrize("channels", [1, 2, 4])
def test_load_wav_channels_and_mono_window_decode_multichannel_extensible(
    tmp_path: Path, channels: int
) -> None:
    t = np.arange(RATE) / RATE
    cols = [0.25 * np.sin(2 * np.pi * (220.0 + 70.0 * idx) * t) for idx in range(channels)]
    pcm = np.clip(np.rint(np.column_stack(cols) * 32767.0), -32768, 32767).astype("<i2")
    wav_path = tmp_path / f"ch{channels}.wav"
    wav_path.write_bytes(extensible_wav(pcm, rate=RATE))

    mono, nbytes = read_wav_mono_window(wav_path, start_sec=0.0, duration_sec=1.0, out_rate=RATE)
    assert nbytes == RATE * channels * 2
    assert mono.shape == (RATE,)
    assert np.sqrt(np.mean(mono**2)) > 0.05
    if channels <= 2:
        loaded = load_wav_channels_window(
            wav_path, start_sec=0.0, duration_sec=1.0, sample_rate=RATE
        )
        assert loaded.shape == (RATE, channels)


@pytest.mark.parametrize("channels", [1, 2, 4])
def test_write_restored_debleed_wav_preserves_channel_count(tmp_path: Path, channels: int) -> None:
    t = np.arange(RATE) / RATE
    cols = [0.4 * np.sin(2 * np.pi * (260.0 + 80.0 * idx) * t) for idx in range(channels)]
    raw = np.column_stack(cols)
    attenuated = raw.copy()
    attenuated[int(0.1 * RATE) : int(0.9 * RATE)] *= 0.1

    raw_path = tmp_path / "raw.wav"
    debleed_path = tmp_path / "debleed.wav"
    out_path = tmp_path / "restored.wav"
    _write_multichannel_wav(raw_path, raw)
    _write_multichannel_wav(debleed_path, attenuated)

    write_restored_debleed_wav(debleed_path, raw_path, [(0.3, 0.6)], out_path)
    out = _read_multichannel_wav(out_path)
    assert out.shape == (RATE, channels)
    inner = slice(int(0.35 * RATE), int(0.55 * RATE))
    outer = slice(int(0.70 * RATE), int(0.85 * RATE))
    assert (
        np.abs(out[inner]).mean() > np.abs(_read_multichannel_wav(debleed_path)[inner]).mean() * 4
    )
    np.testing.assert_array_equal(out[outer], _read_multichannel_wav(debleed_path)[outer])


def test_precompression_debleed_accepts_stereo_dialogue_tracks(tmp_path: Path) -> None:
    rng = np.random.default_rng(7)
    n = 16 * RATE
    t = np.arange(n) / RATE
    host_voice = np.zeros(n)
    guest_voice = np.zeros(n)
    host_voice[RATE : 6 * RATE] = 0.35 * np.sin(2 * np.pi * 150.0 * t[RATE : 6 * RATE])
    guest_voice[8 * RATE : 14 * RATE] = 0.35 * np.sin(2 * np.pi * 240.0 * t[8 * RATE : 14 * RATE])
    noise = rng.normal(0.0, 0.001, (n, 2))
    host_stereo = (
        np.column_stack((host_voice, host_voice))
        + 0.15 * np.column_stack((guest_voice, guest_voice))
        + noise
    )
    guest_stereo = np.column_stack((guest_voice, guest_voice)) + noise

    ws = tmp_path / "stereo_ep"
    project = EpisodeProject.create("stereo-debleed", str(ws))
    project.ensure_dirs()
    _write_multichannel_wav(ws / "raw" / "host.wav", host_stereo)
    _write_multichannel_wav(ws / "raw" / "guest.wav", guest_stereo)
    for tid in ("host", "guest"):
        project.timeline.tracks.append(
            Track(
                id=tid,
                label=tid.title(),
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=16.0),
            )
        )
        project.timeline.clips.append(
            Clip(
                id=f"c_{tid}",
                track_id=tid,
                source_start=0.0,
                source_end=16.0,
                timeline_start=0.0,
            )
        )

    results = run_project_debleed(project, load_defaults())
    assert len(results) == 2
    assert all(r.track_id in ("host", "guest") for r in results)
