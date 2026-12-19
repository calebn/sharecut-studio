from __future__ import annotations

from pydantic import BaseModel


class CommentActionItem(BaseModel):
    id: str
    text: str
    done: bool = False
    completed_at: str | None = None
    completed_by: str | None = None


class CommentReply(BaseModel):
    """Flat reply under a timeline comment (v1; no nested parent_reply_id)."""

    id: str
    body: str
    author: str
    created_at: str
