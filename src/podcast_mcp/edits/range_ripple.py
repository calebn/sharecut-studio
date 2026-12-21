from __future__ import annotations

from typing import NamedTuple

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import cut_policy
from podcast_mcp.edits.cut_speech import assess_cut_speech, cut_speech_params
from podcast_mcp.edits.edit_log import archive_decision
from podcast_mcp.edits.range_target import remap_pending_ranges, resolve_range
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent, ripple_track_ids
from podcast_mcp.edits.timeline_ops import RippledSpan
from podcast_mcp.models import CutSpeech, EditDecision, EpisodeProject
from podcast_mcp.models.editorial import ExactRangeTarget
from podcast_mcp.util.coded_error import CodedValueError


class RipplePlan(NamedTuple):
    targets: list[tuple[EditDecision, ExactRangeTarget]]
    removal: RippleRemoval
    speech: CutSpeech | None


def ripples_in_edit_time(edit: EditDecision) -> bool:
    return edit.exact_range is not None and cut_policy.edit_time_behavior(edit) == "ripple"


def plan_range_ripples(
    published: EpisodeProject, edits: list[EditDecision], *, defaults: EffectiveConfig
) -> RipplePlan:
    plans = [(edit, edit.exact_range) for edit in edits if edit.exact_range is not None]
    if any(not target.clips for _, target in plans):
        raise CodedValueError(
            "No audible media in this range. Select a range that contains audio.",
            code="no_audible_media",
        )
    for _, target in plans:
        resolve_range(published, target)
    removal = RippleRemoval.of(
        TrackExtent(track_id, interval.start, interval.end)
        for _, target in plans
        for track_id in target.track_ids
        for interval in target.intervals
    )
    return RipplePlan(plans, removal, assess_cut_speech(published, removal, defaults=defaults))


def record_range_ripples(
    published: EpisodeProject,
    candidate: EpisodeProject,
    edits: list[EditDecision],
    plan: RipplePlan,
    spans: list[RippledSpan],
) -> None:
    plans, removal, speech = plan
    lanes = ripple_track_ids(candidate, removal.edited_track_ids)
    for span in reversed(spans):
        owners = [
            edit
            for edit, target in plans
            if any(iv.start < span.end and iv.end > span.start for iv in target.intervals)
        ] or [plans[0][0]]
        record = archive_decision(
            candidate,
            owners[0],
            operation="edit_selected_range",
            timeline_start=span.start,
            timeline_end=span.end,
            track_ids=lanes,
            params={
                "action": "cut",
                "mode": "ripple",
                "action_id": owners[0].id,
                "per_track_source": span.per_track_source,
                **cut_speech_params(speech),
            },
            inverse=span.inverse,
        )
        record.decision_ids = [edit.id for edit in owners]
    remap_pending_ranges(
        published,
        candidate,
        [(s.start, s.end) for s in spans],
        frozenset(e.id for e in edits),
        frozenset(lanes),
    )
