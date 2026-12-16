from __future__ import annotations

from collections.abc import Callable

from podcast_mcp.engines.session_timeline import SessionTimeline, clip_plays_lane
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.timebase import SourceSec, TimelineSec

SpanMapper = Callable[[float, float], list[tuple[TimelineSec, TimelineSec]]]


def placement_span_mapper(
    project: EpisodeProject, track_id: str, source_id: str | None
) -> SpanMapper:
    source_ids = project.equivalent_source_ids(track_id, source_id)
    lane_clips = [c for c in project.clips if clip_plays_lane(project, c, track_id)]
    on_placements = any(c.source_id in source_ids for c in lane_clips)
    on_default_source = None in source_ids and not lane_clips

    def map_spans(start: float, end: float) -> list[tuple[TimelineSec, TimelineSec]]:
        timeline = SessionTimeline(project)
        if on_placements:
            return timeline.map_placements_source_span(
                track_id, source_ids, SourceSec(start), SourceSec(end)
            )
        if on_default_source:
            return timeline.map_source_span(track_id, SourceSec(start), SourceSec(end))
        return []

    return map_spans
