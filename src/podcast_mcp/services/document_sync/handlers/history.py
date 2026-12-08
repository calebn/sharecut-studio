"""Document-plane history command handlers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.history.manager import RESTORE_OPERATION
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.document_sync.commands import DocumentCommand, TrustedCommandContext

HISTORY_COMMANDS: frozenset[str] = frozenset(
    {
        "UndoHistory",
        "RedoHistory",
        "RestoreHistory",
        "SaveSnapshot",
        "RenameSnapshot",
        "DeleteSnapshot",
        "UndeleteSnapshot",
    }
)
UNGUARDED_HISTORY_MOVES: frozenset[str] = frozenset(
    {"UndoHistory", "RedoHistory", "RestoreHistory"}
)


def _host_only_fields(ws: ProjectWorkspace) -> set[str]:
    """``guest_step`` tells the host a guest's step moved; a guest's own reply never carries it."""
    return {"guest_step"} if ws.share_author is not None else set()


def resolve_unguarded_history_command(
    command: DocumentCommand,
    project: EpisodeProject,
    trusted_context: TrustedCommandContext,
) -> DocumentCommand:
    """Fill ``expected_head_id`` from the adopted project for trusted unguarded MCP/CLI moves."""
    if (
        trusted_context.allow_unguarded_history_move
        and command.type in UNGUARDED_HISTORY_MOVES
        and command.payload.get("expected_head_id") is None
    ):
        return replace(
            command,
            payload={**command.payload, "expected_head_id": project.history.head_id()},
        )
    return command


def undo_history(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        HistoryService(ws)
        .undo(rerender=bool(p.get("rerender", False)), expected_head_id=str(p["expected_head_id"]))
        .model_dump(exclude=_host_only_fields(ws))
    )


def redo_history(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        HistoryService(ws)
        .redo(rerender=bool(p.get("rerender", False)), expected_head_id=str(p["expected_head_id"]))
        .model_dump(exclude=_host_only_fields(ws))
    )


def restore_history(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    svc = HistoryService(ws)
    target = p["target"]
    with ws.transaction() as project:
        plan = svc.plan_restore(
            project,
            entry_id=target.get("entry_id"),
            snapshot_id=target.get("snapshot_id"),
            expected_head_id=str(p["expected_head_id"]),
        )
        ws.mutate(
            f"before {plan.label}",
            f"after {plan.label}",
            plan.apply,
            operation=RESTORE_OPERATION,
            params=dict(plan.params),
        )
    return svc.restored(plan).model_dump()


def save_snapshot(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return HistoryService(ws).save_snapshot(str(p["name"]), entry_id=p.get("entry_id")).model_dump()


def rename_snapshot(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return HistoryService(ws).rename_snapshot(str(p["snapshot_id"]), str(p["name"])).model_dump()


def delete_snapshot(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return HistoryService(ws).delete_snapshot(str(p["snapshot_id"])).model_dump()


def undelete_snapshot(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return HistoryService(ws).undelete_snapshot(str(p["snapshot_id"])).model_dump()
