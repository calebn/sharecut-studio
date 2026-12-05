"""Document-plane history command handlers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.document_sync.commands import DocumentCommand, TrustedCommandContext
from podcast_mcp.services.document_sync.results import RecordHistoryResult

HISTORY_COMMANDS: frozenset[str] = frozenset(
    {"UndoHistory", "RedoHistory", "GotoHistory", "RecordHistory"}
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
        and command.type in {"UndoHistory", "RedoHistory"}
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


def goto_history(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        HistoryService(ws)
        .goto(int(p["index"]), rerender=bool(p.get("rerender", False)))
        .model_dump(exclude=_host_only_fields(ws))
    )


def record_history(ws: ProjectWorkspace, p: dict[str, Any]) -> RecordHistoryResult:
    return {"id_label": HistoryService(ws).record(str(p.get("label", "manual")))}
