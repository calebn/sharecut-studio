"""Source-recording point and span anchor primitives (#3127)."""

from __future__ import annotations

from collections.abc import Sequence

from podcast_mcp.engines.session_timeline import SessionTimeline, map_timeline_spans_over_clips
from podcast_mcp.models import CommentSourceAnchor, EpisodeProject, TrackRole
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.util.timebase import SourceSec

_EPS = 1e-6
_PT_PROBE = 2e-6


def current_project_revision(project: EpisodeProject) -> str:
    """Return a deterministic identifier for the current committed edit revision."""
    if project.editorial.edit_log:
        return f"edit:{project.editorial.edit_log[-1].id}"
    if project.history.entries:
        return f"history:{len(project.history.entries)}"
    return f"rev:{project.version}:0"


def _candidate_track_groups(project: EpisodeProject, track_ids: Sequence[str]) -> list[list[str]]:
    if track_ids:
        return [list(track_ids)]
    dialogue = [t.id for t in project.timeline.tracks if t.role == TrackRole.DIALOGUE]
    other = [t.id for t in project.timeline.tracks if t.role != TrackRole.DIALOGUE]
    return [group for group in (dialogue, other) if group]


def _collect_point_anchors(
    tl: SessionTimeline,
    candidates: Sequence[str],
    timeline_start: float,
) -> list[CommentSourceAnchor]:
    anchors: list[CommentSourceAnchor] = []
    seen: set[tuple[str, str | None, float]] = set()
    for tid in candidates:
        spans = sorted(
            tl.lane_clip_spans(tid),
            key=lambda s: (float(s.timeline_start), float(s.timeline_end)),
        )
        # Half-open [timeline_start, timeline_end) prefers the incoming clip at an edit seam.
        chosen = next(
            (
                s
                for s in spans
                if float(s.timeline_start) - _EPS <= timeline_start < float(s.timeline_end) - _EPS
            ),
            None,
        )
        if chosen is None:
            chosen = next(
                (
                    s
                    for s in spans
                    if float(s.timeline_start) - _EPS
                    <= timeline_start
                    <= float(s.timeline_end) + _EPS
                ),
                None,
            )
        if chosen is None:
            continue
        if abs(timeline_start - float(chosen.timeline_end)) <= _EPS:
            mapped: float | None = float(chosen.source_end)
        else:
            mapped = chosen.clip.timeline_to_source(timeline_start)
            if mapped is None and abs(timeline_start - float(chosen.timeline_start)) <= _EPS:
                mapped = float(chosen.source_start)
        if mapped is None:
            continue
        src_pt = round(
            min(max(float(mapped), float(chosen.source_start)), float(chosen.source_end)),
            6,
        )
        key = (tid, chosen.clip.source_id, src_pt)
        if key not in seen:
            seen.add(key)
            anchors.append(
                CommentSourceAnchor(
                    track_id=tid,
                    source_id=chosen.clip.source_id,
                    source_start=src_pt,
                    source_end=None,
                )
            )
    return anchors


def _collect_span_anchors(
    tl: SessionTimeline,
    candidates: Sequence[str],
    target_spans: Sequence[tuple[float, float]],
) -> list[CommentSourceAnchor]:
    anchors: list[CommentSourceAnchor] = []
    seen: set[tuple[str, str | None, float, float]] = set()
    for tid in candidates:
        for span_start, span_end in target_spans:
            for clip_span in tl.lane_clip_spans(tid):
                ov_start = max(span_start, float(clip_span.timeline_start))
                ov_end = min(span_end, float(clip_span.timeline_end))
                if ov_end <= ov_start + _EPS:
                    continue
                clip = clip_span.clip
                for mapped_s, mapped_e in map_timeline_spans_over_clips(
                    [clip], [(ov_start, ov_end)]
                ):
                    src_s = round(
                        min(
                            max(float(mapped_s), float(clip_span.source_start)),
                            float(clip_span.source_end),
                        ),
                        6,
                    )
                    src_e = round(
                        min(
                            max(float(mapped_e), float(clip_span.source_start)),
                            float(clip_span.source_end),
                        ),
                        6,
                    )
                    if src_e <= src_s + _EPS:
                        continue
                    key = (tid, clip.source_id, src_s, src_e)
                    if key not in seen:
                        seen.add(key)
                        anchors.append(
                            CommentSourceAnchor(
                                track_id=tid,
                                source_id=clip.source_id,
                                source_start=src_s,
                                source_end=src_e,
                            )
                        )
    return anchors


def anchor_interval_to_sources(
    project: EpisodeProject,
    timeline_start: float,
    timeline_end: float | None,
    *,
    timeline_spans: Sequence[RangeInterval] = (),
    track_ids: Sequence[str] = (),
    timeline: SessionTimeline | None = None,
) -> list[CommentSourceAnchor]:
    """Capture source-recording intervals backing ``[timeline_start, timeline_end]``."""
    tl = timeline or SessionTimeline(project)
    groups = _candidate_track_groups(project, track_ids)
    if timeline_end is None or timeline_end <= timeline_start + _EPS:
        for candidates in groups:
            anchors = _collect_point_anchors(tl, candidates, timeline_start)
            if anchors:
                return anchors
        return []

    target_spans = (
        [
            (float(s.start), float(s.end))
            for s in timeline_spans
            if float(s.end) > float(s.start) + _EPS
        ]
        if timeline_spans
        else [(timeline_start, timeline_end)]
    )
    for candidates in groups:
        anchors = _collect_span_anchors(tl, candidates, target_spans)
        if anchors:
            return anchors
    return []


def resolve_point_anchors(
    tl: SessionTimeline, anchors: Sequence[CommentSourceAnchor]
) -> list[float]:
    """Resolve point ``source_anchors`` (empty or zero-length ``source_end``) to timeline sec."""
    point_hits: list[float] = []
    for anchor in anchors:
        if anchor.source_end is not None and anchor.source_end > anchor.source_start + _EPS:
            continue
        pt = SourceSec(anchor.source_start)
        mapped_pt = tl.map_selected_source_span(
            anchor.track_id, anchor.source_id, pt, SourceSec(float(pt) + _PT_PROBE)
        )
        if mapped_pt:
            point_hits.append(round(float(mapped_pt[0][0]), 6))
        else:
            back_pt = tl.map_selected_source_span(
                anchor.track_id,
                anchor.source_id,
                SourceSec(max(0.0, float(pt) - _PT_PROBE)),
                pt,
            )
            if back_pt:
                point_hits.append(round(float(back_pt[-1][1]), 6))
    return point_hits
