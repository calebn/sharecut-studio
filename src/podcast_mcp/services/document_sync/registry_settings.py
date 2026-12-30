"""Registry entries for host-only project settings."""

from __future__ import annotations

from podcast_mcp.models.agent_policy import Refuse
from podcast_mcp.models.irreversible import Effect
from podcast_mcp.services.document_sync import payloads_settings as p
from podcast_mcp.services.document_sync.command_spec import (
    GENERIC_MCP,
    GUI_SENT,
    HOLD,
    CommandSpec,
    exempt,
    named,
)
from podcast_mcp.services.document_sync.command_summary import describe_set_room_tone_extract
from podcast_mcp.services.document_sync.handlers import settings

ONLY_THE_HOST = (
    "whether assistants wait for review is the host person's choice, never an assistant's"
)

SETTINGS_COMMAND_SPECS: dict[str, CommandSpec] = {
    "SetAgentReview": CommandSpec(
        payload=p.SetAgentReviewPayload,
        handler=settings.set_agent_review,
        host_only_reason="the setting belongs to the host person; a share link never changes it",
        gui=GUI_SENT,
        mcp=exempt("an assistant never changes whether it waits for the host"),
        cli=named("podcast episode set-agent-review"),
        generic_refusal="only the host person changes it, with `podcast episode set-agent-review`",
        agent=Refuse(ONLY_THE_HOST),
    ),
    "SetRoomToneExtract": CommandSpec(
        payload=p.SetRoomToneExtractPayload,
        handler=settings.set_room_tone_extract,
        host_only_reason="how the host's pipeline runs is the host's choice; a share link never changes it",
        gui=exempt("the GUI saves it through PUT /api/pipeline/config, which submits this command"),
        mcp=named(GENERIC_MCP),
        cli=named("podcast episode set-room-tone-extract"),
        agent=HOLD,
        loses=Effect.NO_STEP,
        describe=describe_set_room_tone_extract,
    ),
}
