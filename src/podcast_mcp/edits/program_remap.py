from __future__ import annotations

import itertools
import uuid
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Collection, Iterator, Sequence
from dataclasses import dataclass
from typing import TypeVar

from podcast_mcp.edits import interval_remap
from podcast_mcp.edits.overlay_sound_levels import sound_levels_follow
from podcast_mcp.edits.timeline_moves import (
    CutOut,
    Moved,
    Opened,
    Swapped,
    TimelineMove,
    note_moves,
)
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


@dataclass(frozen=True, slots=True)
class _CutIndex:
    cuts_desc: tuple[tuple[float, float], ...]
    cuts_asc: tuple[tuple[float, float], ...]
    starts_asc: tuple[float, ...]
    ends_asc: tuple[float, ...]
    prefix_deltas: tuple[float, ...]
    disjoint: bool


def _build_cut_index(spans: Sequence[tuple[float, float]]) -> _CutIndex | None:
    cuts_desc = tuple(
        sorted(
            ((float(start), float(end)) for start, end in spans if end > start),
            key=lambda span: span[0],
            reverse=True,
        )
    )
    if not cuts_desc:
        return None
    cuts_asc = cuts_desc[::-1]
    disjoint = cuts_asc[0][0] >= 0.0 and all(
        cuts_asc[i][1] <= cuts_asc[i + 1][0] for i in range(len(cuts_asc) - 1)
    )
    if not disjoint:
        return _CutIndex(
            cuts_desc=cuts_desc,
            cuts_asc=(),
            starts_asc=(),
            ends_asc=(),
            prefix_deltas=(),
            disjoint=False,
        )
    starts_asc = tuple(start for start, _ in cuts_asc)
    ends_asc = tuple(end for _, end in cuts_asc)
    prefix_deltas: list[float] = [0.0]
    total = 0.0
    for start, end in cuts_asc:
        total += end - start
        prefix_deltas.append(total)
    return _CutIndex(
        cuts_desc=cuts_desc,
        cuts_asc=cuts_asc,
        starts_asc=starts_asc,
        ends_asc=ends_asc,
        prefix_deltas=tuple(prefix_deltas),
        disjoint=True,
    )


def _remap_span_for_cuts(start: float, end: float, index: _CutIndex) -> tuple[float, float] | None:
    if index.disjoint and start >= 0.0 and end >= start:
        lo = bisect_right(index.ends_asc, start - _EPS)
        hi = bisect_left(index.starts_asc, end + _EPS)
        for idx in range(hi - 1, lo - 1, -1):
            cut_start, cut_end = index.cuts_asc[idx]
            moved = interval_remap.remap_interval_for_cut(start, end, cut_start, cut_end)
            if moved is None or moved.end is None or moved.end <= moved.start + _EPS:
                return None
            start, end = moved.start, moved.end
        if lo > 0:
            shift = index.prefix_deltas[lo]
            start = max(start - shift, 0.0)
            end = end - shift
        if end <= start + _EPS:
            return None
        return start, end

    for cut_start, cut_end in index.cuts_desc:
        if cut_start >= end + _EPS:
            continue
        moved = interval_remap.remap_interval_for_cut(start, end, cut_start, cut_end)
        if moved is None or moved.end is None or moved.end <= moved.start + _EPS:
            return None
        start, end = moved.start, moved.end
    if end <= start + _EPS:
        return None
    return start, end


def _remap_items_for_cuts(items: list[_Timed], index: _CutIndex) -> tuple[list[_Timed], bool]:
    kept: list[_Timed] = []
    changed = False
    for item in items:
        remapped = _remap_span_for_cuts(item.start, item.end, index)
        if remapped is None:
            changed = True
            continue
        new_start, new_end = remapped
        if new_start != item.start or new_end != item.end:
            kept.append(item.model_copy(update={"start": new_start, "end": new_end}))
            changed = True
        else:
            kept.append(item)
    return kept, changed


def _remap_program_for_cuts(program: Program, spans: Sequence[tuple[float, float]]) -> Program:
    if not program.shots and not program.overlays:
        return program
    index = _build_cut_index(spans)
    if index is None:
        return program
    shots, shots_changed = _remap_items_for_cuts(program.shots, index)
    overlays, overlays_changed = _remap_items_for_cuts(program.overlays, index)
    if not shots_changed and not overlays_changed:
        return program
    updates: dict[str, object] = {}
    if shots_changed:
        updates["shots"] = shots
    if overlays_changed:
        updates["overlays"] = overlays
    return program.model_copy(update=updates)


def moved_program(program: Program, move: TimelineMove) -> Program:
    """*program* after one move of the timeline: every edit takes shots and overlays along here."""
    if isinstance(move, CutOut):
        return _remap_program_for_cuts(program, move.spans)
    if isinstance(move, Opened):
        return shift_program_for_insert(program, move.at, move.duration).program
    if isinstance(move, Swapped):
        return remap_program_for_replace(program, move.start, move.end, move.new_length).program
    return _with_part_moved(program, move)


