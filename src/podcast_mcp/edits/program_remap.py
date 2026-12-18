from __future__ import annotations

from dataclasses import dataclass
from typing import TypeVar

from podcast_mcp.edits import comment_remap
from podcast_mcp.models import EpisodeProject, Overlay, Program, Shot

_EPS = 1e-9

_Timed = TypeVar("_Timed", Shot, Overlay)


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
    items: list[_Timed], where: dict[str, tuple[float, float | None] | None]
) -> tuple[list[_Timed], tuple[str, ...]]:
    kept: list[_Timed] = []
    dropped: list[str] = []
    for item in items:
        place = where[item.id]
        moved = None if place is None else _moved(item, place[0], place[1])
        if moved is None:
            dropped.append(item.id)
        else:
            kept.append(moved)
    return kept, tuple(dropped)


def _rebuilt(program: Program, shots: list[Shot], overlays: list[Overlay]) -> Program:
    return program.model_copy(update={"shots": shots, "overlays": overlays})


def remap_program_for_cut(program: Program, cut_start: float, cut_end: float) -> ProgramRemap:
    def place(item: Shot | Overlay) -> tuple[float, float | None] | None:
        moved = comment_remap.remap_interval_for_cut(item.start, item.end, cut_start, cut_end)
        return None if moved is None else (moved.start, moved.end)

    shots, lost_shots = _remapped(program.shots, {s.id: place(s) for s in program.shots})
    overlays, lost_overlays = _remapped(
        program.overlays, {o.id: place(o) for o in program.overlays}
    )
    return ProgramRemap(_rebuilt(program, shots, overlays), lost_shots, lost_overlays)


def _extends_earlier(shot: Shot, shots: list[Shot], at: float) -> bool:
    return abs(shot.end - at) <= _EPS and any(abs(other.start - at) <= _EPS for other in shots)


def shift_program_for_insert(program: Program, at: float, duration: float) -> ProgramRemap:
    def place(item: Shot | Overlay) -> tuple[float, float | None]:
        start = comment_remap.start_after_insert(item.start, at, duration)
        return start, comment_remap.end_after_insert(item.start, item.end, at, duration)

    shot_places: dict[str, tuple[float, float | None] | None] = {}
    for shot in program.shots:
        start, end = place(shot)
        if duration > 0 and _extends_earlier(shot, program.shots, at):
            end = shot.end + duration
        shot_places[shot.id] = (start, end)
    shots, lost_shots = _remapped(program.shots, shot_places)
    overlays, lost_overlays = _remapped(
        program.overlays, {o.id: place(o) for o in program.overlays}
    )
    return ProgramRemap(_rebuilt(program, shots, overlays), lost_shots, lost_overlays)


def remap_program_for_replace(
    program: Program, from_sec: float, to_sec: float, new_length: float
) -> ProgramRemap:
    def place(item: Shot | Overlay) -> tuple[float, float | None]:
        moved = comment_remap.remap_interval_for_replace(
            item.start, item.end, from_sec, to_sec, new_length
        )
        return moved.start, moved.end

    shots, lost_shots = _remapped(program.shots, {s.id: place(s) for s in program.shots})
    overlays, lost_overlays = _remapped(
        program.overlays, {o.id: place(o) for o in program.overlays}
    )
    return ProgramRemap(_rebuilt(program, shots, overlays), lost_shots, lost_overlays)


def _stored(project: EpisodeProject) -> Program | None:
    program = project.timeline.program
    return program if program.shots or program.overlays else None


def remap_project_program_for_cuts(
    project: EpisodeProject, cuts: list[tuple[float, float]]
) -> None:
    program = _stored(project)
    if program is None:
        return
    for cut_start, cut_end in sorted(cuts, key=lambda r: r[0], reverse=True):
        program = remap_program_for_cut(program, cut_start, cut_end).program
    project.timeline.program = program


def shift_project_program_for_insert(project: EpisodeProject, at: float, duration: float) -> None:
    program = _stored(project)
    if program is not None:
        project.timeline.program = shift_program_for_insert(program, at, duration).program


def remap_project_program_for_replace(
    project: EpisodeProject, from_sec: float, to_sec: float, new_length: float
) -> None:
    program = _stored(project)
    if program is not None:
        project.timeline.program = remap_program_for_replace(
            program, from_sec, to_sec, new_length
        ).program
