"""Acoustic acceptance tests for the quiet-frame Welch PSD mains-hum detector (#5585)."""

from __future__ import annotations

import math
import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.engines.audio_audit import detect_mains_hum
from podcast_mcp.engines.health_diagnostics import mains_hum_samples

_SR = 8000
_TRUE_HUM_DB = 10.0 * math.log10(10.0**-4.5 + 10.0**-5.0 + 10.0**-5.5)


def _write_wav(path: Path, samples: np.ndarray, sample_rate: int = _SR) -> Path:
    pcm = np.clip(np.round(samples * 32767.0), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm.tobytes())
    return path


def _pink_noise(n: int, target_db: float, *, seed: int = 42, sample_rate: int = _SR) -> np.ndarray:
    rng = np.random.default_rng(seed)
    white = rng.standard_normal(n)
    spec = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(n, d=1.0 / sample_rate)
    scale = np.zeros_like(freqs)
    scale[1:] = 1.0 / np.sqrt(np.maximum(freqs[1:], 20.0))
    pink = np.fft.irfft(spec * scale, n=n)
    rms = math.sqrt(float(np.mean(pink**2)))
    return pink * (10.0 ** (target_db / 20.0) / rms)


def _dialogue_bursts(
    dur_s: float,
    *,
    f0: float,
    speech_db: float = -20.0,
    spans: list[tuple[float, float]] | None = None,
    sample_rate: int = _SR,
) -> np.ndarray:
    n = round(dur_s * sample_rate)
    t = np.arange(n) / sample_rate
    carrier = (
        1.0 * np.sin(2.0 * np.pi * f0 * t)
        + 0.7 * np.sin(2.0 * np.pi * 2.0 * f0 * t + 0.4)
        + 0.45 * np.sin(2.0 * np.pi * 3.0 * f0 * t + 1.1)
        + 0.25 * np.sin(2.0 * np.pi * 4.0 * f0 * t + 2.0)
    )
    carrier *= 0.65 + 0.35 * np.sin(2.0 * np.pi * 3.5 * t)
    env = np.zeros(n, dtype=np.float64)
    active_spans = (
        spans
        if spans is not None
        else [(0.5, 4.0), (5.5, 9.5), (12.0, 16.2), (17.2, 21.5), (23.8, 28.0)]
    )
    for start_s, end_s in active_spans:
        env[round(start_s * sample_rate) : round(end_s * sample_rate)] = 1.0
    sig = carrier * env
    active = sig[env > 0.0]
    rms = math.sqrt(float(np.mean(active**2)))
    return sig * (10.0 ** (speech_db / 20.0) / rms)


def _mains_hum(
    n: int, base_hz: float, harmonic_dbs: tuple[float, ...], *, sample_rate: int = _SR
) -> np.ndarray:
    t = np.arange(n) / sample_rate
    out = np.zeros(n, dtype=np.float64)
    for k, db in enumerate(harmonic_dbs, start=1):
        amp = math.sqrt(2.0) * (10.0 ** (db / 20.0))
        out += amp * np.sin(2.0 * np.pi * (base_hz * k) * t + 0.3 * k)
    return out


@pytest.mark.parametrize(
    ("base_hz", "expected_key", "pink_db"),
    [
        (60.0, "60hz_ratio", None),
        (60.0, "60hz_ratio", -45.0),
        (50.0, "50hz_ratio", None),
        (50.0, "50hz_ratio", -45.0),
    ],
)
def test_detect_mains_hum_audible_in_dialogue_pauses(
    tmp_path: Path, base_hz: float, expected_key: str, pink_db: float | None
) -> None:
    dur_s = 30.0
    n = int(dur_s * _SR)
    signal = _dialogue_bursts(dur_s, f0=150.0, speech_db=-20.0) + _mains_hum(
        n, base_hz, (-45.0, -50.0, -55.0)
    )
    if pink_db is not None:
        signal = signal + _pink_noise(n, pink_db, seed=int(base_hz))
    wav_path = _write_wav(tmp_path / f"hum_{int(base_hz)}_{pink_db}.wav", signal)

    result = detect_mains_hum(wav_path)
    assert result["hum_detected"] is True
    assert result["dominant_frequency"] == expected_key
    assert result["harmonics_detected"] >= 3
    assert result["prominence_db"] >= 12.0
    assert result["hum_db"] is not None
    assert abs(result["hum_db"] - _TRUE_HUM_DB) <= 3.0
    assert result["recommendation"] is not None


