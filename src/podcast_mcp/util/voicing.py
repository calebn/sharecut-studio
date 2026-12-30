"""Pure-numpy FFT-accelerated YIN voicing and pitch estimation with mains-hum guard.

Replaces raw pitch-lag autocorrelation (70-350 Hz) across ``util/``, ``engines/``, and
``edits/`` with De Cheveigne & Kawahara (2002) Cumulative Mean Normalized Difference
Function (CMNDF) + parabolic minimum refinement over ``50-500 Hz``, paired with a
speech-band harmonicity check so narrow low-frequency mains hum (50/60 + 100/120 Hz)
or tonal HVAC drone is never scored voiced.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import numpy as np

from podcast_mcp.util.dsp import DIGITAL_SILENCE_RMS, clamp, clamp01, next_fast_len

F0_MIN_HZ = 50.0
F0_MAX_HZ = 500.0
YIN_THRESHOLD = 0.20
DEFAULT_PROBE_SEC = 0.06
DEFAULT_HOP_SEC = 0.01

# Integration window minimum for stable CMNDF on short/mid frames.
_MIN_INTEGRATION_SEC = 0.025
_MAX_INTEGRATION_SEC = 0.040
# Hum guard: pure mains hum (50/60 Hz and 100/120 Hz harmonics) puts almost all its
# energy below 250 Hz, whereas voiced speech (even 75 Hz baritone or 120 Hz harmonic
# speech) carries harmonics across 250-4000 Hz.
_MAINS_HUM_FREQS_HZ: tuple[float, ...] = (50.0, 60.0, 100.0, 120.0)
_MAINS_HUM_TOL_HZ = 4.0
_MAINS_PEAK_TOL_HZ = 8.0
_HUM_SPEECH_LO_HZ = 40.0
_HUM_UPPER_SPLIT_HZ = 250.0
_HUM_SPEECH_HI_HZ = 4000.0
_HUM_MIN_UPPER_ENERGY_FRAC = 0.06
_HUM_MIN_UPPER_PEAK_RATIO = 0.05

_SPEAKER_F0_LO_SCALE = 0.6
_SPEAKER_F0_HI_SCALE = 1.6


@dataclass(frozen=True)
class YinFrameResult:
    """Single-frame YIN voicing and pitch estimate."""

    voiced: bool
    f0_hz: float | None
    cmndf_min: float
    confidence: float


_UNVOICED = YinFrameResult(voiced=False, f0_hz=None, cmndf_min=1.0, confidence=0.0)


def _extract_prosody_segments(prosody_profile: Any) -> Sequence[Mapping[str, Any]]:
    if prosody_profile is None:
        return ()
    if isinstance(prosody_profile, Mapping):
        segs = prosody_profile.get("segments")
        return segs if isinstance(segs, Sequence) and not isinstance(segs, str) else ()
    segs = getattr(prosody_profile, "segments", None)
    if isinstance(segs, Sequence) and not isinstance(segs, str):
        return segs
    if isinstance(prosody_profile, Sequence) and not isinstance(prosody_profile, str):
        return prosody_profile
    return ()


def speaker_f0_bounds(
    prosody_profile: Any | None,
    *,
    fmin: float = F0_MIN_HZ,
    fmax: float = F0_MAX_HZ,
) -> tuple[float, float]:
    """Return speaker-calibrated ``(fmin, fmax)`` from a cached prosody profile.

    Calibrates to ``[0.6 * f0_p10, 1.6 * f0_p90]`` clamped inside ``[fmin, fmax]``.
    Falls back cleanly to ``(fmin, fmax)`` when prosody data is absent or unvoiced.
    """
    segments = _extract_prosody_segments(prosody_profile)
    p10_vals: list[float] = []
    p90_vals: list[float] = []
    med_vals: list[float] = []
    for seg in segments:
        if not isinstance(seg, Mapping):
            continue
        f0 = seg.get("f0")
        if not isinstance(f0, Mapping):
            continue
        p10 = f0.get("p10_hz")
        if isinstance(p10, int | float) and math.isfinite(p10) and p10 > 0.0:
            p10_vals.append(float(p10))
        p90 = f0.get("p90_hz")
        if isinstance(p90, int | float) and math.isfinite(p90) and p90 > 0.0:
            p90_vals.append(float(p90))
        med = f0.get("median_hz")
        if isinstance(med, int | float) and math.isfinite(med) and med > 0.0:
            med_vals.append(float(med))
            if not (isinstance(p90, int | float) and math.isfinite(p90) and p90 > 0.0):
                range_st = f0.get("range_st")
                if isinstance(range_st, int | float) and math.isfinite(range_st) and range_st > 0.0:
                    est_p90 = float(med) * (2.0 ** (min(float(range_st), 24.0) / 24.0))
                    p90_vals.append(est_p90)

    if not p10_vals and not med_vals:
        return float(fmin), float(fmax)

    f0_p10 = float(np.median(p10_vals)) if p10_vals else float(np.percentile(med_vals, 10))
    f0_p90 = float(np.median(p90_vals)) if p90_vals else float(np.percentile(med_vals, 90))
    lo = clamp(_SPEAKER_F0_LO_SCALE * f0_p10, fmin, fmax * 0.5)
    hi = clamp(_SPEAKER_F0_HI_SCALE * max(f0_p90, f0_p10), max(lo * 1.5, fmin * 1.5), fmax)
    return float(lo), float(hi)


@lru_cache(maxsize=64)
def _hum_basis(n: int, sample_rate: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    hann = np.hanning(n)
    freqs = np.fft.rfftfreq(n, d=1.0 / sample_rate)
    hi_lim = min(_HUM_SPEECH_HI_HZ, sample_rate / 2.0)
    band = (freqs >= _HUM_SPEECH_LO_HZ) & (freqs <= hi_lim)
    band_freqs = freqs[band]
    upper = (freqs >= _HUM_UPPER_SPLIT_HZ) & (freqs <= hi_lim)
    for arr in (hann, band, band_freqs, upper):
        arr.setflags(write=False)
    return hann, band, band_freqs, upper


@lru_cache(maxsize=64)
def _yin_lags(tau_max: int) -> np.ndarray:
    lags = np.arange(1, tau_max + 1, dtype=np.float64)
    lags.setflags(write=False)
    return lags


def _is_low_tonal_hum(centered: np.ndarray, sample_rate: int, f0_hz: float) -> bool:
    """True when a mains-frequency signal lacks speech-band harmonics above 250 Hz."""
    # All _MAINS_HUM_FREQS_HZ <= 120 Hz and tolerances <= 8 Hz, so f0 >= 145 Hz is never mains hum.
    if f0_hz >= 145.0 or sample_rate < int(2.0 * _HUM_UPPER_SPLIT_HZ):
        return False
    n = centered.size
    if n < 16:
        return False
    hann, band, band_freqs, upper = _hum_basis(n, sample_rate)
    spec = np.abs(np.fft.rfft(centered * hann)) ** 2
    band_spec = spec[band]
    if band_spec.size == 0:
        return False
    total = float(np.sum(band_spec))
    if total <= 1e-20:
        return True
    peak_idx = int(np.argmax(band_spec))
    peak_freq = float(band_freqs[peak_idx])
    peak_power = float(band_spec[peak_idx])
    near_mains = any(abs(f0_hz - freq) <= _MAINS_HUM_TOL_HZ for freq in _MAINS_HUM_FREQS_HZ) or (
        f0_hz < 145.0
        and any(abs(peak_freq - freq) <= _MAINS_PEAK_TOL_HZ for freq in _MAINS_HUM_FREQS_HZ)
    )
    if not near_mains:
        return False
    upper_spec = spec[upper]
    upper_energy = float(np.sum(upper_spec))
    upper_peak = float(np.max(upper_spec)) if upper_spec.size else 0.0
    return (upper_energy / total) < _HUM_MIN_UPPER_ENERGY_FRAC or (
        upper_peak / max(peak_power, 1e-20)
    ) < _HUM_MIN_UPPER_PEAK_RATIO


def _yin_cmndf(centered: np.ndarray, window: int, tau_max: int) -> np.ndarray | None:
    """Compute YIN CMNDF ``d'(0..tau_max)`` for a zero-mean 1D frame."""
    x0 = centered[:window]
    power_x0 = float(np.dot(x0, x0))
    if power_x0 <= 1e-18:
        return None
    cs = np.empty(centered.size + 1, dtype=np.float64)
    cs[0] = 0.0
    np.cumsum(centered * centered, out=cs[1:])
    power_shifted = cs[window : window + tau_max + 1] - cs[: tau_max + 1]
    nfft = next_fast_len(centered.size)
    corr = np.fft.irfft(
        np.fft.rfft(centered, n=nfft) * np.conj(np.fft.rfft(x0, n=nfft)),
        n=nfft,
    )[: tau_max + 1]
    diff = np.maximum(0.0, power_x0 + power_shifted - 2.0 * corr)
    running = np.cumsum(diff[1:])
    lags = _yin_lags(tau_max)
    cmndf = np.ones(tau_max + 1, dtype=np.float64)
    valid = running > 1e-18
    cmndf[1:] = np.where(valid, diff[1:] * lags / np.where(valid, running, 1.0), 1.0)
    return cmndf


