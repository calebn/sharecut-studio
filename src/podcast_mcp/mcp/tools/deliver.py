"""Deliver status MCP tools."""

from __future__ import annotations

from mcp.server import MCPServer

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import DeliverService


def deliver_status_tool(project_path: str) -> str:
    """Read the Deliver stage rows, per-episode skip list, and Next output."""
    view = DeliverService(ProjectWorkspace.open(project_path)).status(role="host")
    return to_json(view.model_dump())


def register(mcp: MCPServer) -> None:
    """Register Deliver tools on the MCP server."""
    mcp.tool()(deliver_status_tool)
