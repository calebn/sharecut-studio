from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import pytest

from podcast_mcp.engines.bleed_lag_segments import (
    CONFIDENCE_NATS,
    Run,
    _Evidence,
    _keep_steps,
    _partitions,
)
from podcast_mcp.engines.envelope_lag import MIN_CORRELATION

SIZE = 9
SMALLEST = 2


def _reference_best(evidence: _Evidence, a, b, smallest: int):
    fit = np.atleast_2d(evidence.fit[b] - evidence.fit[a])
    voiced = np.atleast_2d(evidence.voiced[b] - evidence.voiced[a])
    weight = np.atleast_2d(evidence.weight[b] - evidence.weight[a])
    rows, offsets = np.arange(fit.shape[0]), np.arange(fit.shape[1])
    best = np.argmin(fit, axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        combined = np.nan_to_num(np.sqrt(-np.expm1(2 * fit[rows, best] / weight[rows, best])))
    valid = (combined >= MIN_CORRELATION) & (best > 0) & (best < offsets.size - 1)
    ok = np.flatnonzero(valid)
    far = np.abs(offsets - best[ok, None]) >= smallest
    margin = np.where(far, voiced[ok] - voiced[ok, best[ok]][:, None], np.inf).min(axis=1)
    valid[ok] = margin >= CONFIDENCE_NATS
    if np.ndim(a) == 0 and np.ndim(b) == 0:
        return best[0], valid[0]
    return best, valid


def _reference_partitions(
    evidence: _Evidence, largest: np.ndarray, smallest: int, penalties: Sequence[float]
) -> list[list[Run] | None]:
    count, size = evidence.count, evidence.fit.shape[1]
    lags = np.arange(size)
    offsets = np.abs(np.subtract.outer(lags, lags))
    shape = (len(penalties), count + 1, size)
    entry = np.full(shape, np.inf)
    start = np.zeros(shape, dtype=int)
    came = np.zeros(shape, dtype=int)
    totals = np.full((len(penalties), size), np.inf)
    entry[:, 0] = 0.0
    for end in range(1, count + 1):
        starts = np.arange(end)
        best, valid = _reference_best(evidence, starts, end, smallest)
        rows, at = starts[valid], best[valid]
        span = np.full((end, size), np.inf)
        span[rows, at] = evidence.fit[end, at] - evidence.fit[rows, at]
        allowed = (offsets > 0) & (offsets <= largest[end]) if end < count else None
        for c, penalty in enumerate(penalties):
            options = entry[c, :end] + span
            start[c, end] = np.argmin(options, axis=0)
            totals[c] = options[start[c, end], lags] + penalty
            if allowed is not None:
                stepped = np.where(allowed, totals[c][None, :], np.inf)
                came[c, end] = np.argmin(stepped, axis=1)
                entry[c, end] = stepped[lags, came[c, end]]
    partitions: list[list[Run] | None] = []
    for c, total in enumerate(totals):
        end, lag = count, int(np.argmin(total))
        if not np.isfinite(total[lag]):
            partitions.append(None)
            continue
        runs: list[Run] = []
        while end > 0:
            first = int(start[c, end, lag])
            runs.append((first, end, lag))
            end, lag = first, int(came[c, first, lag])
        partitions.append(runs[::-1])
    return partitions


def _reference_keep_steps(
    runs: list[Run],
    evidence: _Evidence,
    largest: np.ndarray,
    smallest: int,
    step_cost: float,
) -> list[Run] | None:
    bounds = np.array([a for a, _b, _k in runs] + [runs[-1][1]])
    m = len(runs)
    lag = np.full((m + 1, m + 1), -1, dtype=int)
    cost = np.full((m + 1, m + 1), np.inf)
    for i in range(m):
        best, valid = _reference_best(evidence, bounds[i], bounds[i + 1 :], smallest)
        fit = evidence.fit[bounds[i + 1 :]] - evidence.fit[bounds[i]]
        for row in np.flatnonzero(valid):
            lag[i, i + 1 + row] = best[row]
            cost[i, i + 1 + row] = fit[row, best[row]]
    best_cost = np.full((m + 1, m + 1), np.inf)
    came = np.full((m + 1, m + 1), -1, dtype=int)
    best_cost[1:, 0] = cost[0, 1:] + step_cost
    for j in range(2, m + 1):
        for i in range(1, j):
            if not np.isfinite(cost[i, j]):
                continue
            step = np.abs(lag[:i, i] - lag[i, j])
            ok = np.isfinite(best_cost[i, :i]) & (step >= smallest) & (step <= largest[bounds[i]])
            if ok.any():
                options = np.where(ok, best_cost[i, :i], np.inf)
                came[j, i] = int(np.argmin(options))
                best_cost[j, i] = options[came[j, i]] + cost[i, j] + step_cost
    i = int(np.argmin(best_cost[m]))
    if not np.isfinite(best_cost[m, i]):
        return None
    kept: list[Run] = []
    j = m
    while True:
        kept.append((int(bounds[i]), int(bounds[j]), int(lag[i, j])))
        if i == 0:
            return kept[::-1]
        i, j = int(came[j, i]), i


def _sums(rng: np.random.Generator, count: int, shape: str) -> np.ndarray:
    blocks = np.zeros((count, 2, SIZE, 7))
    blocks[..., 0] = blocks[..., 3] = blocks[..., 4] = blocks[..., 6] = 100
    if shape == "silent":
        return blocks
    peaks = rng.integers(1, SIZE - 1, size=1 + count // 6)
    peak = peaks[np.sort(rng.integers(0, peaks.size, size=count))]
    if shape == "ties":
        blocks[np.arange(count), :, peak, 5] = 50
        blocks[:, :, 2, 5] = blocks[:, :, 6, 5] = 50
        return blocks
    blocks[..., 5] = rng.normal(0, 4, size=(count, 2, SIZE))
    blocks[np.arange(count), :, peak, 5] += rng.uniform(20, 85, size=(count, 1))
    return blocks


@pytest.mark.parametrize("shape", ["noisy", "ties", "silent"])
@pytest.mark.parametrize("count", [1, 2, 7, 40])
@pytest.mark.parametrize("hold", [-1, 2, SIZE])
def test_partitions_and_kept_steps_match_the_dense_search(shape, count, hold) -> None:
    penalties = (0.0, 0.5, 2.0, 16.0)
    for seed in range(4):
        rng = np.random.default_rng([seed, count])
        evidence = _Evidence.of(_sums(rng, count, shape))
        largest = np.full(count, float(hold))
        if hold == SIZE:
            largest = rng.integers(0, SIZE, size=count).astype(float)
        found = _partitions(evidence, largest, SMALLEST, penalties)
        assert found == _reference_partitions(evidence, largest, SMALLEST, penalties)
        every_block = [(b, b + 1, 0) for b in range(count)]
        for cost, runs in zip(
            penalties * 2, [*found, *[every_block] * len(penalties)], strict=True
        ):
            if runs is None:
                continue
            assert _keep_steps(runs, evidence, largest, SMALLEST, cost) == _reference_keep_steps(
                runs, evidence, largest, SMALLEST, cost
            )
