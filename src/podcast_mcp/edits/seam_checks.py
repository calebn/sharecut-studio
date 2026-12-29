"""What stands in the way of a Restore once the cut's seam is known."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

from podcast_mcp.edits.seam_copies import SeamConflict
from podcast_mcp.edits.seam_lanes import SeamLanes
from podcast_mcp.models import AppliedEditRecord, Clip, ReinsertClips

_TL_EPS = 1e-4


def out_of_step(lane: str, behind: float) -> SeamConflict:
    """A conflict for a bed that stayed put when time opened or closed under the talk alone."""
    way = "later" if behind > 0 else "earlier"
    return SeamConflict(
        "seam_misaligned",
        f"The talk has moved against track {lane} since this cut. Move that track's clips "
        f"{abs(behind):.2f} s {way}, restore the cut and move them back, or use History Undo.",
        lane,
    )


def silent_beside(
    clips_before: Mapping[str, Sequence[Clip]], lanes: Collection[str], start: float, end: float
) -> dict[str, list[str | None]]:
    """The clips nearest the cut on each of ``lanes`` that played nothing in it, before and after."""
    found: dict[str, list[str | None]] = {}
    for lane in lanes:
        clips = clips_before.get(lane, ())
        earlier = [clip for clip in clips if clip.timeline_end <= start + _TL_EPS]
        later = [clip for clip in clips if clip.timeline_start >= end - _TL_EPS]
        if clips and len(earlier) + len(later) == len(clips):
            found[lane] = [
                max(earlier, key=lambda clip: clip.timeline_end).id if earlier else None,
                min(later, key=lambda clip: clip.timeline_start).id if later else None,
            ]
    return found


def check_step(
    lanes: SeamLanes, record: AppliedEditRecord, time: float, beds: Sequence[str]
) -> SeamConflict | None:
    """A conflict where a clip of a bed that was silent in the cut is on the other side of it now."""
    for lane in beds:
        before, after = record.params.get("silent_beside", {}).get(lane, (None, None))
        if not lanes.segments.get(lane) and any(
            (clip.id == before and clip.timeline_end > time + _TL_EPS)
            or (clip.id == after and clip.timeline_start < time - _TL_EPS)
            for clip in lanes.clips(lane)
            if clip.id not in lanes.with_picture
        ):
            return SeamConflict(
                "seam_misaligned",
                f"Track {lane} and the talk have moved against each other since this cut, so restoring "
                "it would put that track out of step. Move that track's clips back in step with "
                "the talk first, or use History Undo.",
                lane,
            )
    return None


def check_music(
    lanes: SeamLanes,
    inverse: ReinsertClips,
    time: float,
    beds: Sequence[str],
) -> SeamConflict | None:
    """A conflict where a bed that the cut found silent plays now, as Restore would tear it."""
    met = {seam.track_id for seam in inverse.tracks if seam.pre or seam.post}
    for lane in beds:
        if lane in met:
            continue
        for clip in lanes.overlapping(lane, time - _TL_EPS, time + _TL_EPS):
            across = clip.timeline_start < time - _TL_EPS and clip.timeline_end > time + _TL_EPS
            if across and clip.id not in lanes.with_picture:
                return SeamConflict(
                    "seam_misaligned",
                    f"Track {lane} now plays across this cut, so restoring it would tear that apart. "
                    "Move it away first, or use History Undo.",
                    lane,
                )
    return None


def check_pad(
    lanes: SeamLanes, inverse: ReinsertClips, seam_time: float, ripple: Sequence[str]
) -> SeamConflict | None:
    pad = inverse.pad
    if pad is None:
        return None
    start = seam_time + pad.offset_from_seam
    end = start + pad.sec
    found: set[str] = set()
    for tid in ripple:
        for clip in lanes.overlapping(tid, start, end):
            overlap = min(clip.timeline_end, end) - max(clip.timeline_start, start)
            if overlap <= _TL_EPS:
                continue
            inside = clip.timeline_start >= start - _TL_EPS and clip.timeline_end <= end + _TL_EPS
            if clip.id not in pad.clip_ids or not inside:
                return SeamConflict(
                    "pad_changed", "The gap this cut left was edited. Use History Undo.", tid
                )
            found.add(clip.id)
    if found != set(pad.clip_ids):
        return SeamConflict("pad_changed", "The gap this cut left was edited. Use History Undo.")
    return None
