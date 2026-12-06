"""MCP tools for conversation-align accept gate."""

from __future__ import annotations

from mcp.server import MCPServer

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import AlignAcceptService


def align_status_tool(project_path: str) -> str:
    """Report the conversation-clock alignment acceptance gate status (pending/done/waived)."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(AlignAcceptService(ws).status())


def align_brief_tool(project_path: str) -> str:
    """Return the alignment acceptance brief: what the agent must check before marking done."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(AlignAcceptService(ws).brief())


def align_done_tool(project_path: str, notes: str | None = None) -> str:
    """Mark the conversation-clock alignment acceptance gate done, with optional notes."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(AlignAcceptService(ws).mark_done(notes=notes, source="mcp"))


def align_waive_tool(project_path: str, reason: str) -> str:
    """Waive the alignment acceptance gate with a recorded reason."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(AlignAcceptService(ws).waive(reason=reason, source="mcp"))


def register(mcp: MCPServer) -> None:
    """Register alignment acceptance tools on the MCP server."""
    mcp.tool()(align_status_tool)
    mcp.tool()(align_brief_tool)
    mcp.tool()(align_done_tool)
    mcp.tool()(align_waive_tool)
