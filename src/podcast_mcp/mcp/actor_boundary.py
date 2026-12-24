from __future__ import annotations

from typing import Any

from podcast_mcp.models.actor import AgentSlug, HostAgent, acting_as, parse_agent_slug, peek_actor
from podcast_mcp.services.document_sync import actor_class
from podcast_mcp.util.coded_error import CodedPermissionError
from podcast_mcp.util.mcp_call_tool import CallNext, wrap_call_tool

MCP_CLIENT_ID = "mcp-agent"
AGENT_HEADER = "X-Sharecut-Agent"


def agent_slug_from_context(context: Any) -> AgentSlug:
    try:
        headers = context.headers
        raw = headers.get(AGENT_HEADER) if headers is not None else None
        if not raw or not raw.strip():
            raw = context.session.client_params.client_info.name
    except (AttributeError, LookupError, ValueError):
        raw = None
    return parse_agent_slug(raw)


def refuse_host_agent(tool: str, instead: str = "an agent proposes instead") -> None:
    actor = peek_actor()
    if isinstance(actor, HostAgent) and actor_class(actor) == "host_agent":
        raise CodedPermissionError(
            f"{tool} is the host's to run; {instead}", code="actor_not_permitted"
        )


def install_actor_boundary(server: Any) -> None:
    if getattr(server, "_podcast_actor_boundary_installed", False):
        return

    async def around(
        name: str, arguments: dict[str, Any], context: Any, call_next: CallNext
    ) -> Any:
        with acting_as(HostAgent(agent_slug_from_context(context), MCP_CLIENT_ID)):
            return await call_next(arguments)

    wrap_call_tool(server, around)
    server._podcast_actor_boundary_installed = True
