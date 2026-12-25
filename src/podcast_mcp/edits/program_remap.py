from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TypeVar

from podcast_mcp.edits import interval_remap
from podcast_mcp.models import EpisodeProject, Overlay, Program, Shot

_EPS = 1e-9
_FRAME = 0.02

_Timed = TypeVar("_Timed", Shot, Overlay)
_Place = tuple[float, float | None] | None
_Span = tuple[float, float]

_edited: ContextVar[list[_Span] | None] = ContextVar("program_edited_spans", default=None)


@contextmanager
def collecting_edited_spans() -> Iterator[list[_Span]]:
    spans: list[_Span] = []
    token = _edited.set(spans)
    try:
        yield spans
    finally:
        _edited.reset(token)


def _note(move: Callable[[float, float], _Span | None], span: _Span) -> None:
    spans = _edited.get()
    if spans is None:
        return
    moved = [m for a, b in spans if (m := move(a, b)) is not None]
    spans[:] = [*moved, span]


def _note_cut(cut_start: float, cut_end: float) -> None:
    def move(a: float, b: float) -> _Span | None:
        out = interval_remap.remap_interval_for_cut(a, b, cut_start, cut_end)
        return None if out is None else (out.start, out.start if out.end is None else out.end)

    _note(move, (cut_start, cut_start))


def _note_insert(at: float, duration: float) -> None:
    def move(a: float, b: float) -> _Span:
        start = interval_remap.start_after_insert(a, at, duration)
        return start, max(start, interval_remap.end_after_insert(a, b, at, duration))

    _note(move, (at, at + duration) if duration >= 0 else (at + duration, at + duration))


def _note_replace(from_sec: float, to_sec: float, new_length: float) -> None:
    def move(a: float, b: float) -> _Span:
        out = interval_remap.remap_interval_for_replace(a, b, from_sec, to_sec, new_length)
        return out.start, out.start if out.end is None else out.end

    _note(move, (from_sec, from_sec + new_length))


@dataclass(frozen=True)
class ProgramRemap:
    program: Program
    dropped_shots: tuple[str, ...] = ()
    dropped_overlays: tuple[str, ...] = ()


def _moved(item: _Timed, start: float, end: float | None) -> _Timed | None:
    if end is None or end <= start + _EPS:
        return None
    return item.model_copy(update={"start": start, "end": end})


def _remapped(
    items: list[_Timed], place: Callable[[_Timed], _Place]
) -> tuple[list[_Timed], tuple[str, ...]]:
    kept: list[_Timed] = []
    dropped: list[str] = []
    for item in items:
        where = place(item)
        moved = None if where is None else _moved(item, where[0], where[1])
        if moved is None:
            dropped.append(item.id)
        else:
            kept.append(moved)
    return kept, tuple(dropped)


def _apply(
    program: Program,
    place: Callable[[Shot | Overlay], _Place],
    shot_place: Callable[[Shot], _Place] | None = None,
) -> ProgramRemap:
    shots, lost_shots = _remapped(program.shots, shot_place or place)
    overlays, lost_overlays = _remapped(program.overlays, place)
    rebuilt = program.model_copy(update={"shots": shots, "overlays": overlays})
    return ProgramRemap(rebuilt, lost_shots, lost_overlays)


def remap_program_for_cut(program: Program, cut_start: float, cut_end: float) -> ProgramRemap:
    def place(item: Shot | Overlay) -> _Place:
        moved = interval_remap.remap_interval_for_cut(item.start, item.end, cut_start, cut_end)
        return None if moved is None else (moved.start, moved.end)

    return _apply(program, place)


def _extends_earlier(shot: Shot, shots: list[Shot], at: float) -> bool:
    return abs(shot.end - at) <= _EPS and any(abs(other.start - at) <= _EPS for other in shots)


def shift_program_for_insert(program: Program, at: float, duration: float) -> ProgramRemap:
    def shifted(item: Shot | Overlay) -> tuple[float, float | None]:
        start = interval_remap.start_after_insert(item.start, at, duration)
        return start, interval_remap.end_after_insert(item.start, item.end, at, duration)

    def shot_place(shot: Shot) -> _Place:
        start, end = shifted(shot)
        if duration > 0 and _extends_earlier(shot, program.shots, at):
            end = shot.end + duration
        return start, end

    return _apply(program, shifted, shot_place)


def remap_program_for_replace(
    program: Program, from_sec: float, to_sec: float, new_length: float
) -> ProgramRemap:
    def place(item: Shot | Overlay) -> _Place:
        moved = interval_remap.remap_interval_for_replace(
            item.start, item.end, from_sec, to_sec, new_length
        )
        return moved.start, moved.end

    return _apply(program, place)


def _stored(project: EpisodeProject) -> Program | None:
    program = project.timeline.program
    return program if program.shots or program.overlays else None


def remap_project_program_for_cuts(
    project: EpisodeProject, cuts: list[tuple[float, float]]
) -> None:
    ordered = sorted(cuts, key=lambda r: r[0], reverse=True)
    for cut_start, cut_end in ordered:
        _note_cut(cut_start, cut_end)
    program = _stored(project)
    if program is None:
        return
    for cut_start, cut_end in ordered:
        program = remap_program_for_cut(program, cut_start, cut_end).program
    project.timeline.program = program


def shift_project_program_for_insert(project: EpisodeProject, at: float, duration: float) -> None:
    _note_insert(at, duration)
    program = _stored(project)
    if program is not None:
        project.timeline.program = shift_program_for_insert(program, at, duration).program


def remap_project_program_for_replace(
    project: EpisodeProject, from_sec: float, to_sec: float, new_length: float
) -> None:
    _note_replace(from_sec, to_sec, new_length)
    program = _stored(project)
    if program is not None:
        project.timeline.program = remap_program_for_replace(
            program, from_sec, to_sec, new_length
        ).program


def take_overlays_within(project: EpisodeProject, start: float, end: float) -> list[Overlay]:
    """Take out the overlays that lie in ``[start, end)``, give or take a frame, before a move."""
    program = project.timeline.program
    inside = [
        o
        for o in program.overlays
        if start - _FRAME <= o.start and o.end <= end + _FRAME and o.start < end and start < o.end
    ]
    if inside:
        rest = [o for o in program.overlays if o not in inside]
        project.timeline.program = program.model_copy(update={"overlays": rest})
    return [
        o.model_copy(update={"start": max(start, o.start), "end": min(end, o.end)}) for o in inside
    ]


def put_overlays_back(project: EpisodeProject, taken: list[Overlay], offset: float) -> None:
    """Add what :func:`take_overlays_within` took, ``offset`` later."""
    if not taken:
        return
    program = project.timeline.program
    there = program.overlays
    moved = [
        o.model_copy(update={"start": max(0.0, o.start + offset), "end": o.end + offset})
        for o in taken
    ]
    # An overlay across the place they land on can have a row of theirs, and a row holds one at
    # a time. They go up together, so that what covers what stays.
    up = 0
    while any(
        o.z == m.z + up and o.start < m.end - _EPS and m.start < o.end - _EPS
        for m in moved
        for o in there
    ):
        up += 1
    overlays = [*there, *(m.model_copy(update={"z": m.z + up}) for m in moved)]
    overlays.sort(key=lambda o: (o.z, o.start, o.end, o.id))
    project.timeline.program = program.model_copy(update={"overlays": overlays})
