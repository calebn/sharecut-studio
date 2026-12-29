"""What an edit or a pipeline step took out of the timeline and put into it, kept on the project.

A cut is tried on a copy of the project, which is thrown away when the cut is held back. The
moves are on the project itself, so that a copy starts with them and takes its own along:
only those of the copy that is adopted count.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

from podcast_mcp.edits import interval_remap
from podcast_mcp.models import EpisodeProject

_Span = tuple[float, float]
_Place = Callable[[float, float], _Span | None]
_EPS = 1e-9


@dataclass(frozen=True)
class CutOut:
    """``spans`` taken out, all on the clock before them."""

    spans: tuple[_Span, ...]
    collapse: bool = True
    track_ids: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Opened:
    """A gap of ``duration`` opened (or, when negative, closed) at ``at``."""

    at: float
    duration: float
    track_ids: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Swapped:
    """Something ``new_length`` long put in place of ``[start, end)``."""

    start: float
    end: float
    new_length: float


@dataclass(frozen=True)
class Moved:
    """``[start, end)`` taken to ``insert_at``, a time on the timeline without it."""

    start: float
    end: float
    insert_at: float


TimelineMove = CutOut | Opened | Swapped | Moved


@contextmanager
def watching_moves(project: EpisodeProject) -> Iterator[None]:
    """Note what moves on ``project`` and on the copies made of it, for :func:`take_moves`."""
    before = project._timeline_moves
    project._timeline_moves = ()
    try:
        yield
    finally:
        project._timeline_moves = before


def take_moves(project: EpisodeProject) -> tuple[TimelineMove, ...]:
    """What moved since the watch began or since they were taken last."""
    moves = project._timeline_moves or ()
    if moves:
        project._timeline_moves = ()
    return moves


def note_moves(project: EpisodeProject, *moves: TimelineMove) -> None:
    if project._timeline_moves is not None:
        project._timeline_moves = (*project._timeline_moves, *moves)


def keep_for_history(project: EpisodeProject, moves: Sequence[TimelineMove] | None) -> None:
    """Keep what an edit moved for the step that History records of it; None: nobody knows."""
    kept = project._step_moves
    project._step_moves = None if moves is None or kept is None else (*kept, *moves)


def take_for_history(project: EpisodeProject) -> tuple[TimelineMove, ...] | None:
    """What was kept since the last step in History."""
    kept, project._step_moves = project._step_moves, ()
    return kept


def stored_moves(moves: Sequence[TimelineMove]) -> list[list[Any]]:
    """``moves`` as plain lists for the history file: only what moves a time."""
    rows: list[list[Any]] = []
    for move in moves:
        if isinstance(move, CutOut):
            rows.append(["cut", *(list(span) for span in move.spans)])
        elif isinstance(move, Opened):
            rows.append(["open", move.at, move.duration])
        elif isinstance(move, Swapped):
            rows.append(["swap", move.start, move.end, move.new_length])
        else:
            rows.append(["move", move.start, move.end, move.insert_at])
    return rows


def moves_from_stored(rows: Sequence[Sequence[Any]]) -> tuple[TimelineMove, ...]:
    def move(kind: str, *at: Any) -> TimelineMove:
        if kind == "cut":
            return CutOut(tuple((start, end) for start, end in at))
        return {"open": Opened, "swap": Swapped, "move": Moved}[kind](*at)

    return tuple(move(*row) for row in rows)


def _taken_back(move: TimelineMove) -> list[TimelineMove]:
    if isinstance(move, CutOut):
        return [Opened(start, end - start) for start, end in sorted(move.spans)]
    if isinstance(move, Opened):
        if move.duration < 0:
            return [Opened(move.at + move.duration, -move.duration)]
        return [CutOut(((move.at, move.at + move.duration),))]
    length = move.end - move.start
    if isinstance(move, Swapped):
        return [Swapped(move.start, move.start + move.new_length, length)]
    return [Moved(move.insert_at, move.insert_at + length, move.start)]


def undone(moves: Sequence[TimelineMove]) -> tuple[TimelineMove, ...]:
    """The moves that an Undo of ``moves`` makes."""
    return tuple(back for move in reversed(moves) for back in _taken_back(move))


def _around_cut(start: float, end: float) -> tuple[_Place, _Span]:
    def place(a: float, b: float) -> _Span | None:
        out = interval_remap.remap_interval_for_cut(a, b, start, end)
        return None if out is None else (out.start, out.start if out.end is None else out.end)

    return place, (start, start)


def _around_gap(at: float, duration: float) -> tuple[_Place, _Span]:
    def place(a: float, b: float) -> _Span:
        start = interval_remap.start_after_insert(a, at, duration)
        return start, max(start, interval_remap.end_after_insert(a, b, at, duration))

    return place, (at, at + duration) if duration >= 0 else (at + duration, at + duration)


def _around_swap(move: Swapped) -> tuple[_Place, _Span]:
    def place(a: float, b: float) -> _Span:
        out = interval_remap.remap_interval_for_replace(a, b, move.start, move.end, move.new_length)
        return out.start, out.start if out.end is None else out.end

    return place, (move.start, move.start + move.new_length)


def edited_spans(moves: Sequence[TimelineMove]) -> list[_Span]:
    """Where the timeline is no longer what it was, on the clock after all of ``moves``."""
    spans: list[_Span] = []
    for move in moves:
        if isinstance(move, CutOut):
            steps = [_around_cut(*cut) for cut in sorted(move.spans, reverse=True)]
        elif isinstance(move, Opened):
            steps = [_around_gap(move.at, move.duration)]
        elif isinstance(move, Moved):
            length = move.end - move.start
            steps = [_around_cut(move.start, move.end), _around_gap(move.insert_at, length)]
        else:
            steps = [_around_swap(move)]
        for place, own in steps:
            spans = [*(moved for a, b in spans if (moved := place(a, b)) is not None), own]
    return spans


def _starts_past(starts: Sequence[float], start: float, end: float, length: float) -> list[float]:
    """``starts`` after ``[start, end)`` became ``length`` long. Those inside it keep their spacing."""
    shift = length - (end - start)
    first = min((at for at in starts if start + _EPS < at < end - _EPS), default=start)
    #: Those inside stay before the ones that were after them.
    latest = min((at + shift for at in starts if at >= end - _EPS), default=math.inf)

    def now(at: float) -> float:
        if at <= start + _EPS:
            return at
        return at + shift if at >= end - _EPS else min(at + start - first, latest)

    return [now(at) for at in starts]


def starts_after(starts: Sequence[float], moves: Sequence[TimelineMove]) -> list[float]:
    """Where clips that were put at ``starts`` before ``moves`` belong after them, as one group."""
    now = list(starts)
    for move in moves:
        if isinstance(move, CutOut):
            for start, end in sorted(move.spans, reverse=True):
                now = _starts_past(now, start, end, 0.0)
        elif isinstance(move, Swapped):
            now = _starts_past(now, move.start, move.end, move.new_length)
        elif isinstance(move, Moved):
            now = [
                interval_remap.moved_by_segment(at, move.start, move.end, move.insert_at)
                for at in now
            ]
        elif move.duration < 0:
            now = _starts_past(now, move.at + move.duration, move.at, 0.0)
        else:
            now = [interval_remap.start_after_insert(at, move.at, move.duration) for at in now]
    # Rounding can put one a hair before 0, and such a start can't be saved.
    return [max(0.0, at) for at in now]


def time_after(at: float, moves: Sequence[TimelineMove]) -> float:
    """Where a time went with ``moves``, as a chapter does. One that was cut is at the cut."""
    for move in moves:
        if isinstance(move, CutOut):
            for start, end in sorted(move.spans, reverse=True):
                moved = interval_remap.remap_interval_for_cut(at, None, start, end)
                at = start if moved is None else moved.start
        elif isinstance(move, Swapped):
            at = interval_remap.remap_interval_for_replace(
                at, None, move.start, move.end, move.new_length
            ).start
        elif isinstance(move, Moved):
            at = interval_remap.moved_by_segment(at, move.start, move.end, move.insert_at)
        else:
            at = interval_remap.start_after_insert(at, move.at, move.duration)
    return at


def is_taken_out(at: float, moves: Sequence[TimelineMove]) -> bool:
    """Whether what plays at a time is cut or replaced on the way of ``moves``."""
    for move in moves:
        if isinstance(move, CutOut):
            gone = move.spans
        elif isinstance(move, Swapped):
            gone = ((move.start, move.end),)
        elif isinstance(move, Opened) and move.duration < 0:
            gone = ((move.at + move.duration, move.at),)
        else:
            gone = ()
        if any(start - _EPS <= at < end - _EPS for start, end in gone):
            return True
        at = time_after(at, [move])
    return False


def ranges_after(ranges: Sequence[_Span], moves: Sequence[TimelineMove]) -> list[_Span]:
    """What is left of *ranges* with *moves*, in order: a part that something was put into or that
    was moved away is on its own then."""
    for move in moves:
        pieces = [
            piece
            for start, end in ranges
            for piece in pairwise([start, *(at for at in _edges_of(move) if start < at < end), end])
        ]
        placed: list[_Span] = []
        for start, end in pieces:
            quarter = (end - start) / 4
            first, last = (time_after(at, [move]) for at in (start + quarter, end - quarter))
            if last - first > quarter:  # not cut
                placed.append((first - quarter, last + quarter))
        ranges = _joined(placed)
    return list(ranges)


def _edges_of(move: TimelineMove) -> list[float]:
    """Where *move* can tear a range apart, on the clock before it."""
    if isinstance(move, CutOut):
        return sorted(at for span in move.spans for at in span)
    if isinstance(move, Opened):
        return sorted({move.at, move.at + min(0.0, move.duration)})
    if isinstance(move, Swapped):
        return [move.start, move.end]
    to = move.insert_at + (move.end - move.start if move.insert_at > move.start else 0.0)
    return sorted({move.start, move.end, to})


def _joined(ranges: Sequence[_Span]) -> list[_Span]:
    out: list[_Span] = []
    for start, end in sorted(ranges):
        if out and start <= out[-1][1] + 1e-6:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def span_after(start: float, end: float, moves: Sequence[TimelineMove]) -> _Span | None:
    """Where ``[start, end)`` went with ``moves``; None when it was taken out or torn apart."""
    for move in moves:
        if isinstance(move, CutOut):
            for cut_start, cut_end in sorted(move.spans, reverse=True):
                left = interval_remap.remap_interval_for_cut(start, end, cut_start, cut_end)
                if left is None or left.end is None:
                    return None
                start, end = left.start, left.end
        elif isinstance(move, Swapped):
            swapped = interval_remap.remap_interval_for_replace(
                start, end, move.start, move.end, move.new_length
            )
            if swapped.end is None:
                return None
            start, end = swapped.start, swapped.end
        elif isinstance(move, Moved):
            inside = move.start - _EPS <= start and end <= move.end + _EPS
            if not inside and start < move.end - _EPS and move.start + _EPS < end:
                return None
            # An end is the last moment before it, not what comes after it.
            start, last = (
                interval_remap.moved_by_segment(at, move.start, move.end, move.insert_at)
                for at in (start, max(start, end - 3 * _EPS))
            )
            end = last + 3 * _EPS
        else:
            start, end = (
                interval_remap.start_after_insert(start, move.at, move.duration),
                interval_remap.end_after_insert(start, end, move.at, move.duration),
            )
            if end <= start + _EPS:
                return None
    return start, end
