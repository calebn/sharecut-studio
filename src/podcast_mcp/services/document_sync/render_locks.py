"""What a command takes before the project lock: its files, then the render lock."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from contextlib import AbstractContextManager, nullcontext

from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.actor import Guest, HostPerson, SubmitActor
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.held_runs import owns_a_run, runs_in_background
from podcast_mcp.services.media import restore_freed
from podcast_mcp.services.session_sync import SyncStore
from podcast_mcp.util.project_state import (
    REQUEST_RENDER_LOCK_TIMEOUT_SEC,
    current_cancel_check,
    project_or_render_lock_held,
    render_lock,
)

_RERENDERING_MOVES = frozenset({"UndoHistory", "RedoHistory"})


def _wants_render_lock(command_type: str, payload: dict[str, object]) -> bool:
    from podcast_mcp.services.document_sync.registry import COMMANDS

    if command_type in _RERENDERING_MOVES:
        return bool(payload.get("rerender"))
    spec = COMMANDS.get(command_type)
    return spec is not None and spec.render_lock


def _reads_originals(command_type: str, payload: Mapping[str, object]) -> bool:
    from podcast_mcp.services.document_sync.registry import COMMANDS

    if command_type in _RERENDERING_MOVES and not payload.get("rerender"):
        return False
    spec = COMMANDS.get(command_type)
    return spec is not None and spec.reads_originals


def _prepares(command_type: str) -> bool:
    from podcast_mcp.services.document_sync.registry import COMMANDS

    spec = COMMANDS.get(command_type)
    return spec is not None and spec.prepare is not None


def ready_files_for(
    ws: ProjectWorkspace,
    commands: Iterable[tuple[str, Mapping[str, object]]],
    actor: SubmitActor,
) -> None:
    """Fetch freed originals when any of ``commands`` reads them, and make what they need.

    Studio and guests get ``source_restoring`` and retry; other hosts wait.
    """
    from podcast_mcp.services.document_sync.registry import COMMANDS

    commands = list(commands)
    if any(_reads_originals(kind, payload) for kind, payload in commands):
        guest = isinstance(actor, Guest)
        studio = isinstance(actor, HostPerson) and actor.surface == "studio"
        wait = not (guest or studio)
        restore_freed(ws, wait=wait, guest=guest, cancel_check=current_cancel_check())
    for kind, payload in commands:
        spec = COMMANDS.get(kind)
        if spec is not None and spec.prepare is not None:
            spec.prepare(ws, payload)


def request_render_lock(
    ws: ProjectWorkspace,
    command: DocumentCommand,
    actor: SubmitActor,
    store: SyncStore | None,
) -> AbstractContextManager[None]:
    """Fetch or make what ``command`` reads, then return the render lock if it rerenders, else a no-op.

    A retry of a journaled command fetches nothing.
    """
    from podcast_mcp.services.document_sync.service import existing_document_command

    if (
        (_reads_originals(command.type, command.payload) or _prepares(command.type))
        and not project_or_render_lock_held(ws.project)
        and (store is None or existing_document_command(store, command) is None)
    ):
        ready_files_for(ws, [(command.type, command.payload)], actor)
    if _wants_render_lock(command.type, command.payload) and not owns_a_run():
        return render_lock(ws.project, timeout=REQUEST_RENDER_LOCK_TIMEOUT_SEC)
    return nullcontext()


def held_render_lock(project: EpisodeProject, ids: object) -> AbstractContextManager[None]:
    """The render lock when the approved ``ids`` name a held item that rerenders stems here.

    Reads the in-memory project before the project lock is held.
    """
    if isinstance(ids, list) and any(
        e.command_proposal is not None
        and e.id in ids
        and not runs_in_background(e)
        and not owns_a_run()
        and _wants_render_lock(e.command_proposal.command_type, e.command_proposal.payload)
        for e in project.edit_decisions
    ):
        return render_lock(project, timeout=REQUEST_RENDER_LOCK_TIMEOUT_SEC)
    return nullcontext()
