from __future__ import annotations

import json
from pathlib import Path

import typer

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HISTORY_RERENDER_ERRORS, HistoryService
from podcast_mcp.services.document_sync import DocumentCommandType, submit_host_history_command
from podcast_mcp.util.coded_error import describe_error

history_app = typer.Typer(help="Undo/redo snapshot history (non-destructive edits).")
snapshot_app = typer.Typer(help="Named snapshots: bookmarks you can go back to.")
history_app.add_typer(snapshot_app, name="snapshot")

# Bad index/empty history, or a --rerender failure after the move is saved: print the advice.
_MOVE_ERRORS: tuple[type[Exception], ...] = (ValueError, *HISTORY_RERENDER_ERRORS)


def _move_payload(rerender: bool, expected_head: str | None) -> dict[str, object]:
    payload: dict[str, object] = {"rerender": rerender}
    if expected_head is not None:
        payload["expected_head_id"] = expected_head
    return payload


@history_app.command("list")
def history_list(
    project: Path = typer.Option(..., "--project"),
) -> None:
    """List history entries (> marks the current one) and saved snapshots, with their ids."""
    ws = ProjectWorkspace.open(project)
    mgr = ws.history()
    status = mgr.status(ws.project)
    for i, entry in enumerate(mgr.list_entries(ws.project)):
        marker = ">" if i == status.cursor else " "
        typer.echo(f"{marker} [{i}] {entry.id} {entry.label} ({entry.created_at})")
    for saved in mgr.list_snapshots(ws.project):
        typer.echo(f"  snapshot {saved.id} {saved.name!r} ({saved.created_at})")


@history_app.command("diff")
def history_diff(
    project: Path = typer.Option(..., "--project"),
    from_index: int | None = typer.Option(None, "--from-index"),
    to_index: int | None = typer.Option(None, "--to-index"),
) -> None:
    """Print what changed between two history entries, as JSON.

    By default the current entry is compared with the one before it.
    """
    ws = ProjectWorkspace.open(project)
    try:
        typer.echo(
            json.dumps(
                HistoryService(ws).diff(from_index=from_index, to_index=to_index).model_dump(),
                indent=2,
            )
        )
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


_EXPECTED_HEAD_HELP = (
    "Refuse (code history_stale) unless this history entry id is still history-status "
    "head_id. With the cursor at the latest entry, undo and restore also accept it when "
    "only preview renders came after it; redo never does"
)


def undo_cmd(
    project: Path = typer.Option(..., "--project"),
    rerender: bool = typer.Option(False, "--rerender", help="Rebuild premix after undo"),
    expected_head: str | None = typer.Option(None, "--expected-head", help=_EXPECTED_HEAD_HELP),
) -> None:
    """Undo the latest change. Only the audio it changed goes stale.

    If --rerender fails after the move is saved, re-render the preview; don't undo again.
    An agent session is refused unless agent review is off, and then undoes only its own step.
    """
    try:
        status = submit_host_history_command(
            project,
            "UndoHistory",
            _move_payload(rerender, expected_head),
            unguarded=expected_head is None,
            client_id="cli",
        )
    except _MOVE_ERRORS as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(
        f"Undo → [{status['cursor']}] {status['current_label']} "
        f"({status['total']} snapshots, redo={'yes' if status['can_redo'] else 'no'})"
    )
    if isinstance(inv := status.get("invalidated_run"), dict) and inv.get("message"):
        typer.echo(str(inv["message"]))


def redo_cmd(
    project: Path = typer.Option(..., "--project"),
    rerender: bool = typer.Option(False, "--rerender", help="Rebuild premix after redo"),
    expected_head: str | None = typer.Option(None, "--expected-head", help=_EXPECTED_HEAD_HELP),
) -> None:
    """Redo the last undone change. Only the audio it changed goes stale.

    If --rerender fails after the move is saved, re-render the preview; don't redo again.
    An agent session is refused unless agent review is off, and then redoes only its own step.
    """
    try:
        status = submit_host_history_command(
            project,
            "RedoHistory",
            _move_payload(rerender, expected_head),
            unguarded=expected_head is None,
            client_id="cli",
        )
    except _MOVE_ERRORS as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(
        f"Redo → [{status['cursor']}] {status['current_label']} "
        f"({status['total']} snapshots, undo={'yes' if status['can_undo'] else 'no'})"
    )
    if isinstance(inv := status.get("invalidated_run"), dict) and inv.get("message"):
        typer.echo(str(inv["message"]))


