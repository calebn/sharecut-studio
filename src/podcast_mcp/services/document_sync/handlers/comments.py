"""Document-plane comment command handlers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from typing_extensions import TypedDict

from podcast_mcp.edits.comment_anchors import resolve_comment_from_anchors
from podcast_mcp.models import EpisodeProject, TimelineComment
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    CommentContext,
    CommentReplyResult,
    CommentService,
    PostOrigin,
)
from podcast_mcp.services.document_sync.commands import DocumentCommand, TrustedCommandContext
from podcast_mcp.util.coded_error import CodedValueError


def add_comment(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    origin = p.get("_origin") or PostOrigin()
    return (
        CommentService(ws)
        .add(
            body=p["body"],
            author=p["author"],
            timeline_start=float(p["timeline_start"]),
            timeline_end=p.get("timeline_end"),
            track_ids=p.get("track_ids"),
            action_texts=p.get("action_texts"),
            context=CommentContext(
                timeline_spans=[
                    RangeInterval.model_validate(r) for r in p.get("timeline_spans") or []
                ],
                edit_decision_id=p.get("edit_decision_id"),
                comment_id=p.get("_comment_id"),
                review_version_id=p.get("_review_version_id"),
            ),
            origin=origin._replace(times_head_id=p.get("times_head_id")),
        )
        .model_dump()
    )


def update_comment(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        CommentService(ws)
        .update(
            p["comment_id"],
            body=p.get("body"),
            track_ids=p.get("track_ids"),
            timeline_start=p.get("timeline_start"),
            timeline_end=p.get("timeline_end"),
        )
        .model_dump()
    )


def resolve_comment(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        CommentService(ws)
        .resolve(
            p["comment_id"],
            by=p["by"],
            resolved=bool(p.get("resolved", True)),
        )
        .model_dump()
    )


def delete_comment(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return CommentService(ws).delete(p["comment_id"]).model_dump()


def add_reply(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    origin = p.get("_origin") or PostOrigin()
    return (
        CommentService(ws)
        .add_reply(
            p["comment_id"],
            body=p["body"],
            author=p["author"],
            reply_id=p.get("_reply_id"),
            origin=origin._replace(times_head_id=p.get("times_head_id")),
        )
        .model_dump()
    )


def set_action_done(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        CommentService(ws)
        .set_action_done(
            p["comment_id"],
            p["action_id"],
            done=bool(p.get("done", True)),
            by=p["by"],
        )
        .model_dump()
    )


def add_action(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return CommentService(ws).add_action(p["comment_id"], p["text"]).model_dump()


def attach_guest_comment_context(
    command_type: str,
    payload: dict[str, Any],
    trusted_context: TrustedCommandContext,
) -> None:
    if command_type == "AddComment":
        if trusted_context.comment_id is not None:
            payload["_comment_id"] = trusted_context.comment_id
        if trusted_context.review_version_id is not None:
            payload["_review_version_id"] = trusted_context.review_version_id
        if trusted_context.origin is not None:
            payload["_origin"] = trusted_context.origin
    elif command_type == "AddReply":
        if trusted_context.reply_id is not None:
            payload["_reply_id"] = trusted_context.reply_id
        if trusted_context.origin is not None:
            payload["_origin"] = trusted_context.origin


def guest_comment_repeat(
    project: EpisodeProject,
    command: DocumentCommand,
    trusted_context: TrustedCommandContext,
) -> TimelineComment | CommentReplyResult | None:
    """Resolve an idempotent guest comment/reply retry under the project lock.

    Returns the existing comment/reply when the same author repeats an active retry key,
    raises ``comment_exists`` when another author/parent collides or when a receipt shows
    the key was already posted and later deleted/undone, and returns ``None`` for a new post.
    """
    if command.type == "AddComment" and trusted_context.comment_id is not None:
        stored_id = trusted_context.comment_id
        prior = next((c for c in project.comments if c.id == stored_id), None)
        if prior is not None:
            if prior.author != command.payload["author"]:
                raise CodedValueError("comment id already exists", code="comment_exists")
            return prior
        if f"comment:{stored_id}" in project.document_sync.guest_post_receipts:
            raise CodedValueError("This comment was already posted", code="comment_exists")
    elif command.type == "AddReply" and trusted_context.reply_id is not None:
        stored_id = trusted_context.reply_id
        comment_id = command.payload["comment_id"]
        who = command.payload["author"]
        for parent in project.comments:
            prior_reply = next((r for r in parent.replies if r.id == stored_id), None)
            if prior_reply is None:
                continue
            if prior_reply.author != who or parent.id != comment_id:
                raise CodedValueError("reply id already exists", code="comment_exists")
            resolved_parent = resolve_comment_from_anchors(project, parent)
            return CommentReplyResult(
                comment_id=comment_id,
                reply=prior_reply,
                time_mentions=[
                    m for m in resolved_parent.time_mentions if m.reply_id == prior_reply.id
                ],
            )
        if f"reply:{stored_id}" in project.document_sync.guest_post_receipts:
            raise CodedValueError("This reply was already posted", code="comment_exists")
    return None


class GuestRepeatCommandWire(TypedDict):
    command_id: str
    client_id: str
    client_seq: int | None
    role: str
    type: str
    payload: dict[str, Any]
    server_seq: int


class GuestRepeatReply(TypedDict):
    ok: Literal[True]
    type: Literal["Applied"]
    command: GuestRepeatCommandWire
    server_seq: int
    idempotent: Literal[True]


def guest_repeat_reply(
    command: DocumentCommand,
    repeat: TimelineComment | CommentReplyResult,
    seq: int,
) -> GuestRepeatReply:
    """Build the idempotent Applied reply for a repeated guest comment or reply."""
    return {
        "ok": True,
        "type": "Applied",
        "command": {
            "command_id": command.command_id,
            "client_id": command.client_id,
            "client_seq": command.client_seq,
            "role": command.role,
            "type": command.type,
            "payload": {**command.payload, "result": repeat.model_dump()},
            "server_seq": seq,
        },
        "server_seq": seq,
        "idempotent": True,
    }