def test_detect_mains_hum_gain_invariance() -> None:
    dur_s = 30.0
    n = int(dur_s * _SR)
    signal = (
        _dialogue_bursts(dur_s, f0=150.0, speech_db=-20.0)
        + _mains_hum(n, 60.0, (-45.0, -50.0, -55.0))
        + _pink_noise(n, -50.0, seed=7)
    )
    base_res = mains_hum_samples(signal, sample_rate=_SR)
    attenuated = mains_hum_samples(signal * (10.0 ** (-18.0 / 20.0)), sample_rate=_SR)

    assert base_res["hum_detected"] is True
    assert attenuated["hum_detected"] is True
    assert attenuated["dominant_frequency"] == "60hz_ratio"
    assert base_res["hum_db"] is not None and attenuated["hum_db"] is not None
    assert attenuated["hum_db"] == pytest.approx(base_res["hum_db"] - 18.0, abs=0.3)


def test_detect_mains_hum_short_pauses_zero_padded_welch() -> None:
    # Four 0.7 s pauses (2.8 s total >= 1.5 s), each shorter than nfft (2.048 s at 8 kHz).
    spans = [(0.0, 2.0), (2.7, 5.0), (5.7, 8.0), (8.7, 11.0), (11.7, 14.0)]
    dur_s = 14.0
    n = int(dur_s * _SR)
    signal = _dialogue_bursts(dur_s, f0=155.0, speech_db=-20.0, spans=spans) + _mains_hum(
        n, 60.0, (-45.0, -50.0, -55.0)
    )
    result = mains_hum_samples(signal, sample_rate=_SR)
    assert result["hum_detected"] is True
    assert result["dominant_frequency"] == "60hz_ratio"
    assert result["hum_db"] is not None
    assert abs(result["hum_db"] - _TRUE_HUM_DB) <= 3.0


@pytest.mark.parametrize(
    ("f0", "spans"),
    [
        (120.0, None),
        (120.0, [(0.0, 30.0)]),
        (100.0, [(0.0, 30.0)]),
    ],
)
def test_baritone_speech_and_pink_noise_zero_false_positives(
    tmp_path: Path, f0: float, spans: list[tuple[float, float]] | None
) -> None:
    dur_s = 30.0
    n = int(dur_s * _SR)
    signal = _dialogue_bursts(dur_s, f0=f0, speech_db=-20.0, spans=spans) + _pink_noise(
        n, -45.0, seed=int(f0)
    )
    wav_path = _write_wav(tmp_path / f"baritone_{int(f0)}_{spans is None}.wav", signal)

    result = detect_mains_hum(wav_path)
    assert result["hum_detected"] is False
    assert result["hum_db"] is None
    assert result["recommendation"] is None


def test_imperceptible_hum_under_speech_not_flagged(tmp_path: Path) -> None:
    dur_s = 30.0
    n = int(dur_s * _SR)
    signal = _dialogue_bursts(dur_s, f0=150.0, speech_db=-20.0) + _mains_hum(
        n, 60.0, (-80.0, -85.0, -90.0)
    )
    wav_path = _write_wav(tmp_path / "imperceptible_hum.wav", signal)
    result = detect_mains_hum(wav_path)
    assert result["hum_detected"] is False
    assert result["hum_db"] is None
    assert result["recommendation"] is None


def test_graceful_fallbacks_short_silence_dc_and_brief_pauses() -> None:
    short = mains_hum_samples(np.zeros(_SR, dtype=np.float64), sample_rate=_SR)
    assert short == {"hum_detected": False, "reason": "clip too short to analyze"}

    silence = mains_hum_samples(np.zeros(3 * _SR, dtype=np.float64), sample_rate=_SR)
    assert silence["hum_detected"] is False
    assert silence["hum_db"] is None
    assert silence["prominence_db"] == 0.0

    dc = mains_hum_samples(np.full(3 * _SR, 0.1, dtype=np.float64), sample_rate=_SR)
    assert dc["hum_detected"] is False
    assert dc["hum_db"] is None

    # All-speech with tiny 0.15 s gaps (< 0.5 s min quiet run) falls back cleanly.
    brief_spans = [(0.0, 1.0), (1.15, 2.2), (2.35, 3.5), (3.65, 5.0)]
    brief = _dialogue_bursts(5.0, f0=135.0, speech_db=-20.0, spans=brief_spans) + _pink_noise(
        5 * _SR, -48.0, seed=9
    )
    brief_res = mains_hum_samples(brief, sample_rate=_SR)
    assert brief_res["hum_detected"] is False
    assert brief_res["hum_db"] is None

    # Heavily gated audio with only 0.1 s live burst in 2.5 s of digital silence.
    gated = np.zeros(int(2.5 * _SR), dtype=np.float64)
    t = np.arange(int(0.1 * _SR)) / _SR
    gated[: t.size] = 0.2 * np.sin(2.0 * np.pi * 220.0 * t)
    gated_res = mains_hum_samples(gated, sample_rate=_SR)
    assert gated_res["hum_detected"] is False
    assert gated_res["hum_db"] is None