def history_status_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    """Print the history cursor, head_id and can_undo / can_redo as JSON."""
    ws = ProjectWorkspace.open(project)
    typer.echo(json.dumps(HistoryService(ws).status().model_dump(), indent=2))


@history_app.command("restore")
def history_restore(
    project: Path = typer.Option(..., "--project"),
    step: str | None = typer.Option(None, "--step", help="History entry id (history list)"),
    snapshot: str | None = typer.Option(None, "--snapshot", help="Snapshot name"),
    expected_head: str | None = typer.Option(None, "--expected-head", help=_EXPECTED_HEAD_HELP),
) -> None:
    """Go back to a step or a saved snapshot, as one new undoable step.

    Pass exactly one of --step or --snapshot. Run render-preview afterwards to hear it.
    Agent sessions are refused.
    """
    if (step is None) == (snapshot is None):
        typer.echo("Pass exactly one of --step or --snapshot.", err=True)
        raise typer.Exit(2)
    try:
        target = (
            {"entry_id": step}
            if step is not None
            else {
                "snapshot_id": HistoryService(ProjectWorkspace.open(project)).snapshot_id_named(
                    str(snapshot)
                )
            }
        )
        payload: dict[str, object] = {"target": target}
        if expected_head is not None:
            payload["expected_head_id"] = expected_head
        result = submit_host_history_command(
            project,
            "RestoreHistory",
            payload,
            unguarded=expected_head is None,
            client_id="cli",
        )
    except _MOVE_ERRORS as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(
        f"Went back to {result['to_label']} → [{result['cursor']}] "
        f"(one undo returns; render the preview to hear it)"
    )


def _snapshot_command(
    project: Path, command: DocumentCommandType, payload: dict[str, object]
) -> None:
    try:
        result = submit_host_history_command(project, command, payload, client_id="cli")
    except ValueError as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"{result['id']} {result['name']!r}")


def _snapshot_id(project: Path, name: str) -> str:
    try:
        return HistoryService(ProjectWorkspace.open(project)).snapshot_id_named(name)
    except ValueError as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc


@snapshot_app.command("save")
def snapshot_save(
    project: Path = typer.Option(..., "--project"),
    name: str = typer.Option(..., "--name", help="Snapshot name (unique, 1-80 characters)"),
    step: str | None = typer.Option(None, "--step", help="Save this history entry instead"),
) -> None:
    """Save the current state as a named snapshot. It adds no step and outlives undo."""
    payload: dict[str, object] = {"name": name}
    if step is not None:
        payload["entry_id"] = step
    _snapshot_command(project, "SaveSnapshot", payload)


@snapshot_app.command("rename")
def snapshot_rename(
    project: Path = typer.Option(..., "--project"),
    snapshot: str = typer.Option(..., "--snapshot", help="Current snapshot name"),
    name: str = typer.Option(..., "--name", help="New name"),
) -> None:
    """Rename a saved snapshot."""
    _snapshot_command(
        project, "RenameSnapshot", {"snapshot_id": _snapshot_id(project, snapshot), "name": name}
    )


@snapshot_app.command("delete")
def snapshot_delete(
    project: Path = typer.Option(..., "--project"),
    snapshot: str = typer.Option(..., "--snapshot", help="Snapshot name"),
) -> None:
    """Delete a saved snapshot. `snapshot undelete` brings it back for ten minutes."""
    _snapshot_command(project, "DeleteSnapshot", {"snapshot_id": _snapshot_id(project, snapshot)})


@snapshot_app.command("undelete")
def snapshot_undelete(
    project: Path = typer.Option(..., "--project"),
    snapshot_id: str = typer.Option(..., "--id", help="Id printed by snapshot delete"),
) -> None:
    """Bring back a snapshot deleted in the last ten minutes."""
    _snapshot_command(project, "UndeleteSnapshot", {"snapshot_id": snapshot_id})
