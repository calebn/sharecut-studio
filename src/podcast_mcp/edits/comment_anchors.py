"""Source-recording comment anchors and live forward timeline mapping (#3127)."""

from __future__ import annotations

from collections.abc import Collection, Sequence

from podcast_mcp.engines.session_timeline import SessionTimeline, map_timeline_spans_over_clips
from podcast_mcp.models import CommentSourceAnchor, EpisodeProject, TimelineComment, TrackRole
from podcast_mcp.models.episode import RangeInterval
from podcast_mcp.util.intervals import merge_intervals
from podcast_mcp.util.timebase import SourceSec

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


def resolve_comment_from_anchors(
    project: EpisodeProject,
    comment: TimelineComment,
    *,
    timeline: SessionTimeline | None = None,
) -> TimelineComment:
    """Resolve live timeline bounds, ``audio_removed``, and ``time_mentions`` from anchors."""
    if not comment.source_anchors and not comment.time_mentions:
        return comment

    tl = timeline or SessionTimeline(project)
    mention_patch: dict[str, object] = {}
    if comment.time_mentions:
        from podcast_mcp.edits.comment_time_mentions import resolve_comment_time_mentions

        resolved_mentions = resolve_comment_time_mentions(
            tl, comment.body, comment.replies, comment.time_mentions
        )
        if resolved_mentions != comment.time_mentions:
            mention_patch["time_mentions"] = resolved_mentions

    if not comment.source_anchors:
        return comment.model_copy(update=mention_patch) if mention_patch else comment

    point_hits = resolve_point_anchors(tl, comment.source_anchors)
    span_hits: list[tuple[float, float]] = []

    for anchor in comment.source_anchors:
        if anchor.source_end is None or anchor.source_end <= anchor.source_start + _EPS:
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
                **mention_patch,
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
                    **mention_patch,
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
                **mention_patch,
            }
        )

    new_pt = round(min(point_hits), 6)
    return comment.model_copy(
        update={
            "timeline_start": new_pt,
            "timeline_end": None,
            "timeline_spans": [],
            "audio_removed": False,
            **mention_patch,
        }
    )


def sync_comment_anchors(project: EpisodeProject) -> None:
    """Recompute stored comment timeline positions from source anchors in place."""
    if not project.review.comments:
        return
    tl = SessionTimeline(project)
    project.review.comments = [
        resolve_comment_from_anchors(project, comment, timeline=tl)
        for comment in project.review.comments
    ]


def sync_comments_after_punch(project: EpisodeProject, punch_start: float) -> None:
    """Sync anchored comments after a single-track punch and pin removed ones at ``punch_start``."""
    if not project.review.comments:
        return
    tl = SessionTimeline(project)
    pin = max(0.0, punch_start)
    updated: list[TimelineComment] = []
    for comment in project.review.comments:
        resolved = resolve_comment_from_anchors(project, comment, timeline=tl)
        patch: dict[str, object] = {}
        if not comment.audio_removed and resolved.audio_removed:
            patch["timeline_start"] = pin
        if resolved.time_mentions and comment.time_mentions:
            prev_by_key = {(m.reply_id, m.char_start, m.char_end): m for m in comment.time_mentions}
            pinned_mentions = [
                m.model_copy(update={"timeline_sec": pin})
                if m.audio_removed
                and not prev_by_key.get((m.reply_id, m.char_start, m.char_end), m).audio_removed
                else m
                for m in resolved.time_mentions
            ]
            if pinned_mentions != resolved.time_mentions:
                patch["time_mentions"] = pinned_mentions
        if patch:
            resolved = resolved.model_copy(update=patch)
        updated.append(resolved)
    project.review.comments = updated


def reanchor_comments_for_replace(
    project: EpisodeProject,
    touched_ids: Collection[str],
    *,
    touched_mention_keys: Collection[tuple[str, str | None, int, int]] | None = None,
) -> None:
    """Rebind source anchors on replaced-range comments after replacement takes land."""
    mention_comment_ids = (
        {key[0] for key in touched_mention_keys} if touched_mention_keys else set()
    )
    if not project.review.comments or (not touched_ids and not mention_comment_ids):
        return
    from podcast_mcp.edits.comment_time_mentions import reanchor_mentions_for_replace

    tl = SessionTimeline(project)
    revision = current_project_revision(project)
    updated: list[TimelineComment] = []
    for comment in project.review.comments:
        in_touched_comments = comment.id in touched_ids
        in_touched_mentions = comment.id in mention_comment_ids
        if not in_touched_comments and not in_touched_mentions:
            updated.append(comment)
            continue
        patch: dict[str, object] = {}
        if comment.time_mentions:
            rebound = reanchor_mentions_for_replace(
                project,
                tl,
                comment.body,
                comment.replies,
                comment.time_mentions,
                comment_id=comment.id,
                touched_mention_keys=touched_mention_keys,
            )
            if rebound != comment.time_mentions:
                patch["time_mentions"] = rebound
        can_reanchor_comment = (
            in_touched_comments
            and (comment.source_anchors or comment.audio_removed)
            and not (comment.timeline_end is None and comment.timeline_spans)
        )
        if can_reanchor_comment:
            anchors = anchor_interval_to_sources(
                project,
                comment.timeline_start,
                comment.timeline_end,
                timeline_spans=comment.timeline_spans,
                track_ids=comment.track_ids,
                timeline=tl,
            )
            patch.update(
                {
                    "source_anchors": anchors,
                    "anchored_revision": revision,
                    "audio_removed": not anchors,
                }
            )
        updated.append(comment.model_copy(update=patch) if patch else comment)
    project.review.comments = updated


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
