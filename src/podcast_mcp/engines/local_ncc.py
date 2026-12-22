"""Overlap-normalized local-window cross-correlation of one mic against another.

Zero-mean ``|NCC|`` over a bounded lag range, with the lag sums computed a chunk at a
time for long inputs, so memory does not grow with the signal.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from podcast_mcp.engines.debleed_samples import Samples, iter_spans
from podcast_mcp.util.dsp import DIGITAL_SILENCE_RMS

LOCAL_BLEED_MAX_LAG_SEC = 0.50
_LOCAL_PEAK_EXCLUSION_SEC = 0.010
_LOCAL_MIN_OVERLAP_SEC = 0.10
LAG_SUM_CHUNK = 1 << 20


@dataclass(frozen=True)
class LocalBleedEchoResult:
    """Overlap-normalized local-window cross-correlation over ``[-max_lag_sec, +max_lag_sec]``."""

    lag_ms: float | None
    peak_ncc: float
    background_mean: float
    background_std: float
    z_score: float
    measured_samples: int


def _lag_sums_single(
    v: Samples, p: Samples, m: Samples | None, n: int, lags: np.ndarray
) -> tuple[np.ndarray, ...]:
    vv = np.asarray(v[:n], dtype=np.float64)
    pp = np.asarray(p[:n], dtype=np.float64)
    mm = np.ones(n, dtype=np.float64) if m is None else np.asarray(m[:n], dtype=np.float64)
    vm = vv * mm
    fft_n = 1 << (2 * n - 1).bit_length()
    spec_p = np.fft.rfft(pp, fft_n)
    spec_m = np.fft.rfft(mm, fft_n)
    idx = np.where(lags >= 0, lags, fft_n + lags)
    raw_dot = np.fft.irfft(np.fft.rfft(vm, fft_n) * np.conj(spec_p), fft_n)[idx]
    sp = np.fft.irfft(spec_m * np.conj(spec_p), fft_n)[idx]
    sqp = np.fft.irfft(spec_m * np.conj(np.fft.rfft(pp * pp, fft_n)), fft_n)[idx]
    v_lo, v_hi = np.maximum(0, lags), np.minimum(n, n + lags)
    m_cs = np.cumsum(np.r_[0.0, mm])
    vm_cs = np.cumsum(np.r_[0.0, vm])
    vm2_cs = np.cumsum(np.r_[0.0, vm * vm])
    return (
        raw_dot,
        sp,
        sqp,
        m_cs[v_hi] - m_cs[v_lo],
        vm_cs[v_hi] - vm_cs[v_lo],
        vm2_cs[v_hi] - vm2_cs[v_lo],
    )


def _lag_sums_chunked(
    v: Samples, p: Samples, m: Samples | None, n: int, lags: np.ndarray
) -> tuple[np.ndarray, ...]:
    """Overlap-save lag sums, ``LAG_SUM_CHUNK`` victim samples at a time.

    A chunk ``[a, b)`` of the masked victim meets the peer over ``[a - L, b + L)`` (zero outside
    the signal), so each chunk's lag sums are one linear correlation inside an FFT that cannot
    wrap. Window sums need the cumulative sums only at the few indices the lags select; they
    carry from chunk to chunk, so they equal the one-pass cumulative sums exactly.
    """
    max_lag = int(lags[-1])
    span = 2 * max_lag
    chunk = LAG_SUM_CHUNK
    fft_n = 1 << (chunk + span - 1).bit_length()
    reverse = max_lag - lags
    raw_dot = np.zeros(lags.size, dtype=np.float64)
    sp = np.zeros_like(raw_dot)
    sqp = np.zeros_like(raw_dot)
    v_lo, v_hi = np.maximum(0, lags), np.minimum(n, n + lags)
    need = np.unique(np.r_[v_lo, v_hi])
    prefix = np.zeros((3, need.size), dtype=np.float64)
    carry = np.zeros(3, dtype=np.float64)
    for a, b in iter_spans(n, chunk):
        vc = np.asarray(v[a:b], dtype=np.float64)
        mc = np.ones(b - a, dtype=np.float64) if m is None else np.asarray(m[a:b], dtype=np.float64)
        vmc = vc * mc
        p_lo, p_hi = max(a - max_lag, 0), min(b + max_lag, n)
        pc = np.zeros(b - a + span, dtype=np.float64)
        pc[p_lo - (a - max_lag) : p_hi - (a - max_lag)] = p[p_lo:p_hi]
        spec_p = np.fft.rfft(pc, fft_n)
        spec_m = np.fft.rfft(mc, fft_n)
        raw_dot += np.fft.irfft(spec_p * np.conj(np.fft.rfft(vmc, fft_n)), fft_n)[reverse]
        sp += np.fft.irfft(spec_p * np.conj(spec_m), fft_n)[reverse]
        sqp += np.fft.irfft(np.fft.rfft(pc * pc, fft_n) * np.conj(spec_m), fft_n)[reverse]
        first, last = np.searchsorted(need, a, "left"), np.searchsorted(need, b, "right")
        for row, series in enumerate((mc, vmc, vmc * vmc)):
            running = np.cumsum(np.r_[carry[row], series])
            prefix[row, first:last] = running[need[first:last] - a]
            carry[row] = running[-1]
    lo, hi = np.searchsorted(need, v_lo), np.searchsorted(need, v_hi)
    return (
        raw_dot,
        sp,
        sqp,
        prefix[0, hi] - prefix[0, lo],
        prefix[1, hi] - prefix[1, lo],
        prefix[2, hi] - prefix[2, lo],
    )


def _lag_sums(
    v: Samples, p: Samples, m: Samples | None, n: int, lags: np.ndarray
) -> tuple[np.ndarray, ...]:
    """Per lag: ``sum m*v*p``, ``sum m*p``, ``sum m*p^2`` and the window's ``sum m``, ``sum m*v``, ``sum m*v^2``."""
    if n <= LAG_SUM_CHUNK:
        return _lag_sums_single(v, p, m, n, lags)
    return _lag_sums_chunked(v, p, m, n, lags)


