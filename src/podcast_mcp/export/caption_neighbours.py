"""What the other tracks and runs say near a caption, found without reading the whole episode."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import accumulate
from typing import Protocol, TypeVar


class _Timed(Protocol):
    @property
    def start(self) -> float: ...
    @property
    def end(self) -> float: ...


_Word = TypeVar("_Word", bound=_Timed)

_TOUCH_SEC = 0.01
"""A word may end this long after the run that cuts it off starts, by a rounding."""


def split_at_pauses(words: list[_Word], longest: float) -> list[list[_Word]]:
    """A run's words, cut where the show has more than *longest* seconds between two of them.

    A pause, or a part of someone else, was put in there.
    """
    parts: list[list[_Word]] = []
    for word in words:
        if not parts or word.start - parts[-1][-1].end > longest:
            parts.append([])
        parts[-1].append(word)
    return parts


def split_where_others_start(words: list[_Word], starts: Sequence[float]) -> list[list[_Word]]:
    """A run's words, cut where another run of its track starts between two of them.

    A run holds the words of one recording. It goes on after a take, or another file of the
    same guest, that plays in the middle of it. ``starts`` are those of all the track's runs,
    sorted.
    """
    parts: list[list[_Word]] = [[]]
    own = bisect_right(starts, words[0].start)
    for word in words:
        last = parts[-1]
        if last:
            after = max(own, bisect_left(starts, last[-1].end - _TOUCH_SEC))
            if after < len(starts) and starts[after] < word.start:
                parts.append([])
        parts[-1].append(word)
    return parts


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
