"""Stateless FFT frame-bank normalized cross-correlation for bleed echo detection.

Pure numpy helper extracted from ``bleed_echo.py`` to compute per-frame peak lag and
overlap-normalized correlation across ``[-max_lag_sec, +max_lag_sec]`` with a
smallest-``|lag|`` tie-break on periodic voiced speech.
"""

from __future__ import annotations

import numpy as np

_MIN_POWER_RATIO = 1e-8
_EPS = float(np.finfo(np.float64).eps)
# On periodic voiced speech (vowels/harmonics), pitch-period multiples inside ±300 ms can
# tie within noise (~1e-3) of the true peak; preferring the smallest |lag| within this band
# keeps periodic bursts locked to one consistent lag instead of scattering across periods.
_PEAK_TIE_NCC = 0.005


def frame_lag_copy_rows(
    source: np.ndarray,
    bleed: np.ndarray,
    *,
    n_frames: int,
    selected: np.ndarray,
    partner: np.ndarray,
    sample_rate: int,
    frame: int,
    max_lag_sec: float,
    copy_ncc: float,
    chunk_size: int,
) -> list[tuple[int, float, float]]:
    """Return ``(frame_idx, lag_ms, peak_ncc)`` rows meeting ``copy_ncc``."""
    max_lag = max(1, round(max_lag_sec * sample_rate))
    n_samples = n_frames * frame
    if n_frames == 0 or selected.size == 0:
        return []
    span = frame + 2 * max_lag
    fft_n = 1 << (span - 1).bit_length()
    source_frames = source[:n_samples].reshape(n_frames, frame)
    # One float64 buffer: converting and then padding would hold two copies of the track.
    lane = bleed[:n_samples]
    bleed_padded = np.zeros(lane.size + 2 * max_lag, dtype=np.float64)
    bleed_padded[max_lag : max_lag + lane.size] = lane
    bleed_views = np.lib.stride_tricks.sliding_window_view(bleed_padded, span)
    lag_idx = np.arange(2 * max_lag + 1)[None, :]
    rows: list[tuple[int, float, float]] = []
    for lo in range(0, selected.size, chunk_size):
        chunk = selected[lo : lo + chunk_size]
        a = source_frames[chunk].astype(np.float64)
        a -= a.mean(axis=1, keepdims=True)
        energy_a = np.einsum("ij,ij->i", a, a)
        live = energy_a > 0.0
        if not live.all():
            chunk, a, energy_a = chunk[live], a[live], energy_a[live]
        if not chunk.size:
            continue
        starts = partner[chunk] * frame
        b = bleed_views[starts].copy()
        b -= b.mean(axis=1, keepdims=True)
        cs1 = np.empty((b.shape[0], span + 1), dtype=np.float64)
        cs1[:, 0] = 0.0
        np.cumsum(b, axis=1, out=cs1[:, 1:])
        cs2 = np.empty((b.shape[0], span + 1), dtype=np.float64)
        cs2[:, 0] = 0.0
        np.cumsum(b * b, axis=1, out=cs2[:, 1:])
        win_sum = cs1[:, frame:] - cs1[:, :-frame]
        win_sq = cs2[:, frame:] - cs2[:, :-frame]
        energy_b = win_sq - (win_sum * win_sum) / frame
        num = np.fft.irfft(
            np.fft.rfft(b, fft_n, axis=1) * np.conj(np.fft.rfft(a, fft_n, axis=1)),
            fft_n,
            axis=1,
        )[:, : 2 * max_lag + 1]
        in_bounds = (lag_idx >= max_lag - starts[:, None]) & (
            lag_idx <= n_samples - frame - starts[:, None] + max_lag
        )
        valid = in_bounds & (
            energy_b > np.maximum(energy_a[:, None] * _MIN_POWER_RATIO, frame * _EPS * win_sq)
        )
        denom = np.sqrt(np.where(valid, energy_a[:, None] * energy_b, 1.0))
        ncc = np.where(valid, np.minimum(1.0, num / denom), 0.0)
        row_max = np.max(ncc, axis=1)
        near_peak = (row_max[:, None] >= copy_ncc) & (
            ncc >= np.maximum(copy_ncc, row_max[:, None] - _PEAK_TIE_NCC)
        )
        dist = np.abs(lag_idx - max_lag)
        k = np.argmin(np.where(near_peak, dist, 2 * max_lag + 2), axis=1)
        peak = ncc[np.arange(chunk.size), k]
        for i, ki, p in zip(chunk, k, peak, strict=True):
            if p >= copy_ncc:
                rows.append((int(i), (int(ki) - max_lag) / sample_rate * 1000.0, float(p)))
    return rows
