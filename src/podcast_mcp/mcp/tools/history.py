from __future__ import annotations

from collections.abc import Callable

from mcp.server import MCPServer

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.document_sync import submit_host_history_command
from podcast_mcp.util.coded_error import CodedValueError


def _history_move_payload(rerender: bool, expected_head_id: str | None) -> dict[str, object]:
    payload: dict[str, object] = {"rerender": rerender}
    if expected_head_id is not None:
        payload["expected_head_id"] = expected_head_id
    return payload


def history_undo(
    project_path: str, rerender: bool = False, expected_head_id: str | None = None
) -> str:
    """Undo the last project mutation; host only by default (an agent is refused actor_not_permitted; with agent review off it may undo only its own head step).

    Pass expected_head_id (history_status_tool's head_id) to undo only the change you
    looked at: if another edit landed since, the call refuses with error_code
    history_stale and nothing changes. Only the audio the move changed goes stale;
    rerender=True also rebuilds the preview. If that fails (rerender_failed or
    merge_conflict) the undo is saved: re-render, don't undo again.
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
    """Redo the last undone project mutation; host only by default (an agent is refused; with agent review off it may redo only its own head step).

    expected_head_id refuses with error_code history_stale unless it is still head_id;
    unlike history_undo, redo does not accept an id that preview renders came after.
    rerender behaves like history_undo's.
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
    """List history entries, the cursor, grouped mutations and saved snapshots.

    history_restore_tool takes a group's entry ids.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(HistoryService(ws).list_entries().model_dump())


def history_status_tool(project_path: str) -> str:
    """Report history cursor, total, undo/redo availability, current label and head_id.

    head_id names the current entry ("root" before any): pass it as expected_head_id.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(HistoryService(ws).status().model_dump())


def history_diff_tool(
    project_path: str,
    from_index: int | None = None,
    to_index: int | None = None,
) -> str:
    """Diff two history indices, showing what changed between them.

    Without indices, the current entry is compared with the one before it. An empty history
    gives an empty diff; with the cursor on the first entry (always so with a single entry)
    that default refuses with history_index_out_of_range. Clips and pending edit decisions are
    reported as added, removed or changed; a re-proposed Tighten hit keeps its id, so moved edges show under changed. summary lists the changes in words.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(HistoryService(ws).diff(from_index=from_index, to_index=to_index).model_dump())


def _restore_payload(
    project_path: str,
    entry_id: str | None,
    snapshot_id: str | None,
    snapshot_name: str | None,
    expected_head_id: str | None,
) -> dict[str, object]:
    if sum(value is not None for value in (entry_id, snapshot_id, snapshot_name)) != 1:
        raise CodedValueError(
            "Pass exactly one target: entry_id, snapshot_id or snapshot_name.",
            code="history_restore_target_required",
        )
    if snapshot_name is not None:
        ws = ProjectWorkspace.open(project_path)
        snapshot_id = HistoryService(ws).snapshot_id_named(snapshot_name)
    target = {"snapshot_id": snapshot_id} if snapshot_id is not None else {"entry_id": entry_id}
    payload: dict[str, object] = {"target": target}
    if expected_head_id is not None:
        payload["expected_head_id"] = expected_head_id
    return payload


def history_restore_tool(
    project_path: str,
    entry_id: str | None = None,
    snapshot_id: str | None = None,
    snapshot_name: str | None = None,
    expected_head_id: str | None = None,
) -> str:
    return to_json(
        submit_host_history_command(
            project_path,
            "RestoreHistory",
            _restore_payload(project_path, entry_id, snapshot_id, snapshot_name, expected_head_id),
            unguarded=expected_head_id is None,
        )
    )


def history_snapshot_save_tool(project_path: str, name: str, entry_id: str | None = None) -> str:
    payload: dict[str, object] = {"name": name}
    if entry_id is not None:
        payload["entry_id"] = entry_id
    return to_json(submit_host_history_command(project_path, "SaveSnapshot", payload))


def history_snapshot_rename_tool(project_path: str, snapshot_id: str, name: str) -> str:
    return to_json(
        submit_host_history_command(
            project_path, "RenameSnapshot", {"snapshot_id": snapshot_id, "name": name}
        )
    )


def history_snapshot_delete_tool(project_path: str, snapshot_id: str) -> str:
    return to_json(
        submit_host_history_command(project_path, "DeleteSnapshot", {"snapshot_id": snapshot_id})
    )


def history_snapshot_undelete_tool(project_path: str, snapshot_id: str) -> str:
    return to_json(
        submit_host_history_command(project_path, "UndeleteSnapshot", {"snapshot_id": snapshot_id})
    )


_DESCRIPTIONS = {
    "history_restore_tool": (
        "Go back to an earlier point: a history entry (entry_id from history_list groups) or a "
        "saved snapshot (snapshot_id or snapshot_name). Adds one new undoable step, so "
        "history_undo returns to the moment before; steps already undone are cleared. Pass "
        "expected_head_id (history_status_tool head_id) to refuse with history_stale if "
        "another edit landed. Refuses history_job_running during a pipeline run or export, "
        "history_restore_target_required unless exactly one target is given, and "
        "history_already_here when nothing would change. Re-render the preview afterwards. "
        "An agent is refused this call at every agent review setting."
    ),
    "history_snapshot_save_tool": (
        "Save the current state (or entry_id's state) as a named snapshot. Snapshots are "
        "bookmarks: they add no step, survive pruning and undo, and names are unique ignoring "
        "case (snapshot_name_taken). An agent may save one."
    ),
    "history_snapshot_rename_tool": (
        "Rename a saved snapshot (history_list snapshots). With agent review required, an "
        "agent's call is held for the host; with agent review off it renames only snapshots "
        "it saved."
    ),
    "history_snapshot_delete_tool": (
        "Delete a saved snapshot. history_snapshot_undelete_tool brings it back for ten minutes. "
        "With agent review required, an agent's call is held for the host; with agent review "
        "off it deletes only snapshots it saved."
    ),
    "history_snapshot_undelete_tool": (
        "Bring back a snapshot deleted in the last ten minutes. An agent's call is held for "
        "the host unless agent review is off."
    ),
}


def register(mcp: MCPServer) -> None:
    """Register history tools on the MCP server."""
    for fn in (
        history_undo,
        history_redo,
        history_list,
        history_status_tool,
        history_diff_tool,
    ):
        mcp.tool()(fn)
    described: tuple[Callable[..., str], ...] = (
        history_restore_tool,
        history_snapshot_save_tool,
        history_snapshot_rename_tool,
        history_snapshot_delete_tool,
        history_snapshot_undelete_tool,
    )
    for tool in described:
        mcp.tool(description=_DESCRIPTIONS[tool.__name__])(tool)
