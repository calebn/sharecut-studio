"""The live word before and after an instant, found by bisection (#1449)."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from operator import itemgetter

_START = itemgetter(0)
_END = itemgetter(1)


class WordNeighbours:
    """Word spans ``(start, end)`` ordered by end and by start, so the nearest word on either
    side of an instant costs a bisection, not a scan of the transcript."""

    def __init__(self, spans: Sequence[tuple[float, float]]) -> None:
        self._by_end = sorted(spans, key=_END)
        self._by_start = sorted(spans, key=_START)

    def ending_before(self, t: float) -> tuple[float, float] | None:
        """The word that ends last at or before ``t``; the earliest in the transcript on a tie."""
        at = bisect_right(self._by_end, t, key=_END)
        if at == 0:
            return None
        return self._by_end[bisect_left(self._by_end, self._by_end[at - 1][1], key=_END)]

    def starting_after(self, t: float) -> tuple[float, float] | None:
        """The word that starts first at or after ``t``; the earliest in the transcript on a tie."""
        at = bisect_left(self._by_start, t, key=_START)
        return self._by_start[at] if at < len(self._by_start) else None

    def walk_limits(self, start: float, end: float) -> tuple[float, float | None]:
        """Where a voice walk from a word ``[start, end]`` stops: the end of the word before
        it (``0.0`` with none) and the start of the word after it (``None`` with none)."""
        before, after = self.ending_before(start), self.starting_after(end)
        return (0.0 if before is None else before[1]), (None if after is None else after[0])
