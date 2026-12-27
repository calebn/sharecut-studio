"""Registry entries for Deliver and podcast-listing commands."""

from __future__ import annotations

from podcast_mcp.services.collaboration import ReviewRole
from podcast_mcp.services.document_sync import payloads as p
from podcast_mcp.services.document_sync.command_spec import (
    GENERIC_CLI,
    GENERIC_MCP,
    GUI_SENT,
    HOLD,
    NO_GUI_SENDER,
    CommandSpec,
    named,
)
from podcast_mcp.services.document_sync.command_summary import describe_set_feed_show
from podcast_mcp.services.document_sync.handlers import deliver, feed

DELIVER_COMMAND_SPECS: dict[str, CommandSpec] = {
    "SetFeedField": CommandSpec(
        payload=p.SetFeedFieldPayload,
        handler=feed.set_feed_field,
        guest=ReviewRole.EDITOR,
        gui=GUI_SENT,
        mcp=named("feed_set"),
        cli=named("podcast feed set"),
        agent=HOLD,
    ),
    "ClearFeedField": CommandSpec(
        payload=p.ClearFeedFieldPayload,
        handler=feed.clear_feed_field,
        guest=ReviewRole.EDITOR,
        gui=GUI_SENT,
        mcp=named("feed_unset"),
        cli=named("podcast feed unset"),
        agent=HOLD,
    ),
    "SetFeedShow": CommandSpec(
        payload=p.SetFeedShowPayload,
        handler=feed.set_feed_show,
        host_only_reason="links an episode to a show in the host's own show store",
        generic_refusal=(
            "resolve the show through feed_set/feed_unset with field show (creating one is the "
            "host's), "
            "or podcast feed set/unset show"
        ),
        gui=NO_GUI_SENDER,
        mcp=named("feed_set", "feed_unset"),
        cli=named("podcast feed set", "podcast feed unset"),
        agent=HOLD,
        describe=describe_set_feed_show,
    ),
    "SetDeliverSkip": CommandSpec(
        payload=p.SetDeliverSkipPayload,
        handler=deliver.set_deliver_skip,
        guest=ReviewRole.EDITOR,
        gui=GUI_SENT,
        mcp=named(GENERIC_MCP),
        cli=named(GENERIC_CLI),
        agent=HOLD,
    ),
}
