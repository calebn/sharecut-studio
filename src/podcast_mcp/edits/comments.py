"""Timeline review comments (session-clock feedback + action items)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

from podcast_mcp.edits.comment_anchors import (
    anchor_interval_to_sources,
    comments_with_resolved_anchors,
    current_project_revision,
    resolve_comment_from_anchors,
)
from podcast_mcp.edits.comment_time_mentions import extract_comment_time_mentions
from podcast_mcp.models import (
    CommentActionItem,
    CommentReply,
    EpisodeProject,
    TimelineComment,
)
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError
from podcast_mcp.util.datetime_utils import now_iso as _now_iso

COMMENT_BODY_MAX = 8000


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def _require_body(text: str, *, kind: str = "comment") -> str:
    cleaned = (text or "").strip()
    if not cleaned:
        raise CodedValueError(f"{kind} body is required", code="empty_text")
    if len(cleaned) > COMMENT_BODY_MAX:
        raise CodedValueError(
            f"{kind} body exceeds {COMMENT_BODY_MAX} characters", code="text_too_long"
        )
    return cleaned


def _normalize_end(start: float, end: float | None) -> float | None:
    if end is None:
        return None
    if end < start:
        raise CodedValueError("timeline_end must be >= timeline_start", code="invalid_range")
    if abs(end - start) < 1e-9:
        return None
    return end


def _validate_tracks(project: EpisodeProject, track_ids: list[str]) -> list[str]:
    known = {t.id for t in project.tracks}
    missing = [tid for tid in track_ids if tid not in known]
    if missing:
        raise CodedValueError(f"unknown track_id(s): {', '.join(missing)}", code="track_not_found")
    # Preserve order, drop duplicates
    seen: set[str] = set()
    out: list[str] = []
    for tid in track_ids:
        if tid not in seen:
            seen.add(tid)
            out.append(tid)
    return out


def comment_for_edit_decision(
    project: EpisodeProject, edit_decision_id: str
) -> TimelineComment | None:
    for comment in project.comments:
        if comment.edit_decision_id == edit_decision_id:
            return comment
    return None


def _validate_edit_decision_link(
    project: EpisodeProject, edit_decision_id: str | None
) -> str | None:
    if not edit_decision_id:
        return None
    pending_ids = {e.id for e in project.edit_decisions}
    if edit_decision_id not in pending_ids:
        raise CodedValueError(
            f"no pending edit decision: {edit_decision_id}", code="edit_not_found"
        )
    existing = comment_for_edit_decision(project, edit_decision_id)
    if existing is not None:
        raise CodedValueError(
            f"edit decision {edit_decision_id} already has a comment thread "
            f"({existing.id}); reply instead",
            code="comment_thread_exists",
        )
    return edit_decision_id


@dataclass(frozen=True)
class CommentContext:
    """Optional anchor/edit/review metadata attached when adding a comment."""

    timeline_spans: list[RangeInterval] | None = None
    edit_decision_id: str | None = None
    comment_id: str | None = None
    review_version_id: str | None = None


DEFAULT_COMMENT_CONTEXT = CommentContext()


def add_comment(
    project: EpisodeProject,
    *,
    body: str,
    author: str,
    timeline_start: float,
    timeline_end: float | None = None,
    track_ids: list[str] | None = None,
    action_texts: list[str] | None = None,
    context: CommentContext = DEFAULT_COMMENT_CONTEXT,
) -> TimelineComment:
    text = _require_body(body)
    who = (author or "").strip()
    if not who:
        raise CodedValueError("author is required", code="missing_argument")
    if timeline_start < 0:
        raise CodedValueError("timeline_start must be >= 0", code="invalid_range")

    cid = (context.comment_id or "").strip() or _new_id()
    if context.comment_id:
        existing = next((item for item in project.comments if item.id == cid), None)
        if existing is not None:
            if existing.author != who:
                raise CodedValueError("comment id already exists", code="comment_exists")
            return existing

    end = _normalize_end(timeline_start, timeline_end)
    spans = context.timeline_spans or []
    if spans and (
        spans[0].start != timeline_start
        or spans[-1].end != end
        or any(a.end >= b.start for a, b in pairwise(spans))
    ):
        raise CodedValueError(
            "Comment intervals must be ordered, disjoint, and match its bounds",
            code="invalid_range",
        )
    tracks = _validate_tracks(project, list(track_ids or []))
    linked = _validate_edit_decision_link(project, context.edit_decision_id)
    items = [
        CommentActionItem(id=_new_id(), text=t.strip())
        for t in (action_texts or [])
        if t and t.strip()
    ]
    created = _now_iso()
    source_anchors = anchor_interval_to_sources(
        project,
        timeline_start,
        end,
        timeline_spans=spans,
        track_ids=tracks,
    )
    time_mentions = extract_comment_time_mentions(project, text)
    comment = TimelineComment(
        id=cid,
        body=text,
        author=who,
        created_at=created,
        timeline_start=timeline_start,
        timeline_end=end,
        timeline_spans=spans,
        track_ids=tracks,
        source_anchors=source_anchors,
        anchored_revision=current_project_revision(project),
        audio_removed=False,
        time_mentions=time_mentions,
        action_items=items,
        review_version_id=context.review_version_id or project.review.active_version_id,
        edit_decision_id=linked,
    )
    project.comments.append(comment)
    project.comments.sort(key=lambda c: (c.timeline_start, c.created_at))
    return comment


def list_comments(
    project: EpisodeProject,
    *,
    include_resolved: bool = True,
    open_actions_only: bool = False,
    audio_removed_only: bool = False,
) -> list[TimelineComment]:
    rows = comments_with_resolved_anchors(project)
    if not include_resolved:
        rows = [c for c in rows if not c.resolved]
    if open_actions_only:
        rows = [c for c in rows if any(not item.done for item in c.action_items)]
    if audio_removed_only:
        rows = [c for c in rows if c.audio_removed]
    rows.sort(key=lambda c: (c.timeline_start, c.created_at))
    return rows


def get_comment(project: EpisodeProject, comment_id: str) -> TimelineComment:
    for comment in project.comments:
        if comment.id == comment_id:
            return comment
    raise CodedKeyError(f"comment not found: {comment_id}", code="comment_not_found")


def update_comment(
    project: EpisodeProject,
    comment_id: str,
    *,
    body: str | None = None,
    track_ids: list[str] | None = None,
    timeline_start: float | None = None,
    timeline_end: float | None = None,
) -> TimelineComment:
    comment = get_comment(project, comment_id)
    live = resolve_comment_from_anchors(project, comment)
    prev_anchor_key = (list(live.track_ids), live.timeline_start, live.timeline_end)
    if body is not None:
        comment.body = _require_body(body)
        replies = [m for m in comment.time_mentions if m.reply_id is not None]
        own = [m for m in comment.time_mentions if m.reply_id is None]
        comment.time_mentions = (
            extract_comment_time_mentions(project, comment.body, known=own) + replies
        )
    if track_ids is not None:
        comment.track_ids = _validate_tracks(project, track_ids)
    start_val = live.timeline_start if timeline_start is None else timeline_start
    if timeline_start is not None:
        if timeline_start < 0:
            raise CodedValueError("timeline_start must be >= 0", code="invalid_range")
        comment.timeline_start = timeline_start
    else:
        comment.timeline_start = live.timeline_start
    if timeline_end is not None or timeline_start is not None:
        end_val = timeline_end if timeline_end is not None else live.timeline_end
        new_end = _normalize_end(start_val, end_val)
        if start_val != prev_anchor_key[1] or new_end != prev_anchor_key[2]:
            comment.timeline_spans = []
        else:
            comment.timeline_spans = list(live.timeline_spans)
        comment.timeline_end = new_end
    else:
        comment.timeline_end = live.timeline_end
        comment.timeline_spans = list(live.timeline_spans)
    comment.audio_removed = live.audio_removed
    if (list(comment.track_ids), comment.timeline_start, comment.timeline_end) != prev_anchor_key:
        comment.source_anchors = anchor_interval_to_sources(
            project,
            comment.timeline_start,
            comment.timeline_end,
            timeline_spans=comment.timeline_spans,
            track_ids=comment.track_ids,
        )
        comment.anchored_revision = current_project_revision(project)
        comment.audio_removed = False
    comment.updated_at = _now_iso()
    project.comments.sort(key=lambda c: (c.timeline_start, c.created_at))
    return resolve_comment_from_anchors(project, comment)


def resolve_comment(
    project: EpisodeProject,
    comment_id: str,
    *,
    resolved: bool = True,
    by: str,
) -> TimelineComment:
    who = (by or "").strip()
    if not who:
        raise CodedValueError("resolved_by / by is required", code="missing_argument")
    comment = get_comment(project, comment_id)
    comment.resolved = resolved
    if resolved:
        comment.resolved_at = _now_iso()
        comment.resolved_by = who
    else:
        comment.resolved_at = None
        comment.resolved_by = None
    comment.updated_at = _now_iso()
    return resolve_comment_from_anchors(project, comment)


def delete_comment(project: EpisodeProject, comment_id: str) -> bool:
    before = len(project.comments)
    project.comments = [c for c in project.comments if c.id != comment_id]
    return len(project.comments) < before


def set_action_item_done(
    project: EpisodeProject,
    comment_id: str,
    action_id: str,
    *,
    done: bool,
    by: str,
) -> CommentActionItem:
    who = (by or "").strip()
    if not who:
        raise CodedValueError("completed_by / by is required", code="missing_argument")
    comment = get_comment(project, comment_id)
    for item in comment.action_items:
        if item.id == action_id:
            item.done = done
            if done:
                item.completed_at = _now_iso()
                item.completed_by = who
            else:
                item.completed_at = None
                item.completed_by = None
            comment.updated_at = _now_iso()
            return item
    raise CodedKeyError(f"action item not found: {action_id}", code="action_item_not_found")


def add_action_item(
    project: EpisodeProject,
    comment_id: str,
    text: str,
) -> CommentActionItem:
    body = (text or "").strip()
    if not body:
        raise CodedValueError("action item text is required", code="empty_text")
    comment = get_comment(project, comment_id)
    item = CommentActionItem(id=_new_id(), text=body)
    comment.action_items.append(item)
    comment.updated_at = _now_iso()
    return item


def add_reply(
    project: EpisodeProject,
    comment_id: str,
    *,
    body: str,
    author: str,
    reply_id: str | None = None,
) -> CommentReply:
    text = _require_body(body, kind="reply")
    who = (author or "").strip()
    if not who:
        raise CodedValueError("author is required", code="missing_argument")
    comment = get_comment(project, comment_id)
    rid = (reply_id or "").strip() or _new_id()
    if reply_id:
        existing = next((item for item in comment.replies if item.id == rid), None)
        if existing is not None:
            if existing.author != who:
                raise CodedValueError("reply id already exists", code="comment_exists")
            return existing
    reply = CommentReply(
        id=rid,
        body=text,
        author=who,
        created_at=_now_iso(),
    )
    comment.replies.append(reply)
    reply_mentions = extract_comment_time_mentions(project, text, reply_id=reply.id)
    if reply_mentions:
        comment.time_mentions.extend(reply_mentions)
    comment.updated_at = _now_iso()
    return reply


def comments_for_view(project: EpisodeProject) -> list[dict[str, Any]]:
    return [c.model_dump() for c in list_comments(project)]
