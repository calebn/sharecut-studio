from __future__ import annotations

import numpy as np
import pytest

from podcast_mcp.engines import bleed_lag_path as path


def _came_from_every_lag(cost: np.ndarray, hold: int, smallest: int) -> np.ndarray:
    out = np.full_like(cost, np.inf)
    if hold < 0:
        return out
    size = cost.shape[-1]
    for to in range(size):
        change = to - np.arange(size)
        may = (np.abs(change) >= smallest) & (change <= hold)
        if may.any():
            out[..., to] = cost[..., may].min(axis=-1)
    return out


def _every_block(
    fit: np.ndarray, slides: np.ndarray, holds: np.ndarray, smallest: int, step_cost: float
) -> np.ndarray:
    cost = path._slid(fit, slides, 0)
    for b in range(1, fit.shape[0]):
        came = _came_from_every_lag(cost, int(holds[b]), smallest) + step_cost
        cost = np.minimum(cost, came) + path._slid(fit, slides, b)
    return cost.min(axis=-1)


def _case(seed: int, blocks: int, lags: int, rates: int, hold: str, scores: str):
    rng = np.random.default_rng(seed)
    fit = -rng.random((blocks, lags)) * 3
    if scores == "ties":
        fit = np.round(fit)
    fit[rng.random(blocks) < (1.0 if scores == "all-zero" else 0.4)] = 0.0
    holds = {
        "mixed": rng.integers(-1, 2 * lags, blocks),
        "none": np.full(blocks, -1),
        "whole-search": np.full(blocks, 2 * lags),
    }[hold]
    slides = rng.integers(-3, 4, (rates, blocks))
    return fit, slides, holds


CASES = [
    (blocks, lags, rates, hold, scores)
    for blocks, lags, rates in ((1, 12, 5), (40, 12, 9), (90, 25, 17), (33, 4, 1))
    for hold in ("mixed", "none", "whole-search")
    for scores in ("any", "ties", "all-zero")
]


@pytest.mark.parametrize(("blocks", "lags", "rates", "hold", "scores"), CASES)
def test_the_rate_search_finds_what_the_long_way_finds(
    blocks: int, lags: int, rates: int, hold: str, scores: str
) -> None:
    for seed, smallest in enumerate((1, 3, 7)):
        fit, slides, holds = _case(seed, blocks, lags, rates, hold, scores)
        for step_cost in (0.0, 0.7):
            want = _every_block(fit, slides, holds, smallest, step_cost)

            found = path._cheapest(fit, slides, holds, smallest, step_cost)

            assert np.array_equal(found, want)
