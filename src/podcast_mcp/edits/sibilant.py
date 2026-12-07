"""Track-calibrated sibilant vs breath classification.

Replaces the fixed 4 kHz energy-split heuristic with a track-adaptive estimator that
measures ``[2.5-8 kHz] / [0.1-2.5 kHz]`` energy ratio, spectral centroid, and full-band
spectral flatness. When aligned transcript words are available, thresholds calibrate to
the track's own sibilant frames (``/s, ʃ, z, tʃ/``) so both narrowband 7 kHz-lowpass
Zoom mics and bright condensers preserve ``/ʃ/`` (3 kHz) and ``/s/`` (5.5 kHz) while
still classifying broadband inhales (0.5-6 kHz) as breaths.
"""

from __future__ import annotations

import contextlib
import math
import re
from collections.abc import Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

import numpy as np

from podcast_mcp.util.dsp import DIGITAL_SILENCE_RMS, clamp, linear_rms
from podcast_mcp.util.voicing import yin_frame

SIBILANT_LOW_BAND_HZ: tuple[float, float] = (100.0, 2500.0)
SIBILANT_HIGH_BAND_HZ: tuple[float, float] = (2500.0, 8000.0)

_FALLBACK_CENTROID_HZ = 4000.0
_FALLBACK_BAND_RATIO_MIN = 3.0
_FALLBACK_CENTROID_MIN_HZ = 2800.0

_CALIBRATE_FRAME_SEC = 0.030
_CALIBRATE_HOP_SEC = 0.020
_CALIBRATE_MIN_FRAME_SEC = 0.010
_CALIBRATE_MIN_SAMPLES = 3
_CALIBRATE_CANDIDATE_RATIO_MIN = 2.0
_CALIBRATE_CANDIDATE_CENTROID_MIN_HZ = 2500.0
_CALIBRATED_CENTROID_BOUNDS_HZ = (2400.0, 2850.0)
_CALIBRATED_RATIO_BOUNDS = (2.5, 4.5)
_BORDERLINE_FLATNESS_MAX = 0.30
_STRONG_RATIO_MULTIPLIER = 1.5

_SIBILANT_WORD_RE = re.compile(r"(?:sh|ch|tion|sion|ce|ci|[szx])", re.IGNORECASE)

_ACTIVE_PROFILE: ContextVar[SibilantProfile | None] = ContextVar(
    "active_sibilant_profile", default=None
)


@dataclass(frozen=True)
class SibilantProfile:
    """Track-calibrated spectral thresholds separating sibilants from inhales."""

    centroid_hz: float = _FALLBACK_CENTROID_HZ
    band_ratio_min: float = _FALLBACK_BAND_RATIO_MIN
    centroid_min_hz: float = _FALLBACK_CENTROID_MIN_HZ
    high_band_hz: tuple[float, float] = SIBILANT_HIGH_BAND_HZ
    low_band_hz: tuple[float, float] = SIBILANT_LOW_BAND_HZ
    sample_count: int = 0
    calibrated: bool = False


DEFAULT_SIBILANT_PROFILE = SibilantProfile()


def current_sibilant_profile() -> SibilantProfile | None:
    """Return the scoped track :class:`SibilantProfile`, if any."""
    return _ACTIVE_PROFILE.get()


@contextlib.contextmanager
def use_sibilant_profile(profile: SibilantProfile | None) -> Iterator[None]:
    """Scope ``profile`` for nested breath-detection calls without threading extra params."""
    token = _ACTIVE_PROFILE.set(profile)
    try:
        yield
    finally:
        _ACTIVE_PROFILE.reset(token)


def sibilant_features(
    samples: np.ndarray,
    sr: int,
    *,
    low_band_hz: tuple[float, float] = SIBILANT_LOW_BAND_HZ,
    high_band_hz: tuple[float, float] = SIBILANT_HIGH_BAND_HZ,
) -> tuple[float, float, float]:
    """Compute ``(band_ratio, centroid_hz, spectral_flatness)`` on ``100-8000 Hz``.

    ``band_ratio`` is ``E(high_band) / max(E(low_band), eps)``; ``centroid_hz`` is the
    power-weighted spectral centroid across the combined band; ``spectral_flatness`` is
    the normalized spectral perplexity ``exp(-sum(p log p)) / N`` in ``[0, 1]`` (zero-bin
    safe across narrowband mics), which is much higher for broadband inhales than for
    concentrated ``/ʃ/`` or ``/s/`` peaks.
    """
    if samples.size < 16 or sr <= 0:
        return 0.0, 0.0, 1.0
    nyquist = sr / 2.0
    lo_min = low_band_hz[0]
    split_hz = high_band_hz[0]
    hi_max = min(high_band_hz[1], nyquist)
    if hi_max <= split_hz or split_hz <= lo_min:
        return 0.0, 0.0, 1.0

    centered = samples.astype(np.float64, copy=True)
    centered -= float(np.mean(centered))
    power = np.abs(np.fft.rfft(centered * np.hanning(centered.size))) ** 2
    freqs = np.fft.rfftfreq(centered.size, d=1.0 / sr)

    band_all = (freqs >= lo_min) & (freqs <= hi_max)
    total_power = float(np.sum(power[band_all]))
    if not math.isfinite(total_power) or total_power <= 1e-20:
        return 0.0, 0.0, 1.0

    low_power = float(np.sum(power[(freqs >= lo_min) & (freqs < split_hz)]))
    high_power = float(np.sum(power[(freqs >= split_hz) & (freqs <= hi_max)]))
    band_ratio = high_power / max(low_power, total_power * 1e-6)
    centroid_hz = float(np.sum(freqs[band_all] * power[band_all]) / total_power)

    psd = power[band_all]
    if psd.size < 2:
        flatness = 1.0
    else:
        prob = psd / total_power
        nz = prob[prob > 0.0]
        entropy = float(-np.sum(nz * np.log(nz)))
        flatness = float(clamp(np.exp(entropy) / float(psd.size), 0.0, 1.0))
    return float(band_ratio), centroid_hz, flatness