def _pick_dip(
    cmndf: np.ndarray, tau_min: int, tau_max: int, threshold: float, *, interior: bool
) -> int | None:
    """First CMNDF dip below ``threshold``, walked to its local minimum."""
    tau = tau_min
    while tau <= tau_max:
        if cmndf[tau] < threshold:
            while tau + 1 <= tau_max and cmndf[tau + 1] < cmndf[tau]:
                tau += 1
            if not interior or (
                tau_min < tau < tau_max
                and cmndf[tau] < cmndf[tau - 1]
                and cmndf[tau] <= cmndf[tau + 1]
            ):
                return tau
            while tau + 1 <= tau_max and cmndf[tau + 1] >= cmndf[tau]:
                tau += 1
        tau += 1
    return None


def _parabolic_refine(cmndf: np.ndarray, tau: int, tau_min: int, tau_max: int) -> float:
    if not (tau_min < tau < tau_max):
        return float(tau)
    denom = cmndf[tau - 1] - 2.0 * cmndf[tau] + cmndf[tau + 1]
    if abs(denom) <= 1e-12:
        return float(tau)
    delta = 0.5 * (cmndf[tau - 1] - cmndf[tau + 1]) / denom
    return float(tau) + clamp(float(delta), -0.5, 0.5)


def yin_frame(
    frame: np.ndarray,
    sr: int,
    *,
    fmin: float = F0_MIN_HZ,
    fmax: float = F0_MAX_HZ,
    threshold: float = YIN_THRESHOLD,
    reject_hum: bool = True,
    interior: bool = False,
) -> YinFrameResult:
    """Estimate voicing and fundamental frequency on one frame via FFT-accelerated YIN.

    Returns :class:`YinFrameResult` with ``confidence = 1 - cmndf_min`` for voiced frames
    and ``confidence = 0.0`` when unvoiced, silent, or rejected by the mains-hum guard.
    """
    n = frame.size
    if n < 8 or sr <= 0 or fmin <= 0.0 or fmax <= fmin:
        return _UNVOICED
    tau_min = max(2, int(sr / fmax))
    tau_max = min(int(sr / fmin), n // 2 - 1)
    if tau_max <= tau_min:
        return _UNVOICED
    desired_w = max(tau_max, int(_MIN_INTEGRATION_SEC * sr))
    max_w = max(desired_w, int(_MAX_INTEGRATION_SEC * sr))
    window = min(n - tau_max, max_w)
    if window < tau_min:
        return _UNVOICED

    centered = frame.astype(np.float64, copy=False) - float(np.mean(frame))
    # Anchor the YIN reference window on the louder half so rising vowel onsets do not
    # inflate ``power_shifted`` above ``power_x0``; time reversal preserves F0 and |FFT|.
    if float(np.dot(centered[-window:], centered[-window:])) > float(
        np.dot(centered[:window], centered[:window])
    ):
        centered = centered[::-1]
    cmndf = _yin_cmndf(centered, window, tau_max)
    if cmndf is None:
        return _UNVOICED

    found = _pick_dip(cmndf, tau_min, tau_max, threshold, interior=interior)
    if found is None:
        raw_min = clamp01(float(np.min(cmndf[tau_min : tau_max + 1])))
        return YinFrameResult(voiced=False, f0_hz=None, cmndf_min=raw_min, confidence=0.0)

    refined = _parabolic_refine(cmndf, found, tau_min, tau_max)
    f0_hz = float(sr) / refined
    if not (fmin <= f0_hz <= fmax):
        raw_min = clamp01(float(cmndf[found]))
        return YinFrameResult(voiced=False, f0_hz=None, cmndf_min=raw_min, confidence=0.0)

    if reject_hum and _is_low_tonal_hum(centered, sr, f0_hz):
        return _UNVOICED

    cmin = clamp01(float(cmndf[found]))
    return YinFrameResult(
        voiced=True,
        f0_hz=f0_hz,
        cmndf_min=cmin,
        confidence=clamp01(1.0 - cmin),
    )


def _iter_probe_frames(
    samples: np.ndarray,
    sr: int,
    probe_sec: float,
    hop_sec: float,
) -> np.ndarray:
    if samples.size == 0 or sr <= 0:
        return np.empty((0, 0), dtype=np.float64)
    frame = min(samples.size, max(1, round(sr * probe_sec)))
    hop = max(1, round(sr * hop_sec))
    return np.lib.stride_tricks.sliding_window_view(samples, frame)[::hop]


_YIN_BATCH_SIZE = 32


def _yin_bounds(n: int, sr: int, fmin: float, fmax: float) -> tuple[int, int, int] | None:
    if n < 8 or sr <= 0 or fmin <= 0.0 or fmax <= fmin:
        return None
    tau_min = max(2, int(sr / fmax))
    tau_max = min(int(sr / fmin), n // 2 - 1)
    if tau_max <= tau_min:
        return None
    desired_w = max(tau_max, int(_MIN_INTEGRATION_SEC * sr))
    max_w = max(desired_w, int(_MAX_INTEGRATION_SEC * sr))
    window = min(n - tau_max, max_w)
    if window < tau_min:
        return None
    return tau_min, tau_max, window


def _yin_batch_cmndf(
    centered: np.ndarray, window: int, tau_max: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Batched YIN CMNDF on ``(m, n)`` zero-mean rows; returns ``(centered, cmndf, active)``."""
    e_left = np.einsum("ij,ij->i", centered[:, :window], centered[:, :window])
    e_right = np.einsum("ij,ij->i", centered[:, -window:], centered[:, -window:])
    flip = e_right > e_left
    if flip.any():
        centered[flip] = centered[flip, ::-1]
    power_x0 = np.where(flip, e_right, e_left)
    active = power_x0 > 1e-18
    if not active.any():
        return centered, np.empty((0, tau_max + 1), dtype=np.float64), active
    act_c = centered if active.all() else centered[active]
    px0 = power_x0 if active.all() else power_x0[active]
    r, n = act_c.shape
    cs = np.zeros((r, n + 1), dtype=np.float64)
    np.cumsum(act_c * act_c, axis=1, out=cs[:, 1:])
    power_shifted = cs[:, window : window + tau_max + 1] - cs[:, : tau_max + 1]
    nfft = next_fast_len(n)
    spec_all = np.fft.rfft(act_c, n=nfft, axis=1)
    spec_x0 = np.fft.rfft(act_c[:, :window], n=nfft, axis=1)
    corr = np.fft.irfft(spec_all * np.conj(spec_x0), n=nfft, axis=1)[:, : tau_max + 1]
    diff = np.maximum(0.0, px0[:, None] + power_shifted - 2.0 * corr)
    running = np.cumsum(diff[:, 1:], axis=1)
    lags = _yin_lags(tau_max)
    valid = running > 1e-18
    cmndf = np.ones((r, tau_max + 1), dtype=np.float64)
    cmndf[:, 1:] = np.where(valid, diff[:, 1:] * lags / np.where(valid, running, 1.0), 1.0)
    return centered, cmndf, active


def _score_cmndf_row(
    centered_row: np.ndarray,
    cmndf: np.ndarray,
    sr: int,
    *,
    bounds: tuple[int, int, float, float],
    threshold: float,
    interior: bool,
    reject_hum: bool,
) -> tuple[float, float]:
    tau_min, tau_max, fmin, fmax = bounds
    if float(np.min(cmndf[tau_min : tau_max + 1])) >= threshold:
        return (0.0, 0.0)
    found = _pick_dip(cmndf, tau_min, tau_max, threshold, interior=interior)
    if found is None:
        return (0.0, 0.0)
    f0_hz = float(sr) / _parabolic_refine(cmndf, found, tau_min, tau_max)
    if not (fmin <= f0_hz <= fmax):
        return (0.0, 0.0)
    if reject_hum and _is_low_tonal_hum(centered_row, sr, f0_hz):
        return (0.0, 0.0)
    return (clamp01(1.0 - clamp01(float(cmndf[found]))), f0_hz)


def _yin_pairs(
    frames: np.ndarray,
    sr: int,
    *,
    fmin: float,
    fmax: float,
    threshold: float,
    interior: bool,
    min_rms: float,
    reject_hum: bool,
    first_batch: int = _YIN_BATCH_SIZE,
) -> Iterator[tuple[float, float]]:
    if frames.shape[0] == 0:
        return
    bounds = _yin_bounds(frames.shape[1], sr, fmin, fmax)
    if bounds is None:
        yield from ((0.0, 0.0) for _ in range(frames.shape[0]))
        return
    tau_min, tau_max, window = bounds
    rms_gate = max(0.0, float(min_rms))
    rms_gate_sq = rms_gate * rms_gate
    n = frames.shape[1]
    score_bounds = (tau_min, tau_max, fmin, fmax)
    start = 0
    step = max(1, first_batch)
    while start < frames.shape[0]:
        chunk = frames[start : start + step].astype(np.float64, copy=True)
        start += step
        step = _YIN_BATCH_SIZE
        m = chunk.shape[0]
        if rms_gate > 0.0:
            mean_sq = np.einsum("ij,ij->i", chunk, chunk) / n
            loud = mean_sq >= rms_gate_sq
        else:
            loud = np.ones(m, dtype=bool)
        if not loud.any():
            yield from ((0.0, 0.0) for _ in range(m))
            continue
        sub = chunk if loud.all() else chunk[loud]
        sub -= sub.mean(axis=1, keepdims=True)
        centered_sub, cmndf_sub, active_sub = _yin_batch_cmndf(sub, window, tau_max)
        sub_idx = 0
        act_idx = 0
        for keep in loud:
            if not keep:
                yield (0.0, 0.0)
                continue
            if not active_sub[sub_idx]:
                sub_idx += 1
                yield (0.0, 0.0)
                continue
            yield _score_cmndf_row(
                centered_sub[sub_idx],
                cmndf_sub[act_idx],
                sr,
                bounds=score_bounds,
                threshold=threshold,
                interior=interior,
                reject_hum=reject_hum,
            )
            sub_idx += 1
            act_idx += 1


def yin_batch_frames(
    frames: np.ndarray,
    sr: int,
    *,
    fmin: float = F0_MIN_HZ,
    fmax: float = F0_MAX_HZ,
    threshold: float = YIN_THRESHOLD,
    interior: bool = False,
    min_rms: float = 0.0,
    reject_hum: bool = True,
) -> Iterator[tuple[float, float]]:
    """Yield ``(confidence, f0_hz)`` per row of a 2D ``frames`` array using batched YIN."""
    return _yin_pairs(
        frames,
        sr,
        fmin=fmin,
        fmax=fmax,
        threshold=threshold,
        interior=interior,
        min_rms=min_rms,
        reject_hum=reject_hum,
    )


def yin_pitch_probes(
    samples: np.ndarray,
    sr: int,
    probe_sec: float = DEFAULT_PROBE_SEC,
    hop_sec: float = DEFAULT_HOP_SEC,
    *,
    fmin: float = F0_MIN_HZ,
    fmax: float = F0_MAX_HZ,
    threshold: float = YIN_THRESHOLD,
    interior: bool = False,
    min_rms: float = DIGITAL_SILENCE_RMS,
    reject_hum: bool = True,
) -> tuple[tuple[float, float], ...]:
    """Per-probe ``(confidence, f0_hz)`` pairs across ``samples`` via YIN.

    Silent, sub-``min_rms``, unvoiced, or mains-hum frames emit ``(0.0, 0.0)``.
    """
    frames = _iter_probe_frames(samples, sr, probe_sec, hop_sec)
    return tuple(
        _yin_pairs(
            frames,
            sr,
            fmin=fmin,
            fmax=fmax,
            threshold=threshold,
            interior=interior,
            min_rms=min_rms,
            reject_hum=reject_hum,
        )
    )


def yin_voiced_enough(
    samples: np.ndarray,
    sr: int,
    *,
    need: int,
    peak: float,
    probe_sec: float = DEFAULT_PROBE_SEC,
    hop_sec: float = DEFAULT_HOP_SEC,
    fmin: float = F0_MIN_HZ,
    fmax: float = F0_MAX_HZ,
    interior: bool = False,
) -> bool | None:
    """Whether ``need`` probes reach confidence ``peak``, as counting :func:`yin_voicing_probes`
    says it, but stopping at the ``need``-th; ``None`` when there are fewer than ``need``
    probes and too few of them voiced."""
    frames = _iter_probe_frames(samples, sr, probe_sec, hop_sec)
    voiced = 0
    for conf, _f0 in _yin_pairs(
        frames,
        sr,
        fmin=fmin,
        fmax=fmax,
        threshold=YIN_THRESHOLD,
        interior=interior,
        min_rms=DIGITAL_SILENCE_RMS,
        reject_hum=True,
        first_batch=min(_YIN_BATCH_SIZE, max(8, need * 2)),
    ):
        voiced += conf >= peak
        if voiced >= need:
            return True
    return False if frames.shape[0] >= need else None


def yin_voicing_probes(
    samples: np.ndarray,
    sr: int,
    probe_sec: float = DEFAULT_PROBE_SEC,
    hop_sec: float = DEFAULT_HOP_SEC,
    *,
    fmin: float = F0_MIN_HZ,
    fmax: float = F0_MAX_HZ,
    threshold: float = YIN_THRESHOLD,
    interior: bool = False,
    min_rms: float = DIGITAL_SILENCE_RMS,
    reject_hum: bool = True,
) -> tuple[float, ...]:
    """Per-probe YIN voicing confidence ``0.0..1.0`` across ``samples``."""
    return tuple(
        conf
        for conf, _f0 in yin_pitch_probes(
            samples,
            sr,
            probe_sec=probe_sec,
            hop_sec=hop_sec,
            fmin=fmin,
            fmax=fmax,
            threshold=threshold,
            interior=interior,
            min_rms=min_rms,
            reject_hum=reject_hum,
        )
    )


def yin_voicing_probes_array(
    samples: np.ndarray,
    sample_rate: int,
    *,
    probe_sec: float = DEFAULT_PROBE_SEC,
    hop_sec: float = DEFAULT_HOP_SEC,
    fmin: float = F0_MIN_HZ,
    fmax: float = F0_MAX_HZ,
    interior: bool = False,
    threshold: float = YIN_THRESHOLD,
) -> np.ndarray:
    """NumPy array view of :func:`yin_voicing_probes` matching ``dsp.voicing_probes``."""
    probes = yin_voicing_probes(
        samples,
        sample_rate,
        probe_sec=probe_sec,
        hop_sec=hop_sec,
        fmin=fmin,
        fmax=fmax,
        threshold=threshold,
        interior=interior,
    )
    return np.asarray(probes, dtype=np.float64)
