"""Comments, replies and action items posted through a share link."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from podcast_mcp.services.collaboration import guest_scope
from podcast_mcp.services.collaboration import share_pause as _sp
from podcast_mcp.services.collaboration.frozen_view import (
    sanitize_frozen_comment,
    served_version_id,
)
from podcast_mcp.services.collaboration.share_access import open_share_workspace
from podcast_mcp.services.document import (
    PostOrigin,
)
from podcast_mcp.services.document_sync import (
    TrustedCommandContext,
    authorize_document_command,
    submit_guest_comment_command,
)
from podcast_mcp.services.session_sync import guest_display_name
from podcast_mcp.util.coded_error import (
    CodedValueError,
)

_CLIENT_POST_ID_RE = re.compile(r"[0-9a-f]{32}")


def guest_post_id(row: Mapping[str, Any], value: str | None) -> str | None:
    """Scope a guest's retry key to this share so it can never name another comment.

    A raw client id would let a guest repeat a host comment's id under the host's name
    and read that comment back through the same-author repeat check.
    """
    if value is None:
        return None
    if not _CLIENT_POST_ID_RE.fullmatch(value):
        raise CodedValueError(
            "comment_id and reply_id must be 32 lowercase hex characters",
            code="invalid_argument",
        )
    return f"g-{row['id']}-{value}"


def share_add_comment(
    token: str,
    *,
    body: str,
    author: str,
    timeline_start: float,
    timeline_end: float | None = None,
    timeline_spans: list[dict[str, float]] | None = None,
    edit_decision_id: str | None = None,
    track_ids: list[str] | None = None,
    comment_id: str | None = None,
    times_head_id: str | None = None,
) -> Mapping[str, Any]:
    row, ws = open_share_workspace(token)
    authorize_document_command(row.get("capabilities") or [], "AddComment")
    if edit_decision_id is not None:
        guest_scope.refuse_unseen_edit(ws.project, edit_decision_id)
    stored_id = guest_post_id(row, comment_id)
    who = guest_display_name(author)
    frozen_snap = _sp.snapshot_for_share(row, ws)
    heard = guest_scope.heard_view(frozen_snap)
    if heard is not None:
        track_ids = guest_scope.without_removed_tracks(ws.project, track_ids or [], heard)
    posted = submit_guest_comment_command(
        ws,
        row,
        "AddComment",
        {
            "body": body,
            "author": who,
            "timeline_start": timeline_start,
            "timeline_end": timeline_end,
            "timeline_spans": timeline_spans,
            "edit_decision_id": edit_decision_id,
            "track_ids": track_ids,
            "times_head_id": guest_scope.step_read_at(frozen_snap, times_head_id),
        },
        trusted_context=TrustedCommandContext(
            comment_id=stored_id,
            review_version_id=row["review_version_id"],
            origin=PostOrigin(receipt=stored_id is not None, heard=heard),
        ),
        author=who,
    )
    out = guest_scope.posted_comment(ws.project, posted, heard)
    if frozen_snap is not None:
        return sanitize_frozen_comment(out, served_version_id(row, ws))
    return out


def share_add_reply(
    token: str,
    comment_id: str,
    *,
    body: str,
    author: str,
    reply_id: str | None = None,
    times_head_id: str | None = None,
) -> Mapping[str, Any]:
    row, ws = open_share_workspace(token)
    authorize_document_command(row.get("capabilities") or [], "AddReply")
    if comment_id.startswith("g-") and _CLIENT_POST_ID_RE.fullmatch(comment_id[2:]):
        comment_id = f"g-{row['id']}-{comment_id[2:]}"
    stored_id = guest_post_id(row, reply_id)
    who = guest_display_name(author)
    frozen_snap = _sp.snapshot_for_share(row, ws)
    heard = guest_scope.heard_view(frozen_snap)
    posted = submit_guest_comment_command(
        ws,
        row,
        "AddReply",
        {
            "comment_id": comment_id,
            "body": body,
            "author": who,
            "times_head_id": guest_scope.step_read_at(frozen_snap, times_head_id),
        },
        trusted_context=TrustedCommandContext(
            reply_id=stored_id,
            origin=PostOrigin(receipt=stored_id is not None, heard=heard),
        ),
        author=who,
    )
    return guest_scope.posted_reply(ws.project, posted, heard)


def share_set_action_done(
    token: str,
    comment_id: str,
    action_id: str,
    *,
    done: bool = True,
    by: str = "guest",
) -> Mapping[str, Any]:
    """Toggle a comment action item (requires ``action`` capability)."""
    row, ws = open_share_workspace(token)
    authorize_document_command(row.get("capabilities") or [], "SetActionDone")
    who = guest_display_name(by)
    return submit_guest_comment_command(
        ws,
        row,
        "SetActionDone",
        {
            "comment_id": comment_id,
            "action_id": action_id,
            "done": done,
            "by": who,
        },
        author=who,
    )
