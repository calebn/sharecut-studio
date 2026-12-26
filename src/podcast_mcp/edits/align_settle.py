"""Keeps Restore working when Line up runs on an episode that has cuts (#1449).

Restore finds a cut by the seconds of each file beside it, so a lane that slips a little can no
longer get its audio back. Measured again without the words that were cut, a lane comes out a
few hundredths of a second away, or unsure, where it was right before.
"""

from __future__ import annotations

from podcast_mcp.edits.align_artifact import reference_clips
from podcast_mcp.edits.align_clips import _base_shift, _reference_shift_at, beside_reference
from podcast_mcp.edits.align_plan import (
    BLEED_LAG_METHOD,
    LOCKED_METHODS,
    REFERENCE_METHOD,
    UNSURE_METHODS,
    AlignResult,
    ClipAlignPlan,
)
from podcast_mcp.edits.align_speech import _weighted_median
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.models import EpisodeProject, ReinsertClips

_WORTH_MOVING_SEC = 0.1
"""Less than this is within what words and pauses can tell. Bleed measures finer, and moves it."""

_SAME_SEC = 1e-3


def cut_lanes(project: EpisodeProject) -> set[str]:
    """The tracks that a cut in the edit log can give audio back to."""
    return {
        seam.track_id
        for record in project.editorial.edit_log
        if isinstance(record.inverse, ReinsertClips)
        for seam in record.inverse.tracks
    }


def keep_cut_lanes(project: EpisodeProject, result: AlignResult) -> None:
    """Plan each lane of a cut where it is now, unless it is clearly elsewhere."""
    if result.reference_track_id is None:
        return
    references = reference_clips(project, result.reference_track_id)
    for track_id in cut_lanes(project):
        plans = {p.clip_id: p for p in result.plans if p.track_id == track_id and _scored(p)}
        now: dict[str | None, tuple[list[float], list[float]]] = {}
        clips = [clip for clip in clips_for_track(project, track_id) if clip.id in plans]
        for clip in clips:
            beside, overlap = beside_reference(clip, references)
            if beside is not None:
                offsets, weights = now.setdefault(clip.source_id, ([], []))
                offsets.append(_base_shift(clip) - _reference_shift_at(clip, references))
                weights.append(overlap)
        for clip in clips:
            if clip.source_id not in now:
                continue
            plan, lane = plans[clip.id], now[clip.source_id]
            # Where a part sits right on the measured place, another one was only nudged.
            if any(abs(plan.offset_sec - offset) <= _SAME_SEC for offset in lane[0]):
                continue
            offset = _weighted_median(*lane)
            if abs(plan.offset_sec - offset) <= _WORTH_MOVING_SEC:
                plan.offset_sec = offset


def _scored(plan: ClipAlignPlan) -> bool:
    return plan.method not in LOCKED_METHODS | UNSURE_METHODS | {REFERENCE_METHOD, BLEED_LAG_METHOD}
