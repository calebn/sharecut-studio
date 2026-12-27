"""Where a moment or a stretch of the timeline goes in an edit, or in many edits in a row."""

from __future__ import annotations

import itertools
import math
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Protocol

from podcast_mcp.edits.interval_remap import (
    end_after_insert,
    moved_by_segment,
    remap_interval_for_cut,
    start_after_insert,
)
from podcast_mcp.edits.timeline_moves import CutOut, Moved, Opened, TimelineMove

_EPS = 1e-9
# Moves nearer than this to a stretch are looked at one by one.
_NEAR_SEC = 1e-6

Stretch = tuple[float, float]


class Place(Protocol):
    @property
    def point(self) -> Callable[[float], float]:
        """Where a moment goes."""

    @property
    def span(self) -> Callable[[float, float], Stretch | None]:
        """Where a stretch goes, ``None`` when nothing of it is left."""

    def changes(self, start: float, end: float) -> bool:
        """Whether something else plays between the two now."""


@dataclass(frozen=True)
class Move:
    """What one edit does.

    ``breaks`` are the times, before the edit, where what follows no longer follows, and
    ``replaced`` a stretch that plays something else now.
    """

    point: Callable[[float], float]
    span: Callable[[float, float], Stretch | None]
    breaks: tuple[float, ...]
    replaced: Stretch | None = None

    def changes(self, start: float, end: float) -> bool:
        if (other := self.replaced) and start < other[1] - _EPS and end > other[0] + _EPS:
            return True
        return self.span(start, end) is None or any(
            start + _EPS < at < end - _EPS for at in self.breaks
        )


def opened(at: float, duration: float) -> Move:
    """A gap of ``duration`` opened (or, when negative, closed) at ``at``."""

    def point(time: float) -> float:
        return max(start_after_insert(time, at, duration), 0.0)

    def span(start: float, end: float) -> Stretch | None:
        moved = point(start), end_after_insert(start, end, at, duration)
        return moved if moved[1] > moved[0] + _EPS else None

    return Move(point, span, (at, min(at, at + duration)))


def cut(cut_start: float, cut_end: float) -> Move:
    def point(time: float) -> float:
        moved = remap_interval_for_cut(time, None, cut_start, cut_end)
        return cut_start if moved is None else moved.start

    def span(start: float, end: float) -> Stretch | None:
        moved = remap_interval_for_cut(start, end, cut_start, cut_end)
        return None if moved is None or moved.end is None else (moved.start, moved.end)

    return Move(point, span, (cut_start, cut_end))


def carried(start: float, end: float, insert_at: float) -> Move:
    """``[start, end)`` moved to ``insert_at``, a time on the timeline without it."""
    closed, gap = cut(start, end), opened(insert_at, end - start)

    def point(time: float) -> float:
        return moved_by_segment(time, start, end, insert_at)

    def span(left: float, right: float) -> Stretch | None:
        if left >= start - _EPS and right <= end + _EPS:
            return max(left + insert_at - start, 0.0), right + insert_at - start
        rest = closed.span(left, right)
        return None if rest is None else gap.span(*rest)

    landed = insert_at if insert_at <= start else insert_at + end - start
    return Move(point, span, (start, end, landed))


def longer_part(start: float, end: float, insert_at: float) -> Move:
    """:func:`carried`, but a stretch that lies only partly in it goes, or stays, with its longer part.

    One that a part of it lands in or beside again still holds all it had.
    """
    move, closed = carried(start, end, insert_at), cut(start, end)

    def span(left: float, right: float) -> Stretch | None:
        rest = closed.span(left, right)
        inside = left <= start + _EPS and end <= right + _EPS
        if inside and rest is not None and rest[0] - _EPS <= insert_at <= rest[1] + _EPS:
            return left, right
        first, last = max(left, start), min(right, end)
        lands_in_it = rest is not None and rest[0] < insert_at < rest[1]
        if lands_in_it or last - first <= (right - left) / 2 + _EPS:
            return move.span(left, right)
        return max(first + insert_at - start, 0.0), last + insert_at - start

    return replace(move, span=span)


