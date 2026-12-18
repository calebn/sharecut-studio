from __future__ import annotations

from collections.abc import Iterable

from podcast_mcp.models.actor import (
    DEFAULT_AGENT_SLUG,
    HTTP_AGENT_SLUG,
    AgentSlug,
    Guest,
    HostAgent,
    HostPerson,
    System,
)

HOST_PERSON = HostPerson("studio", "test")
CLI_PERSON = HostPerson("cli", "test")
HOST_AGENT = HostAgent(DEFAULT_AGENT_SLUG, "mcp-agent")
HTTP_AGENT = HostAgent(HTTP_AGENT_SLUG, "test")
NAMED_AGENT = HostAgent(AgentSlug("test"), "mcp-agent")
SYSTEM = System()


def guest_actor(
    capabilities: Iterable[str], author: str | None = None, *, client_id: str = "test"
) -> Guest:
    share_id = author.removeprefix("share:") if author else "test-share"
    return Guest(share_id, client_id, frozenset(capabilities))
