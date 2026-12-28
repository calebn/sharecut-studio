from __future__ import annotations

from podcast_mcp.services.document_sync import payloads_comments
from podcast_mcp.services.document_sync.command_spec import (
    GENERIC_CLI,
    GENERIC_MCP,
    GUI_SENT,
    HOLD,
    NO_GUI_SENDER,
    NOTE_ONLY,
    OWN_COMMENT,
    CommandSpec,
    named,
)
from podcast_mcp.services.document_sync.handlers import comments

COMMENT_COMMAND_SPECS: dict[str, CommandSpec] = {
    "AddComment": CommandSpec(
        payload=payloads_comments.AddCommentPayload,
        handler=comments.add_comment,
        family="comments",
        gui=GUI_SENT,
        mcp=named("add_comment_tool", GENERIC_MCP),
        cli=named("podcast comment add", GENERIC_CLI),
        agent=NOTE_ONLY,
        guest_capability="comment",
    ),
    "UpdateComment": CommandSpec(
        payload=payloads_comments.UpdateCommentPayload,
        handler=comments.update_comment,
        family="comments",
        gui=GUI_SENT,
        mcp=named("update_comment_tool"),
        cli=named("podcast comment update"),
        agent=OWN_COMMENT,
    ),
    "ResolveComment": CommandSpec(
        payload=payloads_comments.ResolveCommentPayload,
        handler=comments.resolve_comment,
        family="comments",
        gui=GUI_SENT,
        mcp=named("resolve_comment_tool"),
        cli=named("podcast comment resolve"),
        agent=HOLD,
    ),
    "DeleteComment": CommandSpec(
        payload=payloads_comments.DeleteCommentPayload,
        handler=comments.delete_comment,
        family="comments",
        gui=GUI_SENT,
        mcp=named("delete_comment_tool", GENERIC_MCP),
        cli=named("podcast comment delete"),
        agent=OWN_COMMENT,
    ),
    "AddReply": CommandSpec(
        payload=payloads_comments.AddReplyPayload,
        handler=comments.add_reply,
        family="comments",
        gui=GUI_SENT,
        mcp=named("add_comment_reply_tool"),
        cli=named("podcast comment reply"),
        agent=NOTE_ONLY,
        guest_capability="reply",
    ),
    "SetActionDone": CommandSpec(
        payload=payloads_comments.SetActionDonePayload,
        handler=comments.set_action_done,
        family="comments",
        gui=GUI_SENT,
        mcp=named("set_comment_action_done_tool"),
        cli=named("podcast comment done"),
        agent=HOLD,
        guest_capability="action",
    ),
    "AddAction": CommandSpec(
        payload=payloads_comments.AddActionPayload,
        handler=comments.add_action,
        family="comments",
        gui=NO_GUI_SENDER,
        mcp=named("add_comment_action_tool", GENERIC_MCP),
        cli=named("podcast comment add-action"),
        agent=NOTE_ONLY,
    ),
}