def replaced(start: float, end: float, new_length: float) -> Move:
    """Something ``new_length`` long put in place of ``[start, end)``."""
    move = opened(end, new_length - (end - start))

    def span(left: float, right: float) -> Stretch | None:
        if left < end - _EPS and abs(right - end) <= _EPS:
            # It ended where the old audio did, so it ends where the new audio does.
            moved = move.point(left), start + new_length
            return moved if moved[1] > moved[0] + _EPS else None
        return move.span(left, right)

    return replace(move, span=span, replaced=(start, end))


@dataclass
class _Zone:
    """Moves close to one another: what lies before ``start`` stays, what lies after ``end`` shifts."""

    start: float
    end: float
    moves: list[Move]
    shifts: list[float]


def _zones(move: TimelineMove) -> list[_Zone]:
    if isinstance(move, CutOut):
        latest_first = sorted((span for span in move.spans if span[1] > span[0]), reverse=True)
        return [_Zone(a, b, [cut(a, b)], [a - b]) for a, b in latest_first]
    if isinstance(move, Opened):
        first = move.at + min(move.duration, 0.0)
        return [_Zone(first, move.at, [opened(move.at, move.duration)], [move.duration])]
    if isinstance(move, Moved):
        length = move.end - move.start
        first, last = min(move.start, move.insert_at), max(move.end, move.insert_at + length)
        return [_Zone(first, last, [carried(move.start, move.end, move.insert_at)], [0.0])]
    longer = move.new_length - (move.end - move.start)
    swap = replaced(move.start, move.end, move.new_length)
    return [_Zone(move.start, move.end, [swap], [longer])]


def _runs(moves: Sequence[TimelineMove]) -> list[list[_Zone]]:
    """The moves in lists whose zones go from the end to the start, all on the clock before them."""
    runs: list[list[_Zone]] = []
    for new in itertools.chain.from_iterable(map(_zones, moves)):
        if not runs:
            runs.append([new])
            continue
        last = runs[-1][-1]
        if new.end <= last.start - _NEAR_SEC:
            runs[-1].append(new)
            continue
        end = max(last.end, new.end - sum(last.shifts))
        if end >= (runs[-1][-2].start if len(runs[-1]) > 1 else math.inf) - _NEAR_SEC:
            runs.append([new])
            continue
        last.start, last.end = min(last.start, new.start), end
        last.moves += new.moves
        last.shifts += new.shifts
    return runs


class _Run:
    """Zones from the end of the timeline to its start.

    Only the moves that a stretch is near to are looked at, so hundreds of cuts take a thousand
    suggestions no time.
    """

    def __init__(self, zones: Sequence[_Zone]) -> None:
        self._zones = zones[::-1]
        self._starts = [zone.start for zone in self._zones]
        self._ends = [zone.end for zone in self._zones]

    def near(self, start: float, end: float) -> tuple[list[Move], list[float]]:
        """The moves near ``[start, end]``, and how far each one before it shifts it, in order."""
        first = bisect_left(self._ends, start - _NEAR_SEC)
        after = bisect_right(self._starts, end + _NEAR_SEC)
        moves = [move for zone in self._zones[first:after][::-1] for move in zone.moves]
        return moves, [shift for zone in self._zones[:first][::-1] for shift in zone.shifts]


class Chain:
    """Edits made one after another, each on the clock that the one before it left."""

    def __init__(self, moves: Sequence[TimelineMove]) -> None:
        self._runs = [_Run(zones) for zones in _runs(moves)]

    def point(self, time: float) -> float:
        for run in self._runs:
            moves, shifts = run.near(time, time)
            for move in moves:
                time = move.point(time)
            for shift in shifts:
                time += shift
        return time

    def span(self, start: float, end: float) -> Stretch | None:
        return self._walked(start, end)[0]

    def changes(self, start: float, end: float) -> bool:
        return self._walked(start, end)[1]

    def _walked(self, start: float, end: float) -> tuple[Stretch | None, bool]:
        changed = False
        for run in self._runs:
            moves, shifts = run.near(start, end)
            for move in moves:
                changed = changed or move.changes(start, end)
                if (moved := move.span(start, end)) is None:
                    return None, True
                start, end = moved
            for shift in shifts:
                start, end = start + shift, end + shift
        return (start, end), changed
