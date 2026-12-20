"""Registry entries for host-only project settings."""

from __future__ import annotations

from podcast_mcp.models.agent_policy import Refuse
from podcast_mcp.services.document_sync import payloads_settings as p
from podcast_mcp.services.document_sync.command_spec import CommandSpec, exempt, named
from podcast_mcp.services.document_sync.handlers import settings

ONLY_THE_HOST = (
    "whether assistants wait for review is the host person's choice, never an assistant's"
)

SETTINGS_COMMAND_SPECS: dict[str, CommandSpec] = {
    "SetAgentReview": CommandSpec(
        payload=p.SetAgentReviewPayload,
        handler=settings.set_agent_review,
        host_only_reason="the setting belongs to the host person; a share link never changes it",
        gui=exempt("no Studio control sends it yet; the host switches it from the command line"),
        mcp=exempt("an assistant never changes whether it waits for the host"),
        cli=named("podcast episode set-agent-review"),
        generic_refusal="only the host person changes it, with `podcast episode set-agent-review`",
        agent=Refuse(ONLY_THE_HOST),
    ),
}
