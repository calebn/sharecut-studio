"""What the other tracks say near a caption, found without reading the whole episode."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import accumulate


@dataclass(frozen=True)
class OtherTracks:
    """The words, or cues, of every track but one: their sorted starts, and the furthest end so far."""

    starts: tuple[float, ...]
    reach: tuple[float, ...]

    @classmethod
    def beside(cls, track_id: str, spans: Iterable[tuple[str, float, float]]) -> OtherTracks:
        others = sorted((start, end) for track, start, end in spans if track != track_id)
        return cls(
            tuple(start for start, _ in others),
            tuple(accumulate((end for _, end in others), max)),
        )

    def speak_in(self, gap_start: float, gap_end: float) -> bool:
        """Whether one overlaps ``[gap_start, gap_end)``."""
        before = bisect_left(self.starts, gap_end)
        return before > 0 and self.reach[before - 1] > gap_start

    def next_start(self, at: float) -> float:
        """The first start at or after ``at``, or infinity."""
        position = bisect_left(self.starts, at)
        return self.starts[position] if position < len(self.starts) else float("inf")
