"""What an edit or a pipeline step took out of the timeline and put into it, kept on the project.

A cut is tried on a copy of the project, which is thrown away when the cut is held back. The
moves are on the project itself, so that a copy starts with them and takes its own along:
only those of the copy that is adopted count.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass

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


TimelineMove = CutOut | Opened | Swapped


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
        else:
            steps = [_around_swap(move)]
        for place, own in steps:
            spans = [*(moved for a, b in spans if (moved := place(a, b)) is not None), own]
    return spans
