from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, model_serializer

from podcast_mcp.models.comment_anchors import CommentTimeMention
from podcast_mcp.models.episode import CommentActionItem, CommentReply


class _CommentResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CommentDeletedResult(_CommentResult):
    deleted: bool
    id: str


class CommentActionItemResult(_CommentResult):
    comment_id: str
    action_item: CommentActionItem


def _omit_empty_time_mentions(
    result: CommentReplyResult, handler: SerializerFunctionWrapHandler
) -> dict[str, Any]:
    data: dict[str, Any] = handler(result)
    if not result.time_mentions:
        data.pop("time_mentions", None)
    return data


class CommentReplyResult(_CommentResult):
    comment_id: str
    reply: CommentReply
    time_mentions: list[CommentTimeMention] = Field(default_factory=list)

    _serialize_reply_result = model_serializer(mode="wrap")(
        lambda self, handler: _omit_empty_time_mentions(self, handler)
    )
