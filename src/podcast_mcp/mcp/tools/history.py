from __future__ import annotations

from mcp.server import MCPServer

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.document_sync import submit_host_history_command


def _history_move_payload(rerender: bool, expected_head_id: str | None) -> dict[str, object]:
    payload: dict[str, object] = {"rerender": rerender}
    if expected_head_id is not None:
        payload["expected_head_id"] = expected_head_id
    return payload


def history_undo(
    project_path: str, rerender: bool = False, expected_head_id: str | None = None
) -> str:
    """Undo the last project mutation (timeline, transcript, or settings).

    Pass expected_head_id (history_status_tool's head_id) to undo only the change you
    looked at: if another edit landed since, the call refuses with error_code
    history_stale and nothing changes.
    """
    return to_json(
        submit_host_history_command(
            project_path,
            "UndoHistory",
            _history_move_payload(rerender, expected_head_id),
            unguarded=expected_head_id is None,
        )
    )


def history_redo(
    project_path: str, rerender: bool = False, expected_head_id: str | None = None
) -> str:
    """Redo the last undone project mutation.

    expected_head_id guards it like history_undo (error_code history_stale).
    """
    return to_json(
        submit_host_history_command(
            project_path,
            "RedoHistory",
            _history_move_payload(rerender, expected_head_id),
            unguarded=expected_head_id is None,
        )
    )


def history_list(project_path: str) -> str:
    """List the project's history entries (index, label, mutation type)."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(HistoryService(ws).list_entries().model_dump())


def history_status_tool(project_path: str) -> str:
    """Report history cursor, total, undo/redo availability, and current label."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(HistoryService(ws).status().model_dump())


def history_goto_tool(project_path: str, index: int, rerender: bool = False) -> str:
    """Jump the project state to a history index."""
    return to_json(
        submit_host_history_command(
            project_path,
            "GotoHistory",
            {"index": index, "rerender": rerender},
        )
    )


def history_diff_tool(
    project_path: str,
    from_index: int | None = None,
    to_index: int | None = None,
) -> str:
    """Diff two history indices, showing what changed between them."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(HistoryService(ws).diff(from_index=from_index, to_index=to_index).model_dump())


def history_record(project_path: str, label: str = "manual") -> str:
    """Record a named history checkpoint for the current project state."""
    return to_json(
        submit_host_history_command(
            project_path,
            "RecordHistory",
            {"label": label},
        )
    )


def register(mcp: MCPServer) -> None:
    """Register history tools on the MCP server."""
    for fn in (
        history_undo,
        history_redo,
        history_list,
        history_status_tool,
        history_goto_tool,
        history_diff_tool,
        history_record,
    ):
        mcp.tool()(fn)
