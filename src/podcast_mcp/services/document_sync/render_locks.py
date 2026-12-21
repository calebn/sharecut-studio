"""The render lock a command takes before the project lock (lock order, #482)."""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.util.project_state import REQUEST_RENDER_LOCK_TIMEOUT_SEC, render_lock


def _wants_render_lock(command_type: str, payload: dict[str, object]) -> bool:
    from podcast_mcp.services.document_sync.registry import COMMANDS

    if command_type in {"UndoHistory", "RedoHistory"}:
        return bool(payload.get("rerender"))
    spec = COMMANDS.get(command_type)
    return spec is not None and spec.render_lock


def request_render_lock(
    project: EpisodeProject, command: DocumentCommand
) -> AbstractContextManager[None]:
    """The render lock when ``command`` rerenders stems, else a no-op."""
    if _wants_render_lock(command.type, command.payload):
        return render_lock(project, timeout=REQUEST_RENDER_LOCK_TIMEOUT_SEC)
    return nullcontext()


def held_render_lock(
    project: EpisodeProject, command: DocumentCommand
) -> AbstractContextManager[None]:
    """The render lock when an ``ApproveEdits`` names a held item that rerenders stems.

    Reads the in-memory project before the project lock is held. An item adopted after this
    read makes the replay fail with ``replay_failed`` and stay pending with a reason that asks
    the host to approve again.
    """
    ids = command.payload.get("ids") if command.type == "ApproveEdits" else None
    if isinstance(ids, list) and any(
        e.command_proposal is not None
        and e.id in ids
        and _wants_render_lock(e.command_proposal.command_type, e.command_proposal.payload)
        for e in project.edit_decisions
    ):
        return render_lock(project, timeout=REQUEST_RENDER_LOCK_TIMEOUT_SEC)
    return nullcontext()
