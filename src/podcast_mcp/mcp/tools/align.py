"""MCP tools for conversation-align accept gate."""

from __future__ import annotations

from typing import Literal

from mcp.server import MCPServer

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import AlignAcceptService
from podcast_mcp.services.document_sync import submit_gate_stamp


def align_status_tool(project_path: str) -> str:
    """Report the conversation-clock alignment acceptance gate status (pending/done/waived)."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(AlignAcceptService(ws).status())


def align_brief_tool(project_path: str) -> str:
    """Return the alignment acceptance brief: what the agent must check before marking done."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(AlignAcceptService(ws).brief())


def _stamp_align(project_path: str, status: Literal["done", "waived"], text: str | None) -> str:
    gate = AlignAcceptService(ProjectWorkspace.open(project_path))
    return to_json(submit_gate_stamp(gate, status, text))


def align_done_tool(project_path: str, notes: str | None = None) -> str:
    """Mark the conversation-clock alignment acceptance gate done, with optional notes.

    An agent's call is held for the host while agent review is required (the default): the gate stays closed
    until the host approves, so stop and wait, do not retry. At `off` it applies as one History step.
    """
    return _stamp_align(project_path, "done", notes)


def align_waive_tool(project_path: str, reason: str) -> str:
    """Waive the alignment acceptance gate with a recorded reason.

    An agent's call is held for the host while agent review is required (the default): the gate stays closed
    until the host approves, so stop and wait, do not retry. At `off` it applies as one History step.
    """
    return _stamp_align(project_path, "waived", reason)


def register(mcp: MCPServer) -> None:
    """Register alignment acceptance tools on the MCP server."""
    mcp.tool()(align_status_tool)
    mcp.tool()(align_brief_tool)
    mcp.tool()(align_done_tool)
    mcp.tool()(align_waive_tool)
