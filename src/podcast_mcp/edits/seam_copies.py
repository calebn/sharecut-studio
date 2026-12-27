"""Which place a cut goes back to when the part around it was copied, as for a teaser."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from podcast_mcp.edits.seam_lanes import SeamLanes, SeamPlace
from podcast_mcp.models import AppliedEditRecord, ReinsertClips

_MEET_EPS = 1e-4
#: How near to where History says the cut is now its seam is.
_NEAR = 0.01


@dataclass(frozen=True)
class SeamConflict:
    code: str
    message: str
    track_id: str | None = None
    blocked_by: tuple[str, ...] = ()


def seam_among_copies(
    record: AppliedEditRecord,
    inverse: ReinsertClips,
    lanes: SeamLanes,
    places: Sequence[SeamPlace],
) -> float | SeamConflict:
    """The one of *places* where the cut was made: a teaser has a copy of the seam too."""
    now = lanes.history.seam(record)
    nearest = {_nearest(places, at) for at in now}
    near = [time for time in nearest if is_near(time, now, inverse)]
    if len(near) == 1:
        return near[0]
    if not lanes.cut_elsewhere(inverse):
        originals = [place.time for place in places if place.original]
        if len(originals) == 1 and not lanes.side_cut(record.id, inverse):
            return originals[0]
        if not originals and len(places) == 1:
            here = places[0].time
            unmoved = not now and record.timeline_start is not None
            if lanes.still_plays(inverse) or (
                unmoved and abs(here - (record.timeline_start or 0.0)) <= _MEET_EPS
            ):
                return here
        if (gone := side_gone(record, inverse, lanes)) is not None:
            return gone
    return SeamConflict(
        "seam_copied",
        "This part plays more than once now, and not where the cut was made. Use History Undo.",
    )


def _nearest(places: Sequence[SeamPlace], at: float) -> float:
    return min((place.time for place in places), key=lambda time: abs(time - at))


def is_near(time: float, now: Sequence[float], inverse: ReinsertClips) -> bool:
    pad = inverse.pad.sec if inverse.pad is not None else 0.0
    return any(abs(time - at) <= _NEAR + pad for at in now)


def side_gone(
    record: AppliedEditRecord, inverse: ReinsertClips, lanes: SeamLanes
) -> SeamConflict | None:
    """The edits that took what was beside the cut, if any did."""
    for seam in inverse.tracks:
        for edge in (seam.pre, seam.post):
            if edge is not None and (found := lanes.blockers(record.id, seam.track_id, edge)):
                return seam_gone(seam.track_id, found)
    return None


def seam_gone(track_id: str, blockers: tuple[str, ...]) -> SeamConflict:
    how = f"Restore {', '.join(blockers)} first." if blockers else "Use History Undo."
    return SeamConflict(
        "seam_gone",
        f"Later edits changed the audio next to this cut on {track_id}. {how}",
        track_id,
        blockers,
    )
