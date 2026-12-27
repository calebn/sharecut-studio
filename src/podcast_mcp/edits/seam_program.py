"""Camera shots, titles and b-roll that a cut took or cut into go back when it is restored."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from podcast_mcp.edits.program_remap import new_shot_ids, shot_on, with_new_overlays
from podcast_mcp.edits.seam_items import ItemLeft, captured_items, items_left_at
from podcast_mcp.models import AnchorBefore, EpisodeProject, Program, Shot

_EPS = 1e-6


def captured_program(
    project: EpisodeProject, before: Program, start: float, end: float
) -> list[AnchorBefore]:
    """The shots and overlays that the cut took away or shortened, as they were *before* it."""
    now = project.timeline.program
    shots = captured_items("shot", before.shots, now.shots, start, end)
    return [
        *captured_items("overlay", before.overlays, now.overlays, start, end),
        # Of a shot that only meets the cut, nothing is in it.
        *(s for s in shots if s.start < end - start - _EPS and (s.end or 0.0) > _EPS),
    ]


@dataclass(frozen=True)
class ProgramLeft:
    """What a cut did to the picture, read before Restore opens it."""

    overlays: Sequence[ItemLeft]
    #: The shots that have a part in the cut: gone with it, or shortened.
    shots: Sequence[AnchorBefore]
    #: The pinned and reviewed shots that end at the cut. What opens there is no part of them.
    ends: frozenset[str]


def program_left_at(
    project: EpisodeProject, anchors: Sequence[AnchorBefore], at: float
) -> ProgramLeft:
    program = project.timeline.program
    cut = [anchor for anchor in anchors if anchor.kind == "shot"]
    known = {anchor.id for anchor in cut}
    pinned_across = any(
        s.source == "pinned" and s.id not in known and s.start < at - _EPS and s.end > at + _EPS
        for s in program.shots
    )
    return ProgramLeft(
        items_left_at("overlay", program.overlays, anchors, at),
        # A pin that somebody put across the cut since has what opens inside it.
        [] if pinned_across else cut,
        frozenset(
            s.id
            for s in program.shots
            if abs(s.end - at) <= _EPS and (s.source == "pinned" or s.reviewed)
        ),
    )


def program_back_home(
    project: EpisodeProject, left: ProgramLeft, at: float, duration: float
) -> None:
    """Put the picture of the cut back, now that its audio is back at ``at``."""
    if left.overlays:
        _overlays_home(project, left.overlays, at)
    if left.shots or left.ends:
        _shots_home(project, left, at, duration)


def _overlays_home(project: EpisodeProject, left: Sequence[ItemLeft], at: float) -> None:
    program = project.timeline.program
    homes = {row.anchor.id: row.home(at) for row in left if row.anchor.overlay is None}
    there = [o.model_copy(update=homes.get(o.id, {})) for o in program.overlays]
    back = [
        row.anchor.overlay.model_copy(update=row.home(at))
        for row in left
        if row.anchor.overlay is not None
        and (row.anchor.overlay.kind == "lower_third" or _has_file(project, row.anchor.overlay.ref))
    ]
    project.timeline.program = with_new_overlays(
        program.model_copy(update={"overlays": there}), back
    )


def _has_file(project: EpisodeProject, source_id: str) -> bool:
    return any(source.id == source_id for source in project.sources)


def _shots_home(project: EpisodeProject, left: ProgramLeft, at: float, duration: float) -> None:
    """Each shot has its part of the cut again.

    A shot that outlived the cut is taken as it is now, so another angle chosen since holds for
    that part too, and if it is gone since, nothing of it comes back.
    """
    program = project.timeline.program
    cameras = {camera.id for camera in project.timeline.cameras}
    ids = new_shot_ids(program.shots)
    shots: list[Shot] = []
    for shot in program.shots:
        if shot.id not in left.ends or shot.end <= at + _EPS:
            shots.append(shot)
            continue
        filler = {"id": next(ids), "source": "auto", "reviewed": False, "reason": None}
        shots.append(shot.model_copy(update={"end": at}))
        shots.append(shot.model_copy(update={**filler, "start": at, "framing": None}))
    now = {shot.id: shot for shot in program.shots}
    for anchor in left.shots:
        known = anchor.shot or now.get(anchor.id or "")
        if known is None:
            continue
        first, last = at + max(anchor.start, 0.0), at + min(anchor.end or 0.0, duration)
        shown = [cam for cam in (known.cam, *known.also) if cam in cameras]
        if shown and last > first + _EPS:
            part = shot_on(known, cameras, shown[0])
            shots = _with_part(shots, part.model_copy(update={"start": first, "end": last}))
    project.timeline.program = program.model_copy(update={"shots": _joined(shots)})


def _with_part(shots: Sequence[Shot], part: Shot) -> list[Shot]:
    """*shots* with *part* in place of what is there."""
    out = [part]
    for shot in shots:
        if shot.end <= part.start + _EPS or shot.start >= part.end - _EPS:
            out.append(shot)
            continue
        if part.start - shot.start > _EPS:
            out.append(shot.model_copy(update={"end": part.start}))
        if shot.end - part.end > _EPS:
            out.append(shot.model_copy(update={"start": part.end}))
    return out


def _joined(parts: Sequence[Shot]) -> list[Shot]:
    """The shots that *parts* make: those of one shot that meet are one, any other gets an id."""
    shots: list[Shot] = []
    ids, used = new_shot_ids(parts), set[str]()
    before = ""
    for part in sorted(parts, key=lambda s: (s.start, s.end)):
        if part.id == before and part.start - shots[-1].end <= _EPS:
            shots[-1] = shots[-1].model_copy(update={"end": part.end})
            continue
        before = part.id
        shots.append(part.model_copy(update={"id": next(ids)}) if before in used else part)
        used.add(before)
    return shots