def move_project_program(
    project: EpisodeProject, move: TimelineMove, *, levels: bool = True
) -> None:
    """Note *move* on the project, and take its shots and overlays along.

    The volume of b-roll's own sound goes with it, except with *levels* False, for a caller
    that moves it itself.
    """
    note_moves(project, move)
    if levels:
        sound_levels_follow(project, move)
    program = project.timeline.program
    if program.shots or program.overlays:
        project.timeline.program = moved_program(program, move)


def _overlays_within(program: Program, start: float, end: float) -> tuple[Program, list[Overlay]]:
    """*program* without the overlays in ``[start, end)``, give or take a frame, and those."""
    inside = [
        o
        for o in program.overlays
        if start - _FRAME <= o.start and o.end <= end + _FRAME and o.start < end and start < o.end
    ]
    if not inside:
        return program, []
    rest = [o for o in program.overlays if o not in inside]
    return program.model_copy(update={"overlays": rest}), [
        o.model_copy(update={"start": max(start, o.start), "end": min(end, o.end)}) for o in inside
    ]


def with_new_overlays(program: Program, new: Sequence[Overlay]) -> Program:
    """*program* with the overlays *new* too, in rows of their own where theirs are taken."""
    if not new:
        return program
    there = program.overlays
    # An overlay across the place they land on can have a row of theirs, and a row holds one at
    # a time. They go up together, so that what covers what stays.
    up = 0
    while any(
        o.z == m.z + up and o.start < m.end - _EPS and m.start < o.end - _EPS
        for m in new
        for o in there
    ):
        up += 1
    overlays = list(there)
    for overlay in new:
        # Its id says when it began, so one that was added since can have it.
        ids = {o.id for o in overlays}
        names = (overlay.id if n == 1 else f"{overlay.id}-{n}" for n in itertools.count(1))
        name = next(name for name in names if name not in ids)
        overlays.append(overlay.model_copy(update={"id": name, "z": overlay.z + up}))
    overlays.sort(key=lambda o: (o.z, o.start, o.end, o.id))
    return program.model_copy(update={"overlays": overlays})


def _later(overlay: Overlay, offset: float) -> Overlay:
    start = max(0.0, overlay.start + offset)
    return overlay.model_copy(update={"start": start, "end": overlay.end + offset})


def shot_on(shot: Shot, cameras: Collection[str], stand_in: str) -> Shot:
    """*shot* with only *cameras*: the ones beside those that went, else *stand_in*."""
    also = [cam for cam in shot.also if cam in cameras]
    changes: dict[str, object] = {}
    if shot.cam not in cameras:
        cam, *also = also or [stand_in]
        # Its framing, pin and check were for the picture that went.
        changes = {"cam": cam, "framing": None, "source": "auto", "reviewed": False}
        changes["reason"] = None
    elif also != shot.also and shot.reason == "layout_override" and not also:
        changes["reason"] = "manual_pin"
    return shot.model_copy(update={**changes, "also": also})


def new_shot_ids(shots: Sequence[Shot]) -> Iterator[str]:
    """Ids that none of *shots* has, and that no shot had before.

    Not counted on from the ones there are: after an Undo the next shot would get the id of the
    one that was undone, and a late command would change another shot.
    """
    taken = {shot.id for shot in shots}
    made = (f"shot-{uuid.uuid4().hex[:8]}" for _ in itertools.count())
    return (shot_id for shot_id in made if shot_id not in taken)


@dataclass(frozen=True)
class _TakenShots:
    """The camera shots of a part of the timeline, before it moves."""

    start: float
    end: float
    shots: list[Shot]
    #: Of the shots that the move splits, the ids that have the beginning and the end.
    heads: set[str]
    tails: set[str]


def _shots_within(program: Program, start: float, end: float) -> _TakenShots:
    """The camera shots of ``[start, end)``, cut off at its ends, before a move.

    What a shot has outside stays under its own id, so a part of it gets a new one. The cut of
    the move takes the originals out.
    """
    ids = new_shot_ids(program.shots)
    taken = _TakenShots(start, end, [], set(), set())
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


def _open(shots: list[Shot], start: float, end: float, moved: _TakenShots) -> list[Shot]:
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


def _with_shots(program: Program, taken: _TakenShots, offset: float) -> Program:
    """*program* with what :func:`_shots_within` took, ``offset`` later, in place of what is there."""
    if not program.shots and not taken.shots:
        return program
    moved = [
        s.model_copy(update={"start": max(0.0, s.start + offset), "end": s.end + offset})
        for s in taken.shots
    ]
    there = _open(program.shots, max(0.0, taken.start + offset), taken.end + offset, taken)
    shots = sorted([*there, *moved], key=lambda s: (s.start, s.end))
    shots = _without_slivers(shots, taken.heads, taken.tails)
    return program.model_copy(update={"shots": shots})


def _with_part_moved(program: Program, move: Moved) -> Program:
    offset = move.insert_at - move.start
    program, overlays = _overlays_within(program, move.start, move.end)
    shots = _shots_within(program, move.start, move.end)
    program = remap_program_for_cut(program, move.start, move.end).program
    program = shift_program_for_insert(program, move.insert_at, move.end - move.start).program
    program = with_new_overlays(program, [_later(o, offset) for o in overlays])
    return _with_shots(program, shots, offset)
