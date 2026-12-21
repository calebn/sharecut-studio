from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_serializer

from podcast_mcp.models.comment_anchors import CommentTimeMention, omit_reply_time_mentions
from podcast_mcp.models.comment_parts import CommentActionItem, CommentReply


class _CommentResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CommentDeletedResult(_CommentResult):
    deleted: bool
    id: str


class CommentActionItemResult(_CommentResult):
    comment_id: str
    action_item: CommentActionItem


class CommentReplyResult(_CommentResult):
    comment_id: str
    reply: CommentReply
    time_mentions: list[CommentTimeMention] = Field(default_factory=list)

    _serialize_reply_result = model_serializer(mode="wrap")(
        lambda self, handler: omit_reply_time_mentions(self, handler)
    )
