"""CommentService - timeline review comments via ProjectWorkspace.mutate."""

from __future__ import annotations

import builtins
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from podcast_mcp.edits.comment_anchors import resolve_comment_from_anchors
from podcast_mcp.edits.comment_versions import (
    anchor_reply_to_heard,
    anchor_to_heard,
    heard_episode,
)
from podcast_mcp.edits.comments import (
    add_action_item,
    add_comment,
    add_reply,
    delete_comment,
    get_comment,
    list_comments,
    resolve_comment,
    set_action_item_done,
    update_comment,
)
from podcast_mcp.edits.timeline_moves import TimelineMove
from podcast_mcp.models.editorial import RangeInterval, TimelineComment
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.project.history.episode_at import Past
from podcast_mcp.project.history.moves import way_back
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.comment_results import (
    CommentActionItemResult,
    CommentDeletedResult,
    CommentReplyResult,
)
from podcast_mcp.util.coded_error import CodedKeyError


class PostOrigin(NamedTuple):
    """Where a comment or reply comes from, beyond its own fields."""

    receipt: bool = False
    """Remember the id, so that a repeat after a deletion is refused."""
    heard: Mapping[str, Any] | None = None
    """The ``ProjectView`` the guest hears, when their link does not play the live edit."""
    times_head_id: str | None = None
    """The step of History that its times were read at, when it is not the one of ``heard``.
    Edits made since take them along."""


class CommentService:
    def __init__(self, ws: ProjectWorkspace) -> None:
        self.ws = ws

    def _seen(
        self, now: EpisodeProject, origin: PostOrigin
    ) -> tuple[EpisodeProject, Sequence[TimelineMove]] | None:
        """The episode that a post's times were read on; None when that is *now*.

        A step that was undone and edited over has no clips left in History. Its seconds are those
        of the show before it once the moves are applied that lead back there.
        """
        if origin.times_head_id is not None:
            past = Past(self.ws.history(), now)
            seen = past.episode(origin.times_head_id)
            if seen is not None:
                return None if seen is now else (seen, ())
            back = way_back(now.history, origin.times_head_id)
            if back is not None and (before := past.episode(back[0])) is not None:
                return before, back[1]
        return None if origin.heard is None else (heard_episode(now, origin.heard), ())

    def list(
        self,
        *,
        include_resolved: bool = True,
        open_actions_only: bool = False,
        audio_removed_only: bool = False,
    ) -> builtins.list[TimelineComment]:
        return list_comments(
            self.ws.project,
            include_resolved=include_resolved,
            open_actions_only=open_actions_only,
            audio_removed_only=audio_removed_only,
        )

    def get(self, comment_id: str) -> TimelineComment:
        return resolve_comment_from_anchors(
            self.ws.project, get_comment(self.ws.project, comment_id)
        )

    def add(
        self,
        *,
        body: str,
        author: str,
        timeline_start: float,
        timeline_end: float | None = None,
        track_ids: builtins.list[str] | None = None,
        action_texts: builtins.list[str] | None = None,
        edit_decision_id: str | None = None,
        timeline_spans: builtins.list[RangeInterval] | None = None,
        comment_id: str | None = None,
        review_version_id: str | None = None,
        origin: PostOrigin | None = None,
    ) -> TimelineComment:
        origin = origin or PostOrigin()

        def mutate(p: EpisodeProject) -> TimelineComment:
            comment = add_comment(
                p,
                body=body,
                author=author,
                timeline_start=timeline_start,
                timeline_end=timeline_end,
                timeline_spans=timeline_spans,
                track_ids=track_ids,
                action_texts=action_texts,
                edit_decision_id=edit_decision_id,
                comment_id=comment_id,
                review_version_id=review_version_id,
            )
            if (seen := self._seen(p, origin)) is not None:
                comment = anchor_to_heard(p, comment, *seen)
            if origin.receipt:
                p.document_sync.guest_post_receipts[f"comment:{comment.id}"] = True
            return comment

        return self.ws.mutate("before add comment", "after add comment", mutate)

    def update(
        self,
        comment_id: str,
        *,
        body: str | None = None,
        track_ids: builtins.list[str] | None = None,
        timeline_start: float | None = None,
        timeline_end: float | None = None,
    ) -> TimelineComment:
        def mutate(p: EpisodeProject) -> TimelineComment:
            comment = update_comment(
                p,
                comment_id,
                body=body,
                track_ids=track_ids,
                timeline_start=timeline_start,
                timeline_end=timeline_end,
            )
            return comment

        return self.ws.mutate("before update comment", "after update comment", mutate)

    def resolve(
        self,
        comment_id: str,
        *,
        by: str,
        resolved: bool = True,
    ) -> TimelineComment:
        def mutate(p: EpisodeProject) -> TimelineComment:
            comment = resolve_comment(p, comment_id, resolved=resolved, by=by)
            return comment

        label = "resolve" if resolved else "unresolve"
        return self.ws.mutate(
            f"before {label} comment",
            f"after {label} comment",
            mutate,
        )

    def delete(self, comment_id: str) -> CommentDeletedResult:
        def mutate(p: EpisodeProject) -> CommentDeletedResult:
            ok = delete_comment(p, comment_id)
            if not ok:
                raise CodedKeyError(f"comment not found: {comment_id}", code="comment_not_found")
            return CommentDeletedResult(deleted=True, id=comment_id)

        return self.ws.mutate("before delete comment", "after delete comment", mutate)

    def set_action_done(
        self,
        comment_id: str,
        action_id: str,
        *,
        done: bool,
        by: str,
    ) -> CommentActionItemResult:
        def mutate(p: EpisodeProject) -> CommentActionItemResult:
            item = set_action_item_done(p, comment_id, action_id, done=done, by=by)
            return CommentActionItemResult(comment_id=comment_id, action_item=item)

        return self.ws.mutate(
            "before comment action done",
            "after comment action done",
            mutate,
        )

    def add_action(self, comment_id: str, text: str) -> CommentActionItemResult:
        def mutate(p: EpisodeProject) -> CommentActionItemResult:
            item = add_action_item(p, comment_id, text)
            return CommentActionItemResult(comment_id=comment_id, action_item=item)

        return self.ws.mutate(
            "before add comment action",
            "after add comment action",
            mutate,
        )

    def add_reply(
        self,
        comment_id: str,
        *,
        body: str,
        author: str,
        reply_id: str | None = None,
        origin: PostOrigin | None = None,
    ) -> CommentReplyResult:
        origin = origin or PostOrigin()

        def mutate(p: EpisodeProject) -> CommentReplyResult:
            reply = add_reply(p, comment_id, body=body, author=author, reply_id=reply_id)
            if (seen := self._seen(p, origin)) is not None:
                anchor_reply_to_heard(p, get_comment(p, comment_id), reply, *seen)
            if origin.receipt:
                p.document_sync.guest_post_receipts[f"reply:{reply.id}"] = True
            resolved = resolve_comment_from_anchors(p, get_comment(p, comment_id))
            return CommentReplyResult(
                comment_id=comment_id,
                reply=reply,
                time_mentions=[m for m in resolved.time_mentions if m.reply_id == reply.id],
            )

        return self.ws.mutate(
            "before add comment reply",
            "after add comment reply",
            mutate,
        )
