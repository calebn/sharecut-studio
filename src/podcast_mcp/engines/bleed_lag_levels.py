"""Window lags read as plateau levels on one clock-drift line (:mod:`engines.bleed_latency`)."""

from __future__ import annotations

import numpy as np

MIN_SUPPORTED_WINDOWS = 5
# Clean linear crystal-oscillator clock drift (50-150 ppm typical, up to 300 ppm worst-case
# consumer codec) stays modelable and solvable; steeper rates (e.g. 500 ppm runaway clock)
# or erratic non-linear wandering are flagged as unmodelable drift.
MAX_LINEAR_DRIFT_RATE = 300e-6


def _drift_levels(
    times: np.ndarray, lags: np.ndarray, deadband_sec: float
) -> tuple[np.ndarray, float] | None:
    """Windows labelled by their plateau level, and the drift rate that lines them up.

    A latency that steps and holds, on a clock that drifts, draws parallel sloped
    plateaus. The rate is the one that puts the most window pairs within ``deadband_sec``
    of each other once the slope is taken out (the smallest on a tie, so a steady lane
    keeps none); the windows are then grouped into levels, the rate is refined from pairs
    inside one level, and the grouping is redone. ``None`` unless the levels are few and
    long-lived: each holds at least ``MIN_SUPPORTED_WINDOWS`` windows on average, so a
    scatter of lags does not become a staircase of one-window levels that fits anything.
    """
    rates = np.linspace(-MAX_LINEAR_DRIFT_RATE, MAX_LINEAR_DRIFT_RATE, 301)
    gap = lags[:, None] - lags[None, :]
    span = times[:, None] - times[None, :]
    close = np.array([(np.abs(gap - rate * span) <= deadband_sec).sum() for rate in rates])
    best = np.flatnonzero(close == close.max())
    rate = float(rates[best[np.argmin(np.abs(rates[best]))]])
    labels = _level_labels(lags - rate * times, deadband_sec)
    same = (labels[:, None] == labels[None, :]) & (span > 0)
    if same.any():
        rate = float(np.median((gap / np.where(span == 0, 1.0, span))[same]))
        labels = _level_labels(lags - rate * times, deadband_sec)
    if labels.max() + 1 > times.size / MIN_SUPPORTED_WINDOWS:
        return None
    return labels, rate


def _has_steps(
    times: np.ndarray, lags: np.ndarray, levels: tuple[np.ndarray, float], tolerance_sec: float
) -> bool:
    """Whether two levels each hold ``MIN_SUPPORTED_WINDOWS`` windows and sit over the tolerance apart."""
    labels, rate = levels
    held = np.flatnonzero(np.bincount(labels) >= MIN_SUPPORTED_WINDOWS)
    centres = [float(np.median((lags - rate * times)[labels == k])) for k in held]
    return len(centres) >= 2 and max(centres) - min(centres) > tolerance_sec


def _level_labels(values: np.ndarray, deadband_sec: float) -> np.ndarray:
    """Label ``values`` by level: sorted neighbours more than ``deadband_sec`` apart split."""
    order = np.argsort(values)
    labels = np.empty(values.size, dtype=int)
    labels[order] = np.concatenate([[0], np.cumsum(np.diff(values[order]) > deadband_sec)])
    return labels
