"""Shared, relative source-health diagnostic thresholds."""

from __future__ import annotations

from typing import Any

import numpy as np

# Analyze's noise floor at -50 dBFS against the lab tape's -15.3 dBFS voice.
NOISE_FLOOR_UNDER_VOICE_DB = 35.0
# A majority of digital-silence frames suggests a source gate.
DIGITAL_SILENCE_VAD_RATIO = 0.5
HUM_MIN_SEC = 2


def mains_hum_samples(
    samples: np.ndarray,
    *,
    sample_rate: int,
    hum_freqs: tuple[float, ...] = (50.0, 60.0),
    harmonics: int = 3,
    bandwidth_hz: float = 2.0,
    threshold_ratio: float = 0.05,
) -> dict[str, Any]:
    """Flag mains hum using narrowband FFT energy ratios."""
    if samples.size < sample_rate * HUM_MIN_SEC:
        return {"hum_detected": False, "reason": "clip too short to analyze"}

    n = samples.size
    windowed = samples * np.hanning(n)
    spectrum = np.abs(np.fft.rfft(windowed))
    freqs = np.fft.rfftfreq(n, d=1.0 / sample_rate)
    total_energy = float(np.sum(spectrum**2)) or 1e-12

    ratios: dict[str, float] = {}
    for base in hum_freqs:
        band_energy = 0.0
        for h in range(1, harmonics + 1):
            f = base * h
            if f >= freqs[-1]:
                continue
            mask = np.abs(freqs - f) <= bandwidth_hz
            band_energy += float(np.sum(spectrum[mask] ** 2))
        ratios[f"{int(base)}hz_ratio"] = round(band_energy / total_energy, 5)

    dominant = max(ratios, key=lambda k: ratios[k])
    dominant_ratio = ratios[dominant]
    hum_detected = dominant_ratio >= threshold_ratio
    return {
        "hum_detected": hum_detected,
        "dominant_frequency": dominant,
        "energy_ratios": ratios,
        "threshold_ratio": threshold_ratio,
        "recommendation": (
            f"Mains hum detected around {dominant}; add a notch filter or raise the "
            "highpass cutoff."
            if hum_detected
            else None
        ),
    }
