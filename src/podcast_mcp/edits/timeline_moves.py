"""What an edit or a pipeline step took out of the timeline and put into it, kept on the project.

A cut is tried on a copy of the project, which is thrown away when the cut is held back. The
moves are on the project itself, so that a copy starts with them and takes its own along:
only those of the copy that is adopted count.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from podcast_mcp.edits import interval_remap
from podcast_mcp.models import EpisodeProject

_Span = tuple[float, float]
_Place = Callable[[float, float], _Span | None]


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
