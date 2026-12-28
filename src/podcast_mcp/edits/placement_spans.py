from __future__ import annotations

from collections.abc import Callable

from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.timebase import SourceSec, TimelineSec

SpanMapper = Callable[[float, float], list[tuple[TimelineSec, TimelineSec]]]


def placement_span_mapper(
    project: EpisodeProject, track_id: str, source_id: str | None
) -> SpanMapper:
    source_ids = project.equivalent_source_ids(track_id, source_id)
    lane_clips = SessionTimeline(project).lane_clips(track_id)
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


def plays_whole(
    project: EpisodeProject,
    track_id: str,
    source_id: str | None,
    source: tuple[float, float],
    played: tuple[TimelineSec, TimelineSec],
    *,
    timeline: SessionTimeline | None = None,
) -> bool:
    """Whether ``played``, where ``source`` maps to, holds all of it.

    A clip whose clock was corrected plays its recording a little longer or shorter. A caller
    that asks for many cuts passes its frozen ``timeline``, which looks the clips up once.
    """
    start, end = source
    if abs(float(played[1] - played[0]) - (end - start)) <= 1e-6:
        return True
    names = project.equivalent_source_ids(track_id, source_id)
    # A split inside the span leaves both pieces the same clock.
    scales = {
        clip.time_scale
        for clip in (timeline or SessionTimeline(project)).lane_clips(track_id)
        if clip.source_id in names and clip.source_start < end and start < clip.source_end
    }
    scale = scales.pop() if len(scales) == 1 else 1.0
    return abs(float(played[1] - played[0]) - (end - start) * scale) <= 1e-6
