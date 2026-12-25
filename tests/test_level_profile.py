"""Parity and fallback tests for fast chunked PCM WAV reads in ``engines.level_profile`` (#4461)."""

from __future__ import annotations

import struct
import wave
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.engines import level_profile
from podcast_mcp.engines.ungated_audio import load_mono_full


def _encode_pcm(samples: np.ndarray, width: int) -> bytes:
    if width == 2:
        return np.clip(np.rint(samples * 32767.0), -32768, 32767).astype("<i2").tobytes()
    if width == 3:
        ints = np.clip(np.rint(samples * 8388607.0), -8388608, 8388607).astype("<i4").reshape(-1)
        packed = np.empty((ints.size, 3), dtype=np.uint8)
        packed[:, 0] = ints & 0xFF
        packed[:, 1] = (ints >> 8) & 0xFF
        packed[:, 2] = (ints >> 16) & 0xFF
        return packed.tobytes()
    if width == 4:
        return (
            np.clip(np.rint(samples * 2147483647.0), -2147483648, 2147483647)
            .astype("<i4")
            .tobytes()
        )
    raise AssertionError(f"unsupported width {width}")


def _write_pcm_wav(path: Path, samples: np.ndarray, *, sample_rate: int, width: int) -> Path:
    channels = 1 if samples.ndim == 1 else samples.shape[1]
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(width)
        wf.setframerate(sample_rate)
        wf.writeframes(_encode_pcm(samples, width))
    return path


def _mixed_signal(sample_rate: int, channels: int, duration_sec: float = 2.0) -> np.ndarray:
    """Silence + ramp + speech-like tone bursts over room tone."""
    n = round(sample_rate * duration_sec)
    t = np.arange(n, dtype=np.float64) / sample_rate
    rng = np.random.default_rng(101 + sample_rate + channels)
    sig = rng.standard_normal((n, channels)) * 0.0015
    q1, q2 = n // 4, n // 2
    sig[:q1] = 0.0
    ramp = np.linspace(0.0, 0.25, q2 - q1, dtype=np.float64)[:, None]
    sig[q1:q2] += ramp * np.sin(2 * np.pi * 220.0 * t[q1:q2, None])
    burst = (
        0.15
        * np.sin(2 * np.pi * 165.0 * t[q2:, None])
        * (0.5 + 0.5 * np.sin(2 * np.pi * 4.0 * t[q2:, None]))
    )
    gains = np.array([[1.0, 0.6]], dtype=np.float64) if channels == 2 else 1.0
    sig[q2:] += burst * gains
    return sig[:, 0] if channels == 1 else sig


@pytest.mark.parametrize("sample_rate", [16000, 44100, 48000])
@pytest.mark.parametrize("channels", [1, 2])
@pytest.mark.parametrize("width", [2, 3, 4])
def test_chunked_pcm_wav_matches_load_mono_full(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sample_rate: int,
    channels: int,
    width: int,
) -> None:
    wav = _write_pcm_wav(
        tmp_path / f"sr{sample_rate}_ch{channels}_w{width}.wav",
        _mixed_signal(sample_rate, channels, duration_sec=1.5),
        sample_rate=sample_rate,
        width=width,
    )
    ref_samples = load_mono_full(wav, sample_rate=sample_rate)
    ref_levels = level_profile.frame_levels_db(ref_samples, sample_rate)
    ref_profile = level_profile.profile_from_levels(ref_levels, whole_track=True)

    # Exercise multiple chunk boundaries on a short fixture.
    monkeypatch.setattr(level_profile, "_PROFILE_CHUNK_SEC", 0.4)
    fast_levels = level_profile._wav_frame_levels_db(wav, sample_rate)
    assert fast_levels is not None
    assert fast_levels.shape == ref_levels.shape
    max_abs_diff = float(np.max(np.abs(fast_levels - ref_levels)))
    if channels == 1:
        assert max_abs_diff == 0.0
    elif width >= 3:
        assert max_abs_diff < 1e-5
    else:
        # ffmpeg's pan filter on 16-bit stereo quantizes the average to s16 before f32 output
        # (~0.5 LSB on -56 dBFS room-tone frames => < 0.02 dB).
        assert max_abs_diff < 0.02

    # Verify file_level_profile uses the fast path without invoking load_mono_full.
    level_profile._FILE_PROFILES.clear()
    for name in ("load_mono_full", "mono_chunks"):
        monkeypatch.setattr(
            level_profile,
            name,
            lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("should not decode")),
        )
    got_profile = level_profile.file_level_profile(wav, sample_rate=sample_rate)
    assert ref_profile is not None
    if channels == 1:
        assert got_profile == ref_profile
    else:
        tol = 1e-5 if width >= 3 else 0.02
        assert got_profile.room_db == pytest.approx(ref_profile.room_db, abs=tol)
        assert got_profile.speech_db == pytest.approx(ref_profile.speech_db, abs=tol)
        assert got_profile.loud_db == pytest.approx(ref_profile.loud_db, abs=tol)