def overlap_normalized_ncc(
    victim_samples: Samples,
    peer_samples: Samples,
    sample_rate: int,
    *,
    max_lag_sec: float = LOCAL_BLEED_MAX_LAG_SEC,
    mask: Samples | None = None,
    signed: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    """Compute zero-mean overlap-normalized ``|NCC|`` across ``[-max_lag_sec, +max_lag_sec]``.

    ``signed=True`` keeps the sign, for envelopes: a victim that gets quieter whenever the
    peer talks (a ducked noise floor) is anti-correlated, which is not bleed.

    Inputs up to ``LAG_SUM_CHUNK`` samples use one FFT. Longer ones are correlated a chunk at
    a time, so memory does not grow with the signal.
    """
    n = min(victim_samples.size, peer_samples.size)
    if sample_rate <= 0 or max_lag_sec <= 0.0 or n < 16:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float64)
    max_lag = min(max(1, round(max_lag_sec * sample_rate)), n // 2)
    lags = np.arange(-max_lag, max_lag + 1, dtype=np.int64)
    raw_dot, sp, sqp, cnt, sv, sqv = _lag_sums(victim_samples, peer_samples, mask, n, lags)
    min_overlap = max(16.0, min(float(n) * 0.25, _LOCAL_MIN_OVERLAP_SEC * sample_rate))
    safe_cnt = np.maximum(cnt, 1.0)
    var_v = np.maximum(0.0, sqv - (sv * sv) / safe_cnt)
    var_p = np.maximum(0.0, sqp - (sp * sp) / safe_cnt)
    cov = raw_dot - (sv * sp) / safe_cnt
    min_energy = safe_cnt * (DIGITAL_SILENCE_RMS**2)
    usable = (cnt >= min_overlap) & (var_v >= min_energy) & (var_p >= min_energy)
    scores = np.zeros(lags.size, dtype=np.float64)
    if np.any(usable):
        corr = cov[usable] / np.sqrt(var_v[usable] * var_p[usable])
        scores[usable] = np.clip(corr, -1.0, 1.0) if signed else np.clip(np.abs(corr), 0.0, 1.0)
    return lags, scores


def measure_local_bleed_echo(
    victim_samples: Samples,
    peer_samples: Samples,
    sample_rate: int,
    *,
    max_lag_sec: float = LOCAL_BLEED_MAX_LAG_SEC,
    mask: Samples | None = None,
) -> LocalBleedEchoResult:
    """Measure peak overlap-normalized local NCC and lag z-score over ``±max_lag_sec``."""
    n = min(victim_samples.size, peer_samples.size)
    measured = (
        n
        if mask is None
        else sum(int(np.count_nonzero(mask[a:b])) for a, b in iter_spans(n, LAG_SUM_CHUNK))
    )
    lags, scores = overlap_normalized_ncc(
        victim_samples, peer_samples, sample_rate, max_lag_sec=max_lag_sec, mask=mask
    )
    if scores.size == 0 or not np.any(scores > 0.0):
        return LocalBleedEchoResult(None, 0.0, 0.0, 0.0, 0.0, measured)
    peak_idx = int(np.argmax(scores))
    peak_ncc = float(scores[peak_idx])
    lag_ms = float(lags[peak_idx]) / sample_rate * 1000.0
    excl = max(1, round(_LOCAL_PEAK_EXCLUSION_SEC * sample_rate))
    bg_mask = np.ones(scores.size, dtype=bool)
    bg_mask[max(0, peak_idx - excl) : min(scores.size, peak_idx + excl + 1)] = False
    bg = scores[bg_mask]
    bg_mean = float(np.mean(bg)) if bg.size else 0.0
    bg_std = float(np.std(bg)) if bg.size else 0.0
    z_score = (peak_ncc - bg_mean) / max(bg_std, 1e-6) if bg.size else 0.0
    return LocalBleedEchoResult(lag_ms, peak_ncc, bg_mean, bg_std, float(z_score), measured)


def ncc_at_lag(
    victim_samples: Samples,
    peer_samples: Samples,
    sample_rate: int,
    lag_ms: float,
    *,
    tolerance_ms: float = 2.0,
    mask: Samples | None = None,
) -> float:
    """Evaluate overlap-normalized ``|NCC|`` around a known ``lag_ms`` (±``tolerance_ms``)."""
    max_lag_sec = max(abs(lag_ms) + tolerance_ms, 5.0) / 1000.0
    lags, scores = overlap_normalized_ncc(
        victim_samples, peer_samples, sample_rate, max_lag_sec=max_lag_sec, mask=mask
    )
    if scores.size == 0:
        return 0.0
    center = round(lag_ms / 1000.0 * sample_rate)
    tol = max(1, round(tolerance_ms / 1000.0 * sample_rate))
    in_band = (lags >= center - tol) & (lags <= center + tol)
    return float(np.max(scores[in_band])) if np.any(in_band) else 0.0
