from __future__ import annotations

import json
from pathlib import Path

import typer

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HISTORY_RERENDER_ERRORS, HistoryService
from podcast_mcp.services.document_sync import submit_host_history_command
from podcast_mcp.util.coded_error import describe_error

history_app = typer.Typer(help="Undo/redo snapshot history (non-destructive edits).")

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
    ws = ProjectWorkspace.open(project)
    mgr = ws.history()
    status = mgr.status(ws.project)
    for i, entry in enumerate(mgr.list_entries(ws.project)):
        marker = ">" if i == status.cursor else " "
        typer.echo(f"{marker} [{i}] {entry.label} ({entry.created_at})")


@history_app.command("goto")
def history_goto(
    project: Path = typer.Option(..., "--project"),
    index: int = typer.Option(..., "--index", help="Snapshot index from history list"),
    rerender: bool = typer.Option(
        False,
        "--rerender",
        help="Rebuild stems/premix after goto (slow; omit for segment-play A/B)",
    ),
) -> None:
    try:
        status = submit_host_history_command(
            project,
            "GotoHistory",
            {"index": index, "rerender": rerender},
            client_id="cli",
            role="cli",
        )
    except _MOVE_ERRORS as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(
        f"Goto → [{status['cursor']}] {status['current_label']} ({status['total']} snapshots)"
    )


@history_app.command("diff")
def history_diff(
    project: Path = typer.Option(..., "--project"),
    from_index: int | None = typer.Option(None, "--from-index"),
    to_index: int | None = typer.Option(None, "--to-index"),
) -> None:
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


@history_app.command("record")
def history_record(
    project: Path = typer.Option(..., "--project"),
    label: str = typer.Option("manual", "--label", help="Snapshot label"),
) -> None:
    result = submit_host_history_command(
        project,
        "RecordHistory",
        {"label": label},
        client_id="cli",
        role="cli",
    )
    typer.echo(result["id_label"])


_EXPECTED_HEAD_HELP = (
    "Refuse (code history_stale) unless this history entry id is still the latest "
    "(history-status head_id)"
)


def undo_cmd(
    project: Path = typer.Option(..., "--project"),
    rerender: bool = typer.Option(False, "--rerender", help="Rebuild premix after undo"),
    expected_head: str | None = typer.Option(None, "--expected-head", help=_EXPECTED_HEAD_HELP),
) -> None:
    try:
        status = submit_host_history_command(
            project,
            "UndoHistory",
            _move_payload(rerender, expected_head),
            unguarded=expected_head is None,
            client_id="cli",
            role="cli",
        )
    except _MOVE_ERRORS as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(
        f"Undo → [{status['cursor']}] {status['current_label']} "
        f"({status['total']} snapshots, redo={'yes' if status['can_redo'] else 'no'})"
    )


def redo_cmd(
    project: Path = typer.Option(..., "--project"),
    rerender: bool = typer.Option(False, "--rerender", help="Rebuild premix after redo"),
    expected_head: str | None = typer.Option(None, "--expected-head", help=_EXPECTED_HEAD_HELP),
) -> None:
    try:
        status = submit_host_history_command(
            project,
            "RedoHistory",
            _move_payload(rerender, expected_head),
            unguarded=expected_head is None,
            client_id="cli",
            role="cli",
        )
    except _MOVE_ERRORS as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(
        f"Redo → [{status['cursor']}] {status['current_label']} "
        f"({status['total']} snapshots, undo={'yes' if status['can_undo'] else 'no'})"
    )


def history_status_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(json.dumps(HistoryService(ws).status().model_dump(), indent=2))
