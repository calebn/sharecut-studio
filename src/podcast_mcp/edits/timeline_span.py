"""Source-clock edit/word spans mapped onto the session timeline."""

from __future__ import annotations

from collections.abc import Sequence

from podcast_mcp.edits.cut_placement import CutScopeHold, inspect_source_remove_placement
from podcast_mcp.engines.session_timeline import SessionTimeline, clip_plays_lane
from podcast_mcp.models import EditDecision, EditDecisionType, EpisodeProject
from podcast_mcp.util.timebase import SourceSec, TimelineSec


def timeline_span_dicts(
    spans: Sequence[tuple[TimelineSec, TimelineSec]],
) -> list[dict[str, float]]:
    """``[{"start", "end"}]`` rows for mapped timeline intervals."""
    return [{"start": float(start), "end": float(end)} for start, end in spans]


def map_source_span_fields(
    timeline: SessionTimeline,
    track_id: str,
    source_start: float,
    source_end: float,
) -> tuple[bool, list[dict[str, float]], float | None, float | None]:
    """Map a source-clock interval to timeline spans (first/last bounds)."""
    spans = timeline.map_source_span(
        track_id,
        SourceSec(source_start),
        SourceSec(source_end),
    )
    mappable = bool(spans)
    timeline_spans = timeline_span_dicts(spans)
    timeline_start = timeline_spans[0]["start"] if timeline_spans else None
    timeline_end = timeline_spans[-1]["end"] if timeline_spans else None
    return mappable, timeline_spans, timeline_start, timeline_end


def validated_source_edit_span(
    project: EpisodeProject, edit: EditDecision
) -> tuple[TimelineSec, TimelineSec] | None:
    """Project one current source remove or mute placement without exposing the guard."""
    if (
        edit.type not in (EditDecisionType.REMOVE, EditDecisionType.MUTE)
        or edit.timebase != "source"
        or edit.exact_range is not None
    ):
        return None
    placement = inspect_source_remove_placement(project, edit)
    return None if isinstance(placement, CutScopeHold) else placement


def source_remove_matches_approval_placement(
    project: EpisodeProject, edit: EditDecision, span: tuple[float, float]
) -> bool:
    """Whether a preview's source remove maps to the same single span approval uses."""
    return (
        edit.type == EditDecisionType.REMOVE and validated_source_edit_span(project, edit) == span
    )


def source_remove_timeline_spans(
    project: EpisodeProject, edit: EditDecision
) -> list[dict[str, float]] | None:

    if edit.type != EditDecisionType.REMOVE or edit.timebase != "source" or edit.track_id is None:
        return None
    if edit.source_timeline_span is not None:
        placement = validated_source_edit_span(project, edit)
        return timeline_span_dicts([placement]) if placement is not None else None
    timeline = SessionTimeline(project)
    lane_clips = [c for c in project.clips if clip_plays_lane(project, c, edit.track_id)]
    if lane_clips:
        placements = project.equivalent_source_ids(edit.track_id, edit.source_id)
        spans = timeline.map_placements_source_span(
            edit.track_id, placements, SourceSec(edit.start), SourceSec(edit.end)
        )
    elif None in project.equivalent_source_ids(edit.track_id, edit.source_id):
        spans = timeline.map_source_span(edit.track_id, SourceSec(edit.start), SourceSec(edit.end))
    else:
        spans = []
    if not spans:
        return None
    return timeline_span_dicts(spans)
