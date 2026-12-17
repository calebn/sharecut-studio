"""Source-recording comment anchors and live forward timeline mapping (#3127)."""

from __future__ import annotations

from collections.abc import Sequence

from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import CommentSourceAnchor, EpisodeProject, TimelineComment, TrackRole
from podcast_mcp.models.episode import RangeInterval
from podcast_mcp.util.intervals import merge_intervals
from podcast_mcp.util.timebase import SourceSec, TimelineSec

_EPS = 1e-6
_PT_PROBE = 2e-6
_MERGE_EPS = 1e-6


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
    t_pt = TimelineSec(timeline_start)
    for tid in candidates:
        spans = tl.lane_clip_spans(tid)
        chosen = next(
            (
                s
                for s in spans
                if float(s.timeline_start) - _EPS <= timeline_start < float(s.timeline_end) + _EPS
            ),
            None,
        )
        if chosen is None:
            continue
        mapped = tl.timeline_to_source(tid, t_pt)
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
                pieces = tl.map_timeline_spans(tid, TimelineSec(ov_start), TimelineSec(ov_end))
                for piece in pieces:
                    src_s = round(
                        min(
                            max(float(piece.source_start), float(clip_span.source_start)),
                            float(clip_span.source_end),
                        ),
                        6,
                    )
                    src_e = round(
                        min(
                            max(float(piece.source_end), float(clip_span.source_start)),
                            float(clip_span.source_end),
                        ),
                        6,
                    )
                    if src_e <= src_s + _EPS:
                        continue
                    key = (tid, clip_span.clip.source_id, src_s, src_e)
                    if key not in seen:
                        seen.add(key)
                        anchors.append(
                            CommentSourceAnchor(
                                track_id=tid,
                                source_id=clip_span.clip.source_id,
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


def resolve_comment_from_anchors(
    project: EpisodeProject,
    comment: TimelineComment,
    *,
    timeline: SessionTimeline | None = None,
) -> TimelineComment:
    """Resolve live timeline bounds and ``audio_removed`` from ``comment.source_anchors``."""
    if not comment.source_anchors:
        return comment

    tl = timeline or SessionTimeline(project)
    point_hits: list[float] = []
    span_hits: list[tuple[float, float]] = []

    for anchor in comment.source_anchors:
        if anchor.source_end is None or anchor.source_end <= anchor.source_start + _EPS:
            spans = tl.lane_clip_spans(anchor.track_id)
            if spans and all(s.clip.source_id == anchor.source_id for s in spans):
                pt = tl.source_to_timeline(anchor.track_id, SourceSec(anchor.source_start))
                if pt is not None:
                    point_hits.append(round(float(pt), 6))
            else:
                mapped_pt = tl.map_selected_source_span(
                    anchor.track_id,
                    anchor.source_id,
                    SourceSec(anchor.source_start),
                    SourceSec(anchor.source_start + _PT_PROBE),
                )
                if mapped_pt:
                    point_hits.append(round(float(mapped_pt[0][0]), 6))
            continue
        mapped_spans = tl.map_selected_source_span(
            anchor.track_id,
            anchor.source_id,
            SourceSec(anchor.source_start),
            SourceSec(anchor.source_end),
        )
        for tl_start, tl_end in mapped_spans:
            s_val = round(float(tl_start), 6)
            e_val = round(float(tl_end), 6)
            if e_val > s_val + _EPS:
                span_hits.append((s_val, e_val))

    if not point_hits and not span_hits:
        return comment.model_copy(
            update={
                "timeline_end": None,
                "timeline_spans": [],
                "audio_removed": True,
            }
        )

    if span_hits:
        merged = merge_intervals(span_hits, gap=_MERGE_EPS)
        merged_clean = [(round(s, 6), round(e, 6)) for s, e in merged]
        new_start = merged_clean[0][0]
        new_end = merged_clean[-1][1]
        if new_end <= new_start + _EPS:
            return comment.model_copy(
                update={
                    "timeline_start": new_start,
                    "timeline_end": None,
                    "timeline_spans": [],
                    "audio_removed": False,
                }
            )
        new_spans = (
            [RangeInterval(start=s, end=e) for s, e in merged_clean]
            if (comment.timeline_spans or len(merged_clean) > 1)
            else []
        )
        return comment.model_copy(
            update={
                "timeline_start": new_start,
                "timeline_end": new_end,
                "timeline_spans": new_spans,
                "audio_removed": False,
            }
        )

    new_pt = round(min(point_hits), 6)
    return comment.model_copy(
        update={
            "timeline_start": new_pt,
            "timeline_end": None,
            "timeline_spans": [],
            "audio_removed": False,
        }
    )


def ensure_comment_source_anchors(
    project: EpisodeProject,
    *,
    timeline: SessionTimeline | None = None,
) -> None:
    """Populate missing ``source_anchors`` on comments currently resting on active clips."""
    if not project.review.comments:
        return
    tl = timeline or SessionTimeline(project)
    revision = current_project_revision(project)
    updated: list[TimelineComment] = []
    for comment in project.review.comments:
        if comment.source_anchors or comment.audio_removed:
            updated.append(comment)
            continue
        anchors = anchor_interval_to_sources(
            project,
            comment.timeline_start,
            comment.timeline_end,
            timeline_spans=comment.timeline_spans,
            track_ids=comment.track_ids,
            timeline=tl,
        )
        if not anchors:
            updated.append(comment)
            continue
        updated.append(
            comment.model_copy(
                update={
                    "source_anchors": anchors,
                    "anchored_revision": comment.anchored_revision or revision,
                }
            )
        )
    project.review.comments = updated


def sync_comment_anchors(project: EpisodeProject) -> None:
    """Recompute stored comment timeline positions from source anchors in place."""
    if not project.review.comments:
        return
    tl = SessionTimeline(project)
    project.review.comments = [
        resolve_comment_from_anchors(project, comment, timeline=tl)
        for comment in project.review.comments
    ]


def comments_with_resolved_anchors(project: EpisodeProject) -> list[TimelineComment]:
    """Return non-mutated comment copies projected to current live timeline positions."""
    if not project.review.comments:
        return []
    tl = SessionTimeline(project)
    return sorted(
        (
            resolve_comment_from_anchors(project, comment, timeline=tl)
            for comment in project.review.comments
        ),
        key=lambda c: (c.timeline_start, c.created_at),
    )
