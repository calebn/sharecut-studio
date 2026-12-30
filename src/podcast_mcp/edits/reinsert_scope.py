"""Which tracks the Restore of a ripple cut moves."""

from __future__ import annotations

from collections.abc import Mapping

from podcast_mcp.edits.ripple import ripple_track_ids
from podcast_mcp.edits.seam_lanes import SeamLanes
from podcast_mcp.models import AppliedEditRecord, EpisodeProject, ReinsertClips

_TL_EPS = 1e-4


def moved_again(
    project: EpisodeProject,
    record: AppliedEditRecord,
    inverse: ReinsertClips,
    segments: Mapping[str, bool],
) -> list[str]:
    """The tracks that Restore moves: what the cut moved, and segments put beside the talk since."""
    lanes = record.params.get("segment_lanes") or {}
    left = {tid for tid, moved in lanes.items() if not moved}
    own = [*record.track_ids, *(seam.track_id for seam in inverse.tracks)]
    own += [tid for tid, moved in lanes.items() if moved]
    scope = ripple_track_ids(project, own, segments=segments)
    return [tid for tid in scope if tid in own or tid not in left]


def without_segments_across(
    lanes: SeamLanes, inverse: ReinsertClips, time: float, ripple: tuple[str, ...]
) -> tuple[str, ...]:
    """``ripple`` without the inserted segments that someone laid across the seam since.

    They play under the talk now, so they stay where they are, as music does.
    """
    cut = {seam.track_id for seam in inverse.tracks}

    def across(track_id: str) -> bool:
        return any(
            clip.timeline_start < time - _TL_EPS and clip.timeline_end > time + _TL_EPS
            for clip in lanes.overlapping(track_id, time - _TL_EPS, time + _TL_EPS)
        )

    return tuple(t for t in ripple if t in cut or t not in lanes.segments or not across(t))


def without_segments_that_fit(
    lanes: SeamLanes,
    record: AppliedEditRecord,
    inverse: ReinsertClips,
    time: float,
    ripple: tuple[str, ...],
) -> tuple[str, ...]:
    """``ripple`` for a cut by an older build, which left every inserted segment where it was.

    One that the talk makes room for again stays there; one put in since moves with the talk.
    """
    back = time + inverse.duration_sec
    grows = inverse.duration_sec - (inverse.pad.sec if inverse.pad is not None else 0.0)
    own = {*record.track_ids, *lanes.dialogue}
    # The talk once the cut is back: what was removed, then what plays after the seam, later.
    after = [(max(s, time) + grows, e + grows) for s, e in lanes.talk if e > time]
    talk = [(time, back), *after]

    def fits(track_id: str) -> bool:
        return not any(
            start < clip.timeline_end - _TL_EPS and end > clip.timeline_start + _TL_EPS
            for clip in lanes.clips(track_id)
            if clip.timeline_start >= time - _TL_EPS
            for start, end in talk
        )

    return tuple(tid for tid in ripple if tid in own or not fits(tid))
