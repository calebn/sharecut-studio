from __future__ import annotations

import itertools
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import TypeVar

from podcast_mcp.edits import interval_remap
from podcast_mcp.models import EpisodeProject, Overlay, Program, Shot

_EPS = 1e-9
_FRAME = 0.02
#: The lead-in of a shot (``DirectorParams.lead_in_sec``) and a frame.
_SLIVER = 0.17

_Timed = TypeVar("_Timed", Shot, Overlay)
_Place = tuple[float, float | None] | None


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


def new_shot_ids(shots: Sequence[Shot]) -> Iterator[str]:
    """Ids that none of *shots* has, and that no shot had before.

    Not counted on from the ones there are: after an Undo the next shot would get the id of the
    one that was undone, and a late command would change another shot.
    """
    taken = {shot.id for shot in shots}
    made = (f"shot-{uuid.uuid4().hex[:8]}" for _ in itertools.count())
    return (shot_id for shot_id in made if shot_id not in taken)


@dataclass(frozen=True)
class TakenShots:
    """The camera shots of a part of the timeline, before it moves."""

    start: float
    end: float
    shots: list[Shot]
    #: Of the shots that the move splits, the ids that have the beginning and the end.
    heads: set[str]
    tails: set[str]


def take_shots_within(project: EpisodeProject, start: float, end: float) -> TakenShots:
    """The camera shots of ``[start, end)``, cut off at its ends, before a move.

    What a shot has outside stays under its own id, so a part of it gets a new one. The cut of
    the move takes the originals out.
    """
    program = project.timeline.program
    ids = new_shot_ids(program.shots)
    taken = TakenShots(start, end, [], set(), set())
    for shot in program.shots:
        first, last = max(start, shot.start), min(end, shot.end)
        if last <= first + _EPS:
            continue
        begins, ends = first - shot.start <= _EPS, shot.end - last <= _EPS
        part = shot.model_copy(update={"start": first, "end": last})
        if not (begins and ends):
            part = part.model_copy(update={"id": next(ids)})
        if begins and not ends:
            taken.heads.add(part.id)
            taken.tails.add(shot.id)
        elif ends and not begins:
            taken.tails.add(part.id)
            taken.heads.add(shot.id)
        taken.shots.append(part)
    return taken


def _open(shots: list[Shot], start: float, end: float, moved: TakenShots) -> list[Shot]:
    """*shots* with nothing in ``[start, end)``; one across it becomes two."""
    ids = new_shot_ids([*shots, *moved.shots])
    out = []
    for shot in shots:
        if shot.end <= start + _EPS or shot.start >= end - _EPS:
            out.append(shot)
            continue
        before, after = start - shot.start > _EPS, shot.end - end > _EPS
        if before:
            out.append(shot.model_copy(update={"end": start}))
        if after:
            tail = shot.model_copy(update={"start": end, "id": next(ids) if before else shot.id})
            out.append(tail)
            moved.tails.add(tail.id)
        # The insert of the move stretches a shot that ends at its place; it is whole again here.
        if before and after:
            moved.heads.add(shot.id)
    return out


def _without_slivers(shots: list[Shot], heads: set[str], tails: set[str]) -> list[Shot]:
    """*shots* where the bit that a split left of one belongs to the shot beside it.

    A move goes by the words, and a shot begins a little before its speaker's first one.
    """
    out: list[Shot] = []
    early: float | None = None
    for index, shot in enumerate(shots):
        if early is not None:
            shot = shot.model_copy(update={"start": early})
            early = None
        follows = index + 1 < len(shots) and shots[index + 1].start - shot.end <= _EPS
        if shot.end - shot.start > _SLIVER:
            out.append(shot)
        elif shot.id in heads and out and shot.start - out[-1].end <= _EPS:
            out[-1] = out[-1].model_copy(update={"end": shot.end})
        elif shot.id in tails and follows:
            early = shot.start
        else:
            out.append(shot)
    return out


def put_shots_back(project: EpisodeProject, taken: TakenShots, offset: float) -> None:
    """Add what :func:`take_shots_within` took, ``offset`` later, in place of what is there."""
    program = project.timeline.program
    if not program.shots and not taken.shots:
        return
    moved = [
        s.model_copy(update={"start": max(0.0, s.start + offset), "end": s.end + offset})
        for s in taken.shots
    ]
    there = _open(program.shots, max(0.0, taken.start + offset), taken.end + offset, taken)
    shots = sorted([*there, *moved], key=lambda s: (s.start, s.end))
    shots = _without_slivers(shots, taken.heads, taken.tails)
    project.timeline.program = program.model_copy(update={"shots": shots})
