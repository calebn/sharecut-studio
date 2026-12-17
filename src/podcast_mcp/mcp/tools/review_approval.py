"""Host MCP tools for live review approval status and clearing."""

from __future__ import annotations

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import LiveApprovalService


def review_approval_status_tool(project_path: str) -> str:
    """Read live episode approval status across active unpinned review links.

    Returns aggregate status (``none``, ``approved``, or ``changed_since_approved``),
    the current ``edit_head_id``, counts, and each active reviewer's live approval
    entry. Approvals never block host edits or export.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(LiveApprovalService.host_status(ws))


def clear_review_approval_tool(project_path: str, share_id: str = "") -> str:
    """Clear one reviewer's live approval (by ``share_id``) or all live approvals.

    Clearing does not mutate the episode project or undo history and broadcasts
    the updated status to connected Studio tabs.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(LiveApprovalService.host_clear(ws, share_id=share_id or None))