def _word_tuple(word: Any) -> tuple[str, float, float] | None:
    """Extract ``(text, start, end)`` from a ``TranscriptWord``, tuple, or mapping."""
    if isinstance(word, tuple) and len(word) >= 3:
        text, start, end = word[0], word[1], word[2]
        return str(text), float(start), float(end)
    if isinstance(word, Mapping):
        if word.get("suppressed") or word.get("suspect_hallucination"):
            return None
        text = word.get("text")
        start = word.get("start")
        end = word.get("end")
        if text is None or start is None or end is None:
            return None
        return str(text), float(start), float(end)
    if getattr(word, "suppressed", False) or getattr(word, "suspect_hallucination", False):
        return None
    text = getattr(word, "text", None)
    start = getattr(word, "start", None)
    end = getattr(word, "end", None)
    if text is None or start is None or end is None:
        return None
    return str(text), float(start), float(end)


def calibrate_sibilant_profile(
    samples: np.ndarray,
    sr: int,
    words: Sequence[Any],
) -> SibilantProfile:
    """Calibrate sibilant thresholds from aligned sibilant words in one track.

    Measures unvoiced high-centroid fricative sub-frames inside words containing
    ``sh, ch, tion, sion, ce, ci, s, z, x``. Returns a fallback uncalibrated profile
    when fewer than 3 sibilant sub-frames are found or the sample rate cannot cover
    the ``2.5-8 kHz`` band.
    """
    if samples.size < 16 or sr <= 0 or sr / 2.0 <= SIBILANT_HIGH_BAND_HZ[0]:
        return DEFAULT_SIBILANT_PROFILE
    hi_band = (SIBILANT_HIGH_BAND_HZ[0], min(SIBILANT_HIGH_BAND_HZ[1], sr / 2.0))
    frame_n = max(16, round(sr * _CALIBRATE_FRAME_SEC))
    hop_n = max(8, round(sr * _CALIBRATE_HOP_SEC))
    min_n = max(16, round(sr * _CALIBRATE_MIN_FRAME_SEC))

    ratios: list[float] = []
    centroids: list[float] = []
    for raw_word in words:
        parsed = _word_tuple(raw_word)
        if parsed is None:
            continue
        text, start_sec, end_sec = parsed
        if end_sec <= start_sec or not _SIBILANT_WORD_RE.search(text):
            continue
        lo = max(0, int(start_sec * sr))
        hi = min(samples.size, int(end_sec * sr))
        seg = samples[lo:hi]
        if seg.size < min_n:
            continue
        subframes: tuple[np.ndarray, ...]
        if seg.size < frame_n:
            subframes = (seg,)
        else:
            subframes = tuple(
                seg[pos : pos + frame_n] for pos in range(0, seg.size - frame_n + 1, hop_n)
            )
        for sub in subframes:
            if linear_rms(sub) < DIGITAL_SILENCE_RMS:
                continue
            ratio, centroid_hz, _flat = sibilant_features(
                sub, sr, low_band_hz=SIBILANT_LOW_BAND_HZ, high_band_hz=hi_band
            )
            if (
                ratio < _CALIBRATE_CANDIDATE_RATIO_MIN
                or centroid_hz < _CALIBRATE_CANDIDATE_CENTROID_MIN_HZ
            ):
                continue
            if yin_frame(sub, sr, reject_hum=False).voiced:
                continue
            ratios.append(ratio)
            centroids.append(centroid_hz)

    if len(ratios) < _CALIBRATE_MIN_SAMPLES:
        return SibilantProfile(
            high_band_hz=hi_band,
            low_band_hz=SIBILANT_LOW_BAND_HZ,
            sample_count=len(ratios),
            calibrated=False,
        )

    med_centroid = float(np.median(centroids))
    p20_centroid = float(np.percentile(centroids, 20))
    p20_ratio = float(np.percentile(ratios, 20))
    centroid_min_hz = clamp(
        0.85 * p20_centroid,
        _CALIBRATED_CENTROID_BOUNDS_HZ[0],
        _CALIBRATED_CENTROID_BOUNDS_HZ[1],
    )
    band_ratio_min = clamp(
        0.55 * p20_ratio,
        _CALIBRATED_RATIO_BOUNDS[0],
        _CALIBRATED_RATIO_BOUNDS[1],
    )
    return SibilantProfile(
        centroid_hz=med_centroid,
        band_ratio_min=float(band_ratio_min),
        centroid_min_hz=float(centroid_min_hz),
        high_band_hz=hi_band,
        low_band_hz=SIBILANT_LOW_BAND_HZ,
        sample_count=len(ratios),
        calibrated=True,
    )


def is_sibilant_audio(
    samples: np.ndarray,
    sr: int,
    profile: SibilantProfile | None = None,
) -> bool:
    """Return True when ``samples`` carry sibilant fricative spectrum rather than breath."""
    if samples.size < 16 or sr <= 0:
        return False
    active = profile if profile is not None else (_ACTIVE_PROFILE.get() or DEFAULT_SIBILANT_PROFILE)
    ratio, centroid_hz, flatness = sibilant_features(
        samples, sr, low_band_hz=active.low_band_hz, high_band_hz=active.high_band_hz
    )
    if ratio < active.band_ratio_min or centroid_hz < active.centroid_min_hz:
        return False
    if ratio >= active.band_ratio_min * _STRONG_RATIO_MULTIPLIER:
        return True
    return flatness <= _BORDERLINE_FLATNESS_MAX
