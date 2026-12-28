"""Timeline comment document-command payloads."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from podcast_mcp.edits.comments import COMMENT_BODY_MAX
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.services.document_sync.proposal_payloads import DocumentCommandEnvelope
from podcast_mcp.util.plain_text import PlainText


class AddCommentPayload(BaseModel):
    times_head_id: str | None = None  # as in MoveClips
    timeline_spans: list[RangeInterval] | None = Field(default=None, max_length=1000)
    body: PlainText = Field(max_length=COMMENT_BODY_MAX)
    author: str
    timeline_start: float
    timeline_end: float | None = None
    track_ids: list[str] | None = None
    action_texts: list[str] | None = None
    edit_decision_id: str | None = None


class UpdateCommentPayload(BaseModel):
    comment_id: str
    body: str | None = Field(default=None, max_length=COMMENT_BODY_MAX)
    track_ids: list[str] | None = None
    timeline_start: float | None = None
    timeline_end: float | None = None


class ResolveCommentPayload(BaseModel):
    comment_id: str
    by: str
    resolved: bool = True


class DeleteCommentPayload(BaseModel):
    comment_id: str


class AddReplyPayload(BaseModel):
    times_head_id: str | None = None  # as in MoveClips
    comment_id: str
    body: PlainText = Field(max_length=COMMENT_BODY_MAX)
    author: str


class SetActionDonePayload(BaseModel):
    comment_id: str
    action_id: str
    by: str
    done: bool = True


class AddActionPayload(BaseModel):
    comment_id: str
    text: str


class AddCommentCommand(DocumentCommandEnvelope):
    type: Literal["AddComment"] = "AddComment"
    payload: AddCommentPayload


class UpdateCommentCommand(DocumentCommandEnvelope):
    type: Literal["UpdateComment"] = "UpdateComment"
    payload: UpdateCommentPayload


class ResolveCommentCommand(DocumentCommandEnvelope):
    type: Literal["ResolveComment"] = "ResolveComment"
    payload: ResolveCommentPayload


class DeleteCommentCommand(DocumentCommandEnvelope):
    type: Literal["DeleteComment"] = "DeleteComment"
    payload: DeleteCommentPayload


class AddReplyCommand(DocumentCommandEnvelope):
    type: Literal["AddReply"] = "AddReply"
    payload: AddReplyPayload


class SetActionDoneCommand(DocumentCommandEnvelope):
    type: Literal["SetActionDone"] = "SetActionDone"
    payload: SetActionDonePayload


class AddActionCommand(DocumentCommandEnvelope):
    type: Literal["AddAction"] = "AddAction"
    payload: AddActionPayload
