"""Host MCP tools for live review approval status and clearing."""

from __future__ import annotations

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import LiveApprovalService


def review_approval_status_tool(project_path: str) -> str:
    """Read episode approval status across active live and pinned review links.

    Returns aggregate status (``none``, ``approved``, or ``changed_since_approved``),
    the current ``edit_head_id``, counts, source-term ``changed_bands`` (including
    per-track ``<track>: level/FX changed`` diffs), and each active reviewer's
    approval entry. Approvals never block host edits or export.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(LiveApprovalService.host_status(ws))


def clear_review_approval_tool(project_path: str, share_id: str = "") -> str:
    """Clear one reviewer's approval (by ``share_id``) or all review approvals.

    Clearing writes no History step, Undo cannot restore an approval, and the
    updated status is broadcast to connected Studio tabs.

    At agent review `required` (the default) an assistant's call waits for the host: the reply is `pending_host_approval` and nothing changes until the host approves, so stop and do not retry.
    """
    from podcast_mcp.services.document_sync import submit_host_command_result

    ws = ProjectWorkspace.open(project_path)
    approvals = LiveApprovalService.active_approvals(ws, share_id)
    if not approvals:
        return to_json({**LiveApprovalService.host_status(ws), "cleared": 0})
    result = submit_host_command_result(
        project_path, "ClearReviewApproval", {"approvals": approvals}, client_id="mcp:host"
    )
    ws = ProjectWorkspace.open(project_path)
    return to_json({**LiveApprovalService.host_status(ws), "cleared": result["cleared"]})
