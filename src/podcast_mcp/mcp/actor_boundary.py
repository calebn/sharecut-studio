from __future__ import annotations

from typing import Any

from podcast_mcp.models.actor import DEFAULT_AGENT_SLUG, HostAgent, acting_as
from podcast_mcp.util.mcp_call_tool import CallNext, wrap_call_tool

MCP_CLIENT_ID = "mcp-agent"


def install_actor_boundary(server: Any) -> None:
    if getattr(server, "_podcast_actor_boundary_installed", False):
        return

    async def around(
        name: str, arguments: dict[str, Any], context: Any, call_next: CallNext
    ) -> Any:
        with acting_as(HostAgent(DEFAULT_AGENT_SLUG, MCP_CLIENT_ID)):
            return await call_next(arguments)

    wrap_call_tool(server, around)
    server._podcast_actor_boundary_installed = True
