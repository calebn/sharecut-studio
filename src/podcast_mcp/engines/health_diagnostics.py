"""Shared, relative source-health diagnostic thresholds and mains-hum detection."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from podcast_mcp.engines.level_profile import (
    LEVEL_FRAME_SEC,
    LevelProfile,
    frame_levels_db,
    profile_from_levels,
)
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB

# Analyze's noise floor at -50 dBFS against the lab tape's -15.3 dBFS voice.
NOISE_FLOOR_UNDER_VOICE_DB = 35.0
# A majority of digital-silence frames suggests a source gate.
DIGITAL_SILENCE_VAD_RATIO = 0.5
HUM_MIN_SEC = 2

HUM_MIN_QUIET_RUN_SEC = 0.5
HUM_MIN_QUIET_TOTAL_SEC = 1.5
HUM_QUIET_EDGE_TRIM_SEC = 0.03
HUM_MIN_NFFT = 16384
HUM_PEAK_HALF_BW_HZ = 0.35
HUM_SIDEBAND_SPAN_HZ = 3.0
HUM_PROMINENCE_DB = 12.0
HUM_PURE_TONE_PROMINENCE_DB = 20.0
HUM_MIN_HARMONICS = 2
HUM_UNDER_SPEECH_DB = 45.0
HUM_SIDEBAND_FLOOR_MARGIN_DB = 20.0
_PSD_FLOOR = 1e-30


@dataclass(frozen=True)
class _WelchSpectrum:
    freqs: np.ndarray
    psd: np.ndarray
    df: float
    eff_dur_s: float
    total_power: float


@dataclass(frozen=True)
class _HumCandidate:
    key: str
    base_hz: float
    fundamental_prominence_db: float
    max_prominence_db: float
    harmonics_detected: int
    hum_power: float
    energy_ratio: float
    detected: bool


def _contiguous_runs(
    mask: np.ndarray, total_samples: int, frame_samples: int, min_samples: int
) -> list[tuple[int, int]]:
    if not mask.size or not bool(mask.any()):
        return []
    padded = np.empty(mask.size + 2, dtype=np.bool_)
    padded[0] = False
    padded[-1] = False
    padded[1:-1] = mask
    starts = np.flatnonzero(padded[1:] & ~padded[:-1])
    ends = np.flatnonzero(~padded[1:] & padded[:-1])
    runs: list[tuple[int, int]] = []
    for s_frame, e_frame in zip(starts, ends, strict=True):
        s_idx = int(s_frame) * frame_samples
        e_idx = min(int(e_frame) * frame_samples, total_samples)
        if e_idx - s_idx >= min_samples:
            runs.append((s_idx, e_idx))
    return runs


def _select_analysis_segments(
    pcm: np.ndarray, levels: np.ndarray, prof: LevelProfile, sample_rate: int
) -> list[np.ndarray]:
    frame_samples = max(1, round(sample_rate * LEVEL_FRAME_SEC))
    min_run_samples = max(1, round(sample_rate * HUM_MIN_QUIET_RUN_SEC))
    min_quiet_total = round(sample_rate * HUM_MIN_QUIET_TOTAL_SEC)
    live_mask = levels > DIGITAL_SILENCE_DB

    if prof.has_contrast:
        speech_mask = levels > prof.voice_floor_db
        quiet_mask = live_mask & ~speech_mask
        edge_frames = max(1, round(HUM_QUIET_EDGE_TRIM_SEC / LEVEL_FRAME_SEC))
        if bool(speech_mask.any()):
            kernel = np.ones(2 * edge_frames + 1, dtype=np.int8)
            near_speech = np.convolve(speech_mask.astype(np.int8), kernel, mode="same") > 0
            quiet_mask = quiet_mask & ~near_speech
        quiet_runs = _contiguous_runs(quiet_mask, pcm.size, frame_samples, min_run_samples)
        if sum(e - s for s, e in quiet_runs) >= min_quiet_total:
            return [pcm[s:e] for s, e in quiet_runs]

    live_runs = _contiguous_runs(live_mask, pcm.size, frame_samples, min_run_samples)
    if live_runs:
        return [pcm[s:e] for s, e in live_runs]
    return [pcm]


def _welch_psd(segments: list[np.ndarray], sample_rate: int) -> _WelchSpectrum:
    nfft = max(HUM_MIN_NFFT, 1 << (2 * sample_rate - 1).bit_length())
    freqs = np.fft.rfftfreq(nfft, d=1.0 / sample_rate)
    df = sample_rate / nfft
    psd_acc = np.zeros(freqs.size, dtype=np.float64)
    weight_acc = 0.0
    dur_acc = 0.0
    full_window: np.ndarray | None = None
    full_norm = 0.0

    for seg in segments:
        length = seg.size
        if length < 2:
            continue
        if length >= nfft:
            if full_window is None:
                full_window = np.hanning(nfft)
                full_norm = sample_rate * float(np.sum(full_window**2))
            step = nfft // 2
            starts = list(range(0, length - nfft + 1, step))
            if starts[-1] + nfft < length and (length - (starts[-1] + nfft)) >= step // 2:
                starts.append(length - nfft)
            frame_dur = nfft / sample_rate
            for start in starts:
                frame = seg[start : start + nfft]
                centered = frame - float(np.mean(frame))
                spec = np.fft.rfft(centered * full_window, n=nfft)
                psd = (spec.real**2 + spec.imag**2) / full_norm
                psd[1:-1] *= 2.0
                psd_acc += psd * nfft
                weight_acc += nfft
                dur_acc += frame_dur * nfft
        else:
            window = np.hanning(length)
            norm = sample_rate * float(np.sum(window**2))
            if norm <= 0.0:
                continue
            centered = seg - float(np.mean(seg))
            spec = np.fft.rfft(centered * window, n=nfft)
            psd = (spec.real**2 + spec.imag**2) / norm
            psd[1:-1] *= 2.0
            frame_dur = length / sample_rate
            psd_acc += psd * length
            weight_acc += length
            dur_acc += frame_dur * length

    if weight_acc <= 0.0:
        return _WelchSpectrum(freqs=freqs, psd=psd_acc, df=df, eff_dur_s=1.0, total_power=0.0)
    psd_mean = psd_acc / weight_acc
    total_power = float(np.sum(psd_mean)) * df
    return _WelchSpectrum(
        freqs=freqs,
        psd=psd_mean,
        df=df,
        eff_dur_s=dur_acc / weight_acc,
        total_power=total_power,
    )


def _evaluate_hum_candidate(
    spectrum: _WelchSpectrum,
    base_hz: float,
    harmonics: int,
    bandwidth_hz: float,
    min_audible_db: float,
) -> _HumCandidate:
    freqs = spectrum.freqs
    psd = spectrum.psd
    df = spectrum.df
    eff_dur_s = max(spectrum.eff_dur_s, 0.25)
    peak_half_bw = max(HUM_PEAK_HALF_BW_HZ, 0.75 * df)
    side_lo = max(bandwidth_hz, 2.5 / eff_dur_s)
    side_hi = side_lo + HUM_SIDEBAND_SPAN_HZ
    int_half_bw = max(1.0, 2.0 / eff_dur_s)
    nyquist = float(freqs[-1])

    fundamental_prom_db = 0.0
    max_prom_db = 0.0
    harmonics_detected = 0
    hum_power = 0.0
    side_floor = max(_PSD_FLOOR, 10.0 ** ((min_audible_db - HUM_SIDEBAND_FLOOR_MARGIN_DB) / 10.0))

    for k in range(1, max(1, harmonics) + 1):
        target_hz = base_hz * k
        if target_hz + side_hi >= nyquist or target_hz - side_hi <= 0.0:
            continue
        dist = np.abs(freqs - target_hz)
        peak_vals = psd[dist <= peak_half_bw]
        side_vals = psd[(dist >= side_lo) & (dist <= side_hi)]
        if not peak_vals.size or not side_vals.size:
            continue
        peak_psd = float(np.max(peak_vals))
        side_median = float(np.median(side_vals))
        ref_psd = max(side_median, side_floor)
        prom_db = 0.0 if peak_psd <= ref_psd else 10.0 * math.log10(peak_psd / ref_psd)
        if k == 1:
            fundamental_prom_db = prom_db
        if prom_db > max_prom_db:
            max_prom_db = prom_db
        if prom_db >= HUM_PROMINENCE_DB:
            harmonics_detected += 1
            int_vals = psd[dist <= int_half_bw]
            excess = np.maximum(int_vals - side_median, 0.0)
            hum_power += float(np.sum(excess)) * df

    tonal_match = fundamental_prom_db >= HUM_PROMINENCE_DB and (
        harmonics_detected >= HUM_MIN_HARMONICS
        or fundamental_prom_db >= HUM_PURE_TONE_PROMINENCE_DB
    )
    hum_db = 10.0 * math.log10(hum_power) if hum_power > _PSD_FLOOR else None
    audible = hum_db is not None and hum_db >= min_audible_db
    detected = tonal_match and audible
    ratio = min(1.0, hum_power / spectrum.total_power) if spectrum.total_power > _PSD_FLOOR else 0.0
    return _HumCandidate(
        key=f"{int(base_hz)}hz_ratio",
        base_hz=base_hz,
        fundamental_prominence_db=fundamental_prom_db,
        max_prominence_db=max_prom_db,
        harmonics_detected=harmonics_detected,
        hum_power=hum_power,
        energy_ratio=round(ratio, 5),
        detected=detected,
    )


def mains_hum_samples(
    samples: np.ndarray,
    *,
    sample_rate: int,
    hum_freqs: tuple[float, ...] = (50.0, 60.0),
    harmonics: int = 4,
    bandwidth_hz: float = 2.0,
    threshold_ratio: float = 0.05,
) -> dict[str, Any]:
    """Flag mains hum via quiet-frame Welch PSD tonal prominence and speech-relative audibility."""
    if samples.size < sample_rate * HUM_MIN_SEC:
        return {"hum_detected": False, "reason": "clip too short to analyze"}

    pcm = np.ascontiguousarray(samples, dtype=np.float64)
    levels = frame_levels_db(pcm, sample_rate)
    prof = profile_from_levels(levels, whole_track=True)
    if prof is None:
        ratios = {f"{int(base)}hz_ratio": 0.0 for base in hum_freqs}
        return {
            "hum_detected": False,
            "dominant_frequency": f"{int(hum_freqs[0])}hz_ratio",
            "energy_ratios": ratios,
            "threshold_ratio": threshold_ratio,
            "hum_db": None,
            "prominence_db": 0.0,
            "harmonics_detected": 0,
            "recommendation": None,
        }

    segments = _select_analysis_segments(pcm, levels, prof, sample_rate)
    spectrum = _welch_psd(segments, sample_rate)
    min_audible_db = prof.voice_db - HUM_UNDER_SPEECH_DB
    candidates = [
        _evaluate_hum_candidate(spectrum, base, harmonics, bandwidth_hz, min_audible_db)
        for base in hum_freqs
    ]
    ratios = {c.key: c.energy_ratio for c in candidates}
    detected_candidates = [c for c in candidates if c.detected]
    if detected_candidates:
        dominant = max(
            detected_candidates,
            key=lambda c: (c.hum_power, c.harmonics_detected, c.fundamental_prominence_db),
        )
        hum_detected = True
        hum_db: float | None = round(10.0 * math.log10(dominant.hum_power), 1)
    else:
        dominant = max(
            candidates,
            key=lambda c: (c.energy_ratio, c.harmonics_detected, c.max_prominence_db),
        )
        hum_detected = False
        hum_db = None

    return {
        "hum_detected": hum_detected,
        "dominant_frequency": dominant.key,
        "energy_ratios": ratios,
        "threshold_ratio": threshold_ratio,
        "hum_db": hum_db,
        "prominence_db": round(dominant.max_prominence_db, 2),
        "harmonics_detected": dominant.harmonics_detected,
        "recommendation": (
            f"Mains hum detected around {dominant.key}; add a notch filter or raise the "
            "highpass cutoff."
            if hum_detected
            else None
        ),
    }
