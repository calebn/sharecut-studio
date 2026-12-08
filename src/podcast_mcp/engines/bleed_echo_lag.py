"""Which bleed copies share one acoustic path, held steady or on a clock-drift line.

Two recorders' clocks run 50 to 100 ppm apart, so one path's lag can walk 30 to 60 ms over
an episode. Extracted from ``bleed_echo.py`` (#5589).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from podcast_mcp.engines.bleed_echo import EchoConfig


def log_binomial_tail(k: int, n: int, p: float) -> float:
    """``log(binomial_tail(k, n, p))`` without underflow, to rank tails far below 1e-300."""
    if k <= 0:
        return 0.0
    if k > n or p <= 0.0:
        return -math.inf
    if p >= 1.0:
        return 0.0
    log_p, log_q = math.log(p), math.log1p(-p)
    j = np.arange(k, n + 1, dtype=np.float64)
    terms = (
        math.lgamma(n + 1)
        - np.array([math.lgamma(x + 1) + math.lgamma(n - x + 1) for x in j.tolist()])
        + j * log_p
        + (n - j) * log_q
    )
    top = float(terms.max())
    return min(0.0, top + math.log(float(np.exp(terms - top).sum())))


@dataclass(frozen=True)
class LagFit:
    """The consistent copies, the lag at ``mid_sec`` and its slope in ms per second."""

    rows: list[tuple[int, float, float]]
    mid_sec: float
    slope_ms_per_sec: float

    def trend_ms(self, t_sec: float) -> float:
        """How far the lag at ``t_sec`` sits from the lag at ``mid_sec``."""
        return self.slope_ms_per_sec * (t_sec - self.mid_sec)


def _lag_bin_count(
    times: np.ndarray, lags: np.ndarray, slope: float, mid: float, tolerance_ms: float
) -> tuple[int, float]:
    """Copies within ``tolerance_ms`` of the most common half-millisecond bin of the lags
    taken back by ``slope`` (the first one met on a tie), and that bin."""
    level = lags - slope * (times - mid)
    bins = np.rint(level * 2.0).astype(np.int64)
    low = int(bins.min())
    counts = np.bincount(bins - low)
    tied = np.flatnonzero(counts == counts.max()) + low
    mode_bin = int(bins[np.isin(bins, tied)][0]) if tied.size > 1 else int(tied[0])
    mode = mode_bin / 2.0
    return int(np.count_nonzero(np.abs(level - mode) <= tolerance_ms)), mode


def consistent_copies(
    copies: list[tuple[int, float, float]],
    cfg: EchoConfig,
    *,
    frame_sec: float,
    drift: bool = False,
) -> LagFit:
    """Copies within ``lag_tolerance_ms`` of the most common half-millisecond lag bin.

    With ``drift``, the lags are first taken back by the slope, up to ``max_drift_ppm``,
    that keeps the most copies (the steady lag on a tie); slopes are tried in steps that
    move the line at most ``lag_tolerance_ms`` / 2 across the copies' span."""
    if not copies:
        return LagFit([], 0.0, 0.0)
    times = np.array([c[0] for c in copies], dtype=np.float64) * frame_sec
    lags = np.array([c[1] for c in copies], dtype=np.float64)
    mid = float(times.min() + times.max()) / 2.0
    half = float(times.max()) - mid
    slope = 0.0
    best, mode = _lag_bin_count(times, lags, 0.0, mid, cfg.lag_tolerance_ms)
    max_slope = cfg.max_drift_ppm * 1e-3  # 1 ppm is 1 µs per second, 1e-3 ms per second
    if drift and half > 0.0 and max_slope > 0.0:
        step = cfg.lag_tolerance_ms / (2.0 * half)
        for i in range(1, math.floor(max_slope / step) + 1):
            for candidate in (i * step, -i * step):
                count, candidate_mode = _lag_bin_count(
                    times, lags, candidate, mid, cfg.lag_tolerance_ms
                )
                if count > best:
                    slope, best, mode = candidate, count, candidate_mode
    keep = np.abs(lags - slope * (times - mid) - mode) <= cfg.lag_tolerance_ms
    if not keep.any():
        return LagFit([], mid, 0.0)
    # The lag is reported at the median time of the copies that hold it, not the middle of
    # every copy's span, so an echo over part of the span (and the few chance copies the
    # line passes elsewhere) isn't read off the line where it has no copies.
    kept_times = times[keep]
    mid = float(np.median(kept_times))
    if slope:
        # The grid places the line to half the tolerance; the median slope between each kept
        # copy and the one half the copies later reads the drift itself, and the few chance
        # copies the line passes far from the echo can't lever it as a least-squares fit.
        order = np.argsort(kept_times, kind="stable")
        t_sorted, l_sorted = kept_times[order], lags[keep][order]
        half_n = max(1, t_sorted.size // 2)
        dt = t_sorted[half_n:] - t_sorted[: t_sorted.size - half_n]
        dl = l_sorted[half_n:] - l_sorted[: t_sorted.size - half_n]
        ok = dt > 0.0
        if ok.any():
            fitted = float(np.median(dl[ok] / dt[ok]))
            slope = min(max(fitted, -max_slope), max_slope)
    return LagFit([c for c, k in zip(copies, keep, strict=True) if k], mid, slope)


def steady_or_drift(
    copies: list[tuple[int, float, float]],
    cfg: EchoConfig,
    *,
    frame_sec: float,
    dominated: int,
    nulls: tuple[float | None, float | None],
) -> tuple[LagFit, float | None]:
    """The steady fit and its null rate, or the drift line's when its count is the less
    probable under a null searched the same way (clock drift spreads the steady lag)."""
    steady_null, drift_null = nulls
    fit = consistent_copies(copies, cfg, frame_sec=frame_sec)
    drift_fit = consistent_copies(copies, cfg, frame_sec=frame_sec, drift=True)
    if (
        drift_fit.slope_ms_per_sec
        and steady_null is not None
        and drift_null is not None
        and log_binomial_tail(len(drift_fit.rows), dominated, drift_null)
        < log_binomial_tail(len(fit.rows), dominated, steady_null)
    ):
        return drift_fit, drift_null
    return fit, steady_null
