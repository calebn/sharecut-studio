"""Source-recording comment anchors and live forward timeline mapping (#3127)."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from itertools import pairwise

from podcast_mcp.edits.comment_anchor_points import (
    anchor_interval_to_sources,
    current_project_revision,
    lanes_silent,
    nearest_place_spans,
    point_plays,
    resolve_point_anchors,
)
from podcast_mcp.edits.comment_time_mentions import (
    reanchor_mentions_for_replace,
    resolve_comment_time_mentions,
)
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import CommentTimeMention, EpisodeProject, TimelineComment
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.util.intervals import merge_intervals

__all__ = [
    "anchor_interval_to_sources",
    "comments_back_home",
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
_HOME_EPS = 2e-3
_MAX_SPANS = 1000
"""What a comment stores at most (``TimelineComment.timeline_spans``)."""


def _fewer_spans(spans: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """*spans*, its shortest gaps closed when there are more than a comment can hold."""
    if len(spans) <= _MAX_SPANS:
        return spans
    gaps = sorted(b[0] - a[1] for a, b in pairwise(spans))
    return merge_intervals(spans, gap=gaps[len(spans) - _MAX_SPANS - 1])


def _with_uncovered_ends(
    tl: SessionTimeline, comment: TimelineComment, spans: list[tuple[float, float]]
) -> list[tuple[float, float]]:
    """*spans*, out to the parts of the comment's range before and after all of its audio.

    A range can start or end where its tracks have no clip, and no anchor holds that part. An end
    where the comment's own audio stopped playing (trimmed, deleted) stays at what still plays.
    """
    start, end = comment.timeline_start, comment.timeline_end
    head, tail = spans[0], spans[-1]
    if end is None or head[0] < start - _HOME_EPS or tail[1] > end + _HOME_EPS:
        return spans
    anchors = comment.source_anchors
    lanes = {a.track_id for a in anchors}
    first = (
        head[0] > start + _HOME_EPS
        and lanes_silent(tl, lanes, start + _HOME_EPS, head[0] - _HOME_EPS)
        and all(point_plays(tl, a) for a in anchors)
    )
    last = (
        tail[1] < end - _HOME_EPS
        and lanes_silent(tl, lanes, tail[1] + _HOME_EPS, end - _HOME_EPS)
        and all(
            point_plays(tl, a.model_copy(update={"source_start": a.source_end}), before=True)
            for a in anchors
            if a.source_end is not None
        )
    )
    out = list(spans)
    if first:
        out[0] = (start, out[0][1])
    if last:
        out[-1] = (out[-1][0], end)
    return out


def resolve_comment_from_anchors(
    project: EpisodeProject,
    comment: TimelineComment,
    *,
    timeline: SessionTimeline | None = None,
) -> TimelineComment:
    """Resolve live timeline bounds, ``audio_removed``, and ``time_mentions`` from anchors."""
    if not comment.source_anchors and not comment.time_mentions:
        return comment

    tl = timeline or SessionTimeline(project, frozen=True)
    mention_patch: dict[str, object] = {}
    if comment.time_mentions:
        resolved_mentions = resolve_comment_time_mentions(
            tl, comment.body, comment.replies, comment.time_mentions
        )
        if resolved_mentions != comment.time_mentions:
            mention_patch["time_mentions"] = resolved_mentions

    if not comment.source_anchors:
        return comment.model_copy(update=mention_patch) if mention_patch else comment

    at = [(float(span.start), float(span.end)) for span in comment.timeline_spans] or [
        (comment.timeline_start, comment.timeline_end or comment.timeline_start)
    ]
    point_hit = resolve_point_anchors(tl, comment.source_anchors, comment.timeline_start)
    span_hits = [
        (round(start, 6), round(end, 6))
        for anchor in comment.source_anchors
        for start, end in nearest_place_spans(tl, anchor, at)
        if end > start + _EPS
    ]

    if point_hit is None and not span_hits:
        return comment.model_copy(
            update={
                "timeline_end": None,
                "timeline_spans": [],
                "audio_removed": True,
                **mention_patch,
            }
        )

    if span_hits:
        merged = _fewer_spans(merge_intervals(span_hits, gap=_MERGE_EPS))
        whole = _with_uncovered_ends(tl, comment, merged)
        merged_clean = [(round(s, 6), round(e, 6)) for s, e in whole]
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

    return comment.model_copy(
        update={
            "timeline_start": point_hit,
            "timeline_end": None,
            "timeline_spans": [],
            "audio_removed": False,
            **mention_patch,
        }
    )


def comments_back_home(
    project: EpisodeProject, homes: Sequence[tuple[int, float, float | None]]
) -> None:
    """Put comments, by index, back at the start and end a cut took them from."""
    timeline = SessionTimeline(project, frozen=True)
    comments = project.review.comments
    for i, start, end in homes:
        comments[i] = _comment_back_home(project, comments[i], start, end, timeline)


def _comment_back_home(
    project: EpisodeProject,
    comment: TimelineComment,
    start: float,
    end: float | None,
    timeline: SessionTimeline,
) -> TimelineComment:
    """A comment whose own place a cut took whole, back at ``start`` to ``end``.

    Meanwhile it was pinned at the seam, or it followed another play of its audio, and so did the
    times typed in it. It stays as it is if someone changed its times.
    """

    def mention_home(mention: CommentTimeMention) -> CommentTimeMention:
        sec = mention.timeline_sec + start - comment.timeline_start
        hit = resolve_point_anchors(timeline, mention.source_anchors, sec)
        if hit is None or abs(hit - sec) > _HOME_EPS:
            return mention
        return mention.model_copy(update={"timeline_sec": hit})

    home = resolve_comment_from_anchors(
        project,
        comment.model_copy(
            update={
                "timeline_start": start,
                "timeline_end": end,
                "timeline_spans": [],
                "time_mentions": [mention_home(m) for m in comment.time_mentions],
            }
        ),
        timeline=timeline,
    )
    back = (
        abs(home.timeline_start - start) <= _HOME_EPS
        and abs((home.timeline_end or home.timeline_start) - (end or start)) <= _HOME_EPS
    )
    return home if back and not home.audio_removed else comment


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
