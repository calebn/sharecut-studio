"""The live word before and after an instant, found by bisection (``edits/word_neighbours.py``, #1449)."""

from __future__ import annotations

import numpy as np
import pytest

from podcast_mcp.edits.session_corridor import (
    PROPOSAL_COLLAR_MARGIN_DB,
    CollarVerdict,
    OriginalCorridor,
)
from podcast_mcp.edits.word_neighbours import WordNeighbours
from podcast_mcp.engines.level_profile import LEVEL_FRAME_SEC

SPANS = [(0.0, 0.5), (0.4, 1.0), (1.0, 1.2), (1.5, 2.0), (1.5, 1.8), (2.5, 3.0)]


def _scan_before(spans: list[tuple[float, float]], t: float) -> tuple[float, float] | None:
    return max((s for s in spans if s[1] <= t), key=lambda s: s[1], default=None)


def _scan_after(spans: list[tuple[float, float]], t: float) -> tuple[float, float] | None:
    return min((s for s in spans if s[0] >= t), key=lambda s: s[0], default=None)


@pytest.mark.parametrize("t", [-1.0, 0.0, 0.45, 0.5, 1.0, 1.1, 1.2, 1.5, 1.9, 2.0, 2.4, 3.0, 9.0])
def test_the_nearest_words_are_those_a_scan_of_all_words_finds(t: float) -> None:
    near = WordNeighbours(SPANS)
    assert near.ending_before(t) == _scan_before(SPANS, t)
    assert near.starting_after(t) == _scan_after(SPANS, t)


def test_a_walk_stops_at_the_word_before_and_after_and_runs_free_with_none() -> None:
    near = WordNeighbours(SPANS)
    assert near.walk_limits(1.5, 1.8) == (1.2, 2.5)
    assert near.walk_limits(0.0, 0.5) == (0.0, 1.0)
    assert near.walk_limits(2.5, 3.0) == (2.0, None)


def _corridor(excess_db: float) -> OriginalCorridor:
    frames = 20
    levels = (np.full(frames, -60.0 + excess_db), np.full(frames, -70.0 + excess_db))
    reach = (np.full(frames, -60.0), np.full(frames, -70.0))
    return OriginalCorridor(0.0, levels, lambda first, last: tuple(r[first:last] for r in reach))


def test_a_proposal_credits_a_collar_only_when_it_is_quiet_by_the_margin() -> None:
    hi = 20 * LEVEL_FRAME_SEC
    for excess, expected in [
        (-2 * PROPOSAL_COLLAR_MARGIN_DB, (CollarVerdict.QUIET, CollarVerdict.QUIET)),
        (-PROPOSAL_COLLAR_MARGIN_DB / 2, (CollarVerdict.ELEVATED, CollarVerdict.QUIET)),
        (PROPOSAL_COLLAR_MARGIN_DB, (CollarVerdict.ELEVATED, CollarVerdict.ELEVATED)),
    ]:
        corridor = _corridor(excess)
        assert (
            corridor.collar(0.0, hi, proposing=True),
            corridor.collar(0.0, hi),
        ) == expected
