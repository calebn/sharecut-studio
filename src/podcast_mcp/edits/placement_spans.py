from __future__ import annotations

from collections.abc import Callable, Iterable
from itertools import pairwise

from podcast_mcp.edits.join_splice_dsp import is_room_tone_pad_clip
from podcast_mcp.engines.room_tone_pads import logged_pad_spans
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.util.timebase import SourceSec, TimelineSec

_EPS = 1e-6
_NOTHING_LEFT_SEC = 0.05
"""Remains of a cut's own edges, too short to be what a second cut asks for."""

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


def whole_span(
    project: EpisodeProject,
    track_id: str,
    source_id: str | None,
    source: tuple[float, float],
    spans: list[tuple[TimelineSec, TimelineSec]],
    *,
    timeline: SessionTimeline | None = None,
) -> tuple[TimelineSec, TimelineSec] | None:
    """The one place where all of ``source``, which maps to ``spans``, plays."""
    whole = len(spans) == 1 and plays_whole(
        project, track_id, source_id, source, spans[0], timeline=timeline
    )
    return spans[0] if whole else None


def played_span(
    project: EpisodeProject,
    track_id: str,
    source_id: str | None,
    source: tuple[float, float],
    spans: list[tuple[TimelineSec, TimelineSec]],
    *,
    timeline: SessionTimeline | None = None,
) -> tuple[TimelineSec, TimelineSec] | None:
    """:func:`whole_span`, or the place of what earlier cuts left of ``source``."""
    return whole_span(
        project, track_id, source_id, source, spans, timeline=timeline
    ) or span_around_cuts(project, track_id, source_id, source, timeline=timeline)


def span_around_cuts(
    project: EpisodeProject,
    track_id: str,
    source_id: str | None,
    source: tuple[float, float],
    *,
    timeline: SessionTimeline | None = None,
) -> tuple[TimelineSec, TimelineSec] | None:
    """Where what earlier cuts left of ``source`` plays, from its first piece to its last.

    None unless the pieces play in order on one lane, with only what those cuts left between
    them: a gap or its room tone. Pieces that were moved apart or reordered have no such span.
    """
    st = timeline or SessionTimeline(project)
    names = st.equivalent_source_ids(track_id, source_id)
    pads = logged_pad_spans(project, track_id)

    def is_tone(clip: Clip) -> bool:
        return is_room_tone_pad_clip(clip, track_id, pad_spans=pads)

    tones = [clip for clip in st.lane_clips(track_id) if is_tone(clip)]
    kept = sorted(
        (
            clip
            for clip in st.lane_clips(track_id)
            if clip.source_id in names
            and min(clip.source_end, source[1]) > max(clip.source_start, source[0]) + _EPS
            and not is_tone(clip)
        ),
        key=lambda clip: clip.timeline_start,
    )
    if len({clip.track_id for clip in kept}) != 1:
        return None
    first, last = kept[0], kept[-1]
    start = first.source_to_timeline(max(first.source_start, source[0]))
    end = last.source_to_timeline(min(last.source_end, source[1]))
    if start is None or end is None:
        return None
    gaps: list[tuple[float, float]] = []
    for left, right in pairwise(kept):
        cut = (right.source_start - left.source_end) * left.time_scale
        gap = right.timeline_start - left.timeline_end
        if cut < -_EPS or gap < -_EPS:
            return None
        # Closed up to the pad, or still open: any other gap is a beat that someone left there.
        pad = max(
            _pad_left_by_cuts(project, track_id, left.source_end, right.source_start),
            _overlap_sec(tones, left.timeline_end, right.timeline_start),
        )
        if gap > pad + _EPS and abs(gap - cut) > _EPS:
            return None
        gaps.append((left.timeline_end, right.timeline_start))
    if end - start - sum(b - a for a, b in gaps) < _NOTHING_LEFT_SEC:
        return None
    ours = {clip.id for clip in kept}
    for clip in st.clips_near(start, end):
        if (
            clip.id in ours
            or clip.timeline_end <= start + _EPS
            or clip.timeline_start >= end - _EPS
        ):
            continue
        on_lane = clip.track_id in (first.track_id, track_id)
        in_gap = any(
            clip.timeline_start >= a - _EPS and clip.timeline_end <= b + _EPS for a, b in gaps
        )
        if (on_lane or in_gap) and not is_room_tone_pad_clip(
            clip, clip.track_id, pad_spans=logged_pad_spans(project, clip.track_id)
        ):
            return None
    return TimelineSec(start), TimelineSec(end)


def _overlap_sec(clips: Iterable[Clip], start: float, end: float) -> float:
    return sum(
        max(0.0, min(clip.timeline_end, end) - max(clip.timeline_start, start)) for clip in clips
    )


def _pad_left_by_cuts(project: EpisodeProject, track_id: str, start: float, end: float) -> float:
    """The room tone that cuts between two source seconds put in their place.

    A cut that took an earlier one took the pad of that with it.
    """
    pad = 0.0
    later: list[tuple[float, float]] = []
    for record in reversed(project.editorial.edit_log):
        if track_id not in record.track_ids:
            continue
        cut_start, cut_end = record.source_start, record.source_end
        if cut_start is None or cut_end is None:
            continue
        if cut_start < start - _EPS or cut_end > end + _EPS:
            continue
        if not any(a - _EPS <= cut_start and cut_end <= b + _EPS for a, b in later):
            pad += float(record.params.get("replace_gap_sec") or 0.0)
        later.append((cut_start, cut_end))
    return pad
