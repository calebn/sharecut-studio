"""Pure-DSP calibration of cleanup and dynamics filters to LevelProfile and speaker F0.

Every threshold is derived as a positive offset or ratio from a track's measured
:class:`~podcast_mcp.engines.level_profile.LevelProfile` and clamped to the FFmpeg filter
parameter bounds declared in :mod:`podcast_mcp.engines.effect_filters`. No fixed dBFS
levels live here, so identical recordings at any input gain receive identical relative
processing.
"""

from __future__ import annotations

import contextlib
import logging
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from podcast_mcp.engines.effect_filters import effect_param_bounds
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.health_diagnostics import NOISE_FLOOR_UNDER_VOICE_DB
from podcast_mcp.engines.level_profile import LevelProfile, file_level_profile, track_profile
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, frame_rms_db
from podcast_mcp.util.process import SubprocessError
from podcast_mcp.util.project_state import FileRevision, file_revision

log = logging.getLogger(__name__)

# F0-adaptive highpass: 0.78 * f0_p10 keeps a 75 Hz baritone fundamental under 1.5 dB
# attenuation through FFmpeg's 2nd-order Butterworth highpass (~1.33 dB at 58 Hz) while
# raising cutoff up to 110 Hz for higher voices (~10.9 dB attenuation at 60 Hz rumble).
DEFAULT_HIGHPASS_HZ = 80
HIGHPASS_F0_SCALE = 0.78
HIGHPASS_MIN_HZ = 58.0
HIGHPASS_MAX_HZ = 110.0

# Hard-knee nominal GR target; FFmpeg's default 9 dB soft knee and RMS detector turn
# 3.0 dB nominal headroom into ~4.5-5.0 dB measured peak gain reduction (dead center of 3-6 dB).
COMPRESSOR_TARGET_GR_DB = 3.0
COMPRESSOR_MAX_UNDER_LOUD_DB = 12.0

# Noise gate sits 6 dB above room tone (matching VOICE_FLOOR_OVER_ROOM_DB) and stays at
# least 12 dB under the speaker's voice level so quiet words are never chopped.
GATE_OVER_ROOM_DB = 6.0
GATE_UNDER_SPEECH_DB = 12.0

# High-SNR clean rooms skip afftdn to avoid spectral/metallic artifacts.
CLEAN_ROOM_SNR_DB = NOISE_FLOOR_UNDER_VOICE_DB

# Fast pure-numpy YIN pitch estimator parameters (fallback when no cached ProsodyProfile).
_F0_SAMPLE_RATE = 16_000
_F0_MIN_HZ = 60.0
_F0_MAX_HZ = 400.0
_F0_WINDOW_SEC = 0.04
_F0_HOP_SEC = 0.02
_F0_MAX_FRAMES = 400
_F0_YIN_DIP_RATIO = 0.25

_FILE_F0_CACHE: BoundedCache[tuple[str, FileRevision], tuple[float | None]] = BoundedCache(256)


def _clamp(value: float, low: float, high: float) -> float:
    return min(high, max(low, value))


def calibrated_highpass_hz(
    f0_p10_hz: float | None, *, default_hz: int = DEFAULT_HIGHPASS_HZ
) -> int:
    """Return an F0-adaptive highpass cutoff in Hz, clamped to ``[58, 110]`` Hz."""
    if f0_p10_hz is None or not math.isfinite(f0_p10_hz) or f0_p10_hz <= 0.0:
        return int(default_hz)
    cutoff = _clamp(HIGHPASS_F0_SCALE * f0_p10_hz, HIGHPASS_MIN_HZ, HIGHPASS_MAX_HZ)
    return round(cutoff)


def calibrated_compressor_params(
    profile: LevelProfile, defaults: Mapping[str, Any]
) -> dict[str, Any]:
    """Calibrate ``acompressor`` ``threshold_db`` to ``profile.loud_db`` for level-invariant GR."""
    params = dict(defaults)
    if not profile.live or not math.isfinite(profile.loud_db):
        return params
    ratio = float(params.get("ratio", 3.0))
    low, high = effect_param_bounds("acompressor", "threshold_db")
    if ratio <= 1.0:
        params["threshold_db"] = round(_clamp(profile.loud_db, low, high), 1)
        return params
    headroom_under_loud_db = min(
        COMPRESSOR_MAX_UNDER_LOUD_DB,
        COMPRESSOR_TARGET_GR_DB / (1.0 - 1.0 / ratio),
    )
    threshold_db = _clamp(profile.loud_db - headroom_under_loud_db, low, high)
    params["threshold_db"] = round(threshold_db, 1)
    return params


