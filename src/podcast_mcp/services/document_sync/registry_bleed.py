"""Bleed and per-clip auto-reduction specs for the document command registry."""

from __future__ import annotations

from podcast_mcp.services.collaboration import ReviewRole
from podcast_mcp.services.document_sync import payloads as p
from podcast_mcp.services.document_sync.command_spec import (
    HOLD,
    NO_GUI_SENDER,
    CommandSpec,
    named,
)
from podcast_mcp.services.document_sync.handlers import edits

BLEED_COMMAND_SPECS: dict[str, CommandSpec] = {
    "SetClipAutoReduction": CommandSpec(
        payload=p.SetClipAutoReductionPayload,
        handler=edits.set_clip_auto_reduction,
        guest=ReviewRole.EDITOR,
        gui=NO_GUI_SENDER,
        mcp=named("set_clip_auto_reduction_tool"),
        cli=named("podcast edit set-clip-auto-reduction"),
        agent=HOLD,
    ),
}