def test_chunked_pcm_wav_handles_all_silence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wav = _write_pcm_wav(
        tmp_path / "silent.wav", np.zeros(16000, dtype=np.float64), sample_rate=16000, width=2
    )
    level_profile._FILE_PROFILES.clear()
    for name in ("load_mono_full", "mono_chunks"):
        monkeypatch.setattr(
            level_profile,
            name,
            lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("should not decode")),
        )
    assert level_profile.file_level_profile(wav, sample_rate=16000) == level_profile.SILENT


@pytest.mark.parametrize("in_rate", [44100, 48000])
@pytest.mark.parametrize("out_rate", [8000, 16000])
def test_chunked_resampled_pcm_wav_matches_load_mono_full_bit_for_bit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, in_rate: int, out_rate: int
) -> None:
    wav = _write_pcm_wav(
        tmp_path / f"resamp_{in_rate}_{out_rate}.wav",
        _mixed_signal(in_rate, 1, duration_sec=2.0),
        sample_rate=in_rate,
        width=2,
    )
    ref_levels = level_profile.frame_levels_db(load_mono_full(wav, sample_rate=out_rate), out_rate)
    ref_profile = level_profile.profile_from_levels(ref_levels, whole_track=True)

    monkeypatch.setattr(level_profile, "_PROFILE_CHUNK_SEC", 0.5)
    got_levels = level_profile._wav_frame_levels_db(wav, out_rate)
    assert got_levels is not None
    assert got_levels.shape == ref_levels.shape
    assert float(np.max(np.abs(got_levels - ref_levels))) == 0.0

    level_profile._FILE_PROFILES.clear()
    for name in ("load_mono_full", "mono_chunks"):
        monkeypatch.setattr(
            level_profile,
            name,
            lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("should not decode")),
        )
    assert level_profile.file_level_profile(wav, sample_rate=out_rate) == ref_profile


def test_chunked_pcm_wav_falls_back_for_unsupported_rate_float_truncated_and_non_wav(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A rate not framed in chunks (22050 Hz read at 16 kHz) falls back cleanly to the streamed decode.
    wav_22 = _write_pcm_wav(
        tmp_path / "rate22.wav",
        _mixed_signal(22050, 1, duration_sec=0.5),
        sample_rate=22050,
        width=2,
    )
    assert level_profile._wav_frame_levels_db(wav_22, 16000) is None

    # Rates the resampler calibrates for stay out: chunks mix stereo unlike the whole decode.
    for rate in (22050, 24000, 32000, 88200, 96000):
        stereo = _write_pcm_wav(
            tmp_path / f"stereo{rate}.wav",
            _mixed_signal(rate, 2, duration_sec=0.5),
            sample_rate=rate,
            width=2,
        )
        assert level_profile._wav_frame_levels_db(stereo, 16000) is None

    # IEEE float WAV (format tag 3) is rejected by wave and falls back cleanly.
    float_wav = tmp_path / "float32.wav"
    payload = np.zeros(1600, dtype="<f4").tobytes()
    float_wav.write_bytes(
        struct.pack(
            "<4sI4s4sIHHIIHH4sI",
            b"RIFF",
            36 + len(payload),
            b"WAVE",
            b"fmt ",
            16,
            3,
            1,
            16000,
            64000,
            4,
            32,
            b"data",
            len(payload),
        )
        + payload
    )
    assert level_profile._wav_frame_levels_db(float_wav, 16000) is None

    # Truncated WAV (declared frames > payload) falls back cleanly.
    truncated = tmp_path / "truncated.wav"
    valid = _write_pcm_wav(
        tmp_path / "valid.wav",
        _mixed_signal(16000, 1, duration_sec=0.5),
        sample_rate=16000,
        width=2,
    )
    raw = valid.read_bytes()
    truncated.write_bytes(raw[:-200])
    assert level_profile._wav_frame_levels_db(truncated, 16000) is None

    # Non-WAV extension returns None immediately without opening.
    fake_mp3 = tmp_path / "audio.mp3"
    fake_mp3.write_bytes(raw)
    assert level_profile._wav_frame_levels_db(fake_mp3, 16000) is None

    # Confirm file_level_profile still computes via the streamed fallback for 22050Hz -> 16kHz.
    fallback_calls: list[int] = []
    real_chunks = level_profile.mono_chunks

    def spy(path: Path, *, sample_rate: int = 8000) -> Iterator[np.ndarray]:
        fallback_calls.append(sample_rate)
        return real_chunks(path, sample_rate=sample_rate)

    level_profile._FILE_PROFILES.clear()
    monkeypatch.setattr(level_profile, "mono_chunks", spy)
    profile = level_profile.file_level_profile(wav_22, sample_rate=16000)
    assert profile.live
    assert fallback_calls == [16000]