def calibrated_gate_params(
    profile: LevelProfile, defaults: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    """Calibrate ``agate`` ``threshold_db`` above room tone, or return ``None`` if unsafe.

    Returns ``None`` when the track lacks speech-to-room contrast or when placing a gate
    above the room floor would encroach within :data:`GATE_UNDER_SPEECH_DB` of voice level.
    """
    if not profile.live or not profile.has_contrast:
        return None
    if not math.isfinite(profile.voice_db):
        return None
    max_under_speech_db = profile.voice_db - GATE_UNDER_SPEECH_DB
    low, high = effect_param_bounds("agate", "threshold_db")
    target_db = profile.room_db + GATE_OVER_ROOM_DB if math.isfinite(profile.room_db) else low
    if target_db > max_under_speech_db:
        return None
    clamped = _clamp(target_db, low, high)
    if clamped > max_under_speech_db:
        return None
    params = dict(defaults or {})
    params["threshold_db"] = round(clamped, 1)
    return params


def calibrated_denoise_params(
    profile: LevelProfile, defaults: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    """Calibrate ``afftdn`` ``nf`` to ``profile.room_db``, skipping clean rooms (SNR > 35 dB)."""
    if not profile.live or not profile.has_contrast:
        return None
    if not math.isfinite(profile.room_db) or not math.isfinite(profile.voice_db):
        return None
    snr_db = profile.voice_db - profile.room_db
    if snr_db > CLEAN_ROOM_SNR_DB:
        return None
    low, high = effect_param_bounds("afftdn", "nf")
    params = dict(defaults or {})
    params.setdefault("nr", 12)
    params["nf"] = round(_clamp(profile.room_db, low, high), 1)
    return params


def f0_p10_from_prosody_segments(segments: Sequence[Mapping[str, Any]]) -> float | None:
    """Extract track-level speaker F0 10th percentile from cached prosody segments.

    Uses segment ``f0.p10_hz`` when present, falling back to the 10th percentile across
    segment ``f0.median_hz`` for profiles written before ``p10_hz`` was added.
    """
    p10_values: list[float] = []
    median_values: list[float] = []
    for seg in segments:
        f0 = seg.get("f0")
        if not isinstance(f0, Mapping):
            continue
        p10 = f0.get("p10_hz")
        if isinstance(p10, (int, float)) and math.isfinite(p10) and p10 > 0.0:
            p10_values.append(float(p10))
        med = f0.get("median_hz")
        if isinstance(med, (int, float)) and math.isfinite(med) and med > 0.0:
            median_values.append(float(med))
    if p10_values:
        return float(np.median(p10_values))
    if median_values:
        return float(np.percentile(median_values, 10))
    return None


def _yin_frame_f0(
    frame: np.ndarray,
    sample_rate: int,
    window: int,
    tau_min: int,
    tau_max: int,
    nfft: int,
) -> float | None:
    x = frame.astype(np.float64, copy=False) - float(np.mean(frame))
    x0 = x[:window]
    power_x0 = float(np.dot(x0, x0))
    if power_x0 <= 1e-18:
        return None
    cs = np.empty(x.size + 1, dtype=np.float64)
    cs[0] = 0.0
    np.cumsum(x * x, out=cs[1:])
    power_shifted = cs[window : window + tau_max + 1] - cs[: tau_max + 1]
    corr = np.fft.irfft(
        np.fft.rfft(x, n=nfft) * np.conj(np.fft.rfft(x0, n=nfft)),
        n=nfft,
    )[: tau_max + 1]
    diff = np.maximum(0.0, power_x0 + power_shifted - 2.0 * corr)
    running = np.cumsum(diff[1:])
    lags = np.arange(1, tau_max + 1, dtype=np.float64)
    cmndf = np.ones(tau_max + 1, dtype=np.float64)
    valid = running > 1e-18
    cmndf[1:] = np.where(valid, diff[1:] * lags / np.where(valid, running, 1.0), 1.0)
    tau = tau_min
    found: int | None = None
    while tau <= tau_max:
        if cmndf[tau] < _F0_YIN_DIP_RATIO:
            while tau + 1 <= tau_max and cmndf[tau + 1] < cmndf[tau]:
                tau += 1
            found = tau
            break
        tau += 1
    if found is None:
        return None
    refined = float(found)
    if tau_min < found < tau_max:
        denom = cmndf[found - 1] - 2.0 * cmndf[found] + cmndf[found + 1]
        if abs(denom) > 1e-12:
            delta = 0.5 * (cmndf[found - 1] - cmndf[found + 1]) / denom
            refined = found + _clamp(float(delta), -0.5, 0.5)
    f0 = float(sample_rate) / refined
    return f0 if _F0_MIN_HZ <= f0 <= _F0_MAX_HZ else None


def _collect_voiced_f0_frames(
    samples: np.ndarray,
    sample_rate: int,
    floor_db: float,
    *,
    max_frames: int,
) -> list[float]:
    tau_min = max(2, int(sample_rate / _F0_MAX_HZ))
    tau_max = int(sample_rate / _F0_MIN_HZ)
    window = max(tau_max, round(sample_rate * _F0_WINDOW_SEC))
    frame_len = window + tau_max
    hop = max(1, round(sample_rate * _F0_HOP_SEC))
    if samples.size < frame_len or tau_max <= tau_min or max_frames <= 0:
        return []
    nfft = 1 << (frame_len + window - 1).bit_length()
    levels = frame_rms_db(samples, frame_len, hop, floor_db=DIGITAL_SILENCE_DB)
    active = np.flatnonzero((levels > DIGITAL_SILENCE_DB) & (levels >= floor_db))
    if active.size == 0:
        return []
    if active.size > max_frames:
        idx = np.linspace(0, active.size - 1, max_frames, dtype=np.int64)
        active = active[idx]
    voiced: list[float] = []
    for frame_idx in active:
        start = int(frame_idx) * hop
        f0 = _yin_frame_f0(
            samples[start : start + frame_len],
            sample_rate,
            window,
            tau_min,
            tau_max,
            nfft,
        )
        if f0 is not None:
            voiced.append(f0)
    return voiced


def estimate_f0_p10_hz(
    samples: np.ndarray,
    sample_rate: int,
    *,
    profile: LevelProfile | None = None,
) -> float | None:
    """Fast pure-numpy YIN estimate of voiced F0 10th percentile (Hz), or ``None``."""
    if sample_rate <= 0 or samples.size == 0:
        return None
    mono = np.asarray(samples, dtype=np.float32)
    if mono.ndim > 1:
        mono = mono.mean(axis=1)
    prof = profile if profile is not None else track_profile(mono, sample_rate)
    if not prof.live:
        return None
    voiced = _collect_voiced_f0_frames(
        mono, sample_rate, prof.audibility_floor_db, max_frames=_F0_MAX_FRAMES
    )
    if not voiced:
        return None
    return float(np.percentile(voiced, 10))


def file_f0_p10_hz(
    path: Path,
    *,
    profile: LevelProfile | None = None,
) -> float | None:
    """Streamed, file-revision-cached speaker F0 10th percentile (Hz), or ``None``."""
    try:
        resolved = path.resolve()
        key = (str(resolved), file_revision(resolved))
    except OSError:
        return None
    cached = _FILE_F0_CACHE.get(key)
    if cached is not None:
        return cached[0]
    try:
        prof = profile if profile is not None else file_level_profile(resolved)
    except (OSError, ValueError, RuntimeError, SubprocessError):
        return None
    if not prof.live:
        _FILE_F0_CACHE.put(key, (None,))
        return None
    voiced: list[float] = []
    tau_max = int(_F0_SAMPLE_RATE / _F0_MIN_HZ)
    window = max(tau_max, round(_F0_SAMPLE_RATE * _F0_WINDOW_SEC))
    frame_len = window + tau_max
    carry = np.empty(0, dtype=np.float32)
    try:
        with contextlib.closing(
            FFmpegEngine().stream_mono_f32(resolved, sample_rate=_F0_SAMPLE_RATE)
        ) as chunks:
            for chunk in chunks:
                if chunk.size == 0:
                    continue
                buf = np.concatenate((carry, chunk)) if carry.size else chunk
                remaining = _F0_MAX_FRAMES - len(voiced)
                if remaining <= 0:
                    break
                voiced.extend(
                    _collect_voiced_f0_frames(
                        buf,
                        _F0_SAMPLE_RATE,
                        prof.audibility_floor_db,
                        max_frames=remaining,
                    )
                )
                if len(voiced) >= _F0_MAX_FRAMES:
                    break
                carry = buf[-(frame_len - 1) :] if buf.size >= frame_len else buf
    except (OSError, ValueError, RuntimeError, SubprocessError):
        log.debug("F0 estimation failed for %s", path, exc_info=True)
        return None
    result = float(np.percentile(voiced, 10)) if voiced else None
    _FILE_F0_CACHE.put(key, (result,))
    return result
