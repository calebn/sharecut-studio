from __future__ import annotations

from mcp.server import MCPServer

from podcast_mcp.export.held_exports import clips_request
from podcast_mcp.export.names import ExportFilesExistError
from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.models.actor import must_ask
from podcast_mcp.models.irreversible import Effect
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import ClipService
from podcast_mcp.services.document_sync import submit_host_command_result


def propose_social_clips_tool(
    project_path: str,
    platform: str | None = None,
    max_clips: int | None = None,
) -> str:
    """Propose short-form social clips for a platform, limited to max_clips.

    A rerun keeps approved and manually added clips and replaces the rest.
    """
    result = submit_host_command_result(
        project_path,
        "ProposeSocialClips",
        {"platform": platform, "max_clips": max_clips},
    )
    ids = list(result.get("ids") or [])
    if not ids:
        return to_json([])
    ws = ProjectWorkspace.open(project_path)
    by_id = {c.id: c for c in ws.project.social_clip_candidates}
    return to_json([by_id[cid].model_dump() for cid in ids if cid in by_id])


def list_social_clips_tool(
    project_path: str,
    approved: bool | None = None,
) -> str:
    """List proposed social clips, optionally filtered by approved status."""
    ws = ProjectWorkspace.open(project_path)
    clips = ClipService(ws).list(approved=approved)
    return to_json([c.model_dump() for c in clips])


def approve_social_clips_tool(project_path: str, ids: list[str]) -> str:
    """Approve social clips by id. Host only: an agent call is refused."""
    result = submit_host_command_result(project_path, "ApproveSocialClips", {"ids": ids})
    return f"Approved {result.get('approved', len(ids))} clip(s)"


def reject_social_clips_tool(project_path: str, ids: list[str]) -> str:
    """Reject social clips by id.

    At agent review `off` (the default) an agent may reject only unapproved clips it created
    (others, and any call from an unnamed agent: ``actor_not_permitted``). At `required` the
    call is held for the host.
    """
    result = submit_host_command_result(project_path, "RejectSocialClips", {"ids": ids})
    return f"Rejected {result.get('rejected', len(ids))} clip(s)"


def social_clip_report_tool(project_path: str) -> str:
    """Return a Markdown listing of social clip candidates."""
    ws = ProjectWorkspace.open(project_path)
    return ClipService(ws).report()


def export_social_clips_tool(project_path: str, ids: list[str] | None = None) -> str:
    """Export specified clips, or all approved and non-review-required drafts when IDs are omitted.

    At either agent review setting an assistant's call writes new files at
    once. If any file it would write is already there, the whole call waits: the reply is
    ``pending_host_approval``, nothing is written until the host approves it in Studio, so stop
    and do not retry. Ask for new clips in a separate call.
    """
    ws = ProjectWorkspace.open(project_path)
    try:
        return to_json(
            ClipService(ws).export(ids, replaceable=() if must_ask(Effect.REPLACE_FILE) else None)
        )
    except ExportFilesExistError:
        request = clips_request(ws.project, ids)
    return to_json(
        submit_host_command_result(project_path, "ExportSocialClips", request, client_id="mcp:host")
    )


def register(mcp: MCPServer) -> None:
    """Register social clip tools on the MCP server."""
    for fn in (
        propose_social_clips_tool,
        list_social_clips_tool,
        approve_social_clips_tool,
        reject_social_clips_tool,
        social_clip_report_tool,
        export_social_clips_tool,
    ):
        mcp.tool()(fn)
