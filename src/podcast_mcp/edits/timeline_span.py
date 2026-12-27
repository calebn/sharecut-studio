"""Source-clock edit/word spans mapped onto the session timeline."""

from __future__ import annotations

from podcast_mcp.edits.cut_placement import CutScopeHold, inspect_source_remove_placement
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EditDecision, EditDecisionType, EpisodeProject
from podcast_mcp.util.timebase import SourceSec, TimelineSec, timeline_span_dicts

__all__ = [
    "map_source_span_fields",
    "shown_where_approval_cuts",
    "source_remove_matches_approval_placement",
    "source_remove_timeline_spans",
    "timeline_span_dicts",
    "validated_source_edit_span",
]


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
    project: EpisodeProject, edit: EditDecision, timeline: SessionTimeline | None = None
) -> tuple[TimelineSec, TimelineSec] | None:
    """Project one current source remove or mute placement without exposing the guard."""
    if (
        edit.type not in (EditDecisionType.REMOVE, EditDecisionType.MUTE)
        or edit.timebase != "source"
        or edit.exact_range is not None
    ):
        return None
    placement = inspect_source_remove_placement(project, edit, timeline=timeline)
    return None if isinstance(placement, CutScopeHold) else placement


def source_remove_matches_approval_placement(
    project: EpisodeProject, edit: EditDecision, span: tuple[float, float]
) -> bool:
    """Whether a preview's source remove maps to the same single span approval uses."""
    return (
        edit.type == EditDecisionType.REMOVE and validated_source_edit_span(project, edit) == span
    )


def shown_where_approval_cuts(timeline: SessionTimeline, edit: EditDecision) -> bool:
    """Whether a cut has one place of its own, as one does whose words play in a copy too."""
    if edit.type != EditDecisionType.REMOVE or edit.timebase != "source" or edit.track_id is None:
        return False
    if edit.source_id is not None or edit.source_timeline_span is not None:
        return True
    start, end = SourceSec(edit.start), SourceSec(edit.end)
    spans = timeline.map_source_span(edit.track_id, start, end)
    return sum(float(b - a) for a, b in spans) > (edit.end - edit.start) * 1.001


def source_remove_timeline_spans(
    project: EpisodeProject, edit: EditDecision, timeline: SessionTimeline | None = None
) -> list[dict[str, float]] | None:
    if edit.type != EditDecisionType.REMOVE or edit.timebase != "source" or edit.track_id is None:
        return None
    if edit.source_timeline_span is not None:
        placement = validated_source_edit_span(project, edit, timeline)
        return timeline_span_dicts([placement]) if placement is not None else None
    timeline = timeline or SessionTimeline(project)
    source_ids = timeline.equivalent_source_ids(edit.track_id, edit.source_id)
    if timeline.lane_clips(edit.track_id):
        spans = timeline.map_placements_source_span(
            edit.track_id, source_ids, SourceSec(edit.start), SourceSec(edit.end)
        )
    elif None in source_ids:
        spans = timeline.map_source_span(edit.track_id, SourceSec(edit.start), SourceSec(edit.end))
    else:
        spans = []
    if not spans:
        return None
    if edit.source_id is None and (own := validated_source_edit_span(project, edit, timeline)):
        spans = [own]  # approval cuts there and leaves a copy of the passage alone
    return timeline_span_dicts(spans)
