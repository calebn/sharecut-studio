"""Source-recording comment anchors and live forward timeline mapping (#3127)."""

from __future__ import annotations

from collections.abc import Collection

from podcast_mcp.edits.comment_anchor_points import (
    anchor_interval_to_sources,
    current_project_revision,
    resolve_point_anchors,
)
from podcast_mcp.edits.comment_time_mentions import (
    reanchor_mentions_for_replace,
    resolve_comment_time_mentions,
)
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject, TimelineComment
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.util.intervals import merge_intervals
from podcast_mcp.util.timebase import SourceSec

__all__ = [
    "anchor_interval_to_sources",
    "comments_with_resolved_anchors",
    "current_project_revision",
    "reanchor_comments_for_replace",
    "resolve_comment_from_anchors",
    "resolve_point_anchors",
    "sync_comment_anchors",
    "sync_comments_after_punch",
]

_EPS = 1e-6
_MERGE_EPS = 1e-6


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
    tl = SessionTimeline(project, frozen=True)
    project.review.comments = [
        resolve_comment_from_anchors(project, comment, timeline=tl)
        for comment in project.review.comments
    ]


def sync_comments_after_punch(project: EpisodeProject, punch_start: float) -> None:
    """Sync anchored comments after a single-track punch and pin removed ones at ``punch_start``."""
    if not project.review.comments:
        return
    tl = SessionTimeline(project, frozen=True)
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

    tl = SessionTimeline(project, frozen=True)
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
    tl = SessionTimeline(project, frozen=True)
    return sorted(
        (
            resolve_comment_from_anchors(project, comment, timeline=tl)
            for comment in project.review.comments
        ),
        key=lambda c: (c.timeline_start, c.created_at),
    )
