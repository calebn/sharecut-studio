"""CLI for conversation-align accept gate."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from podcast_mcp.models.actor import must_ask, writer_label
from podcast_mcp.models.irreversible import Effect
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import AlignAcceptService
from podcast_mcp.services.document_sync import submit_gate_stamp

align_app = typer.Typer(help="Conversation alignment accept gate.")


@align_app.command("status")
def align_status_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(json.dumps(AlignAcceptService(ws).status(), indent=2))


@align_app.command("brief")
def align_brief_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(json.dumps(AlignAcceptService(ws).brief(), indent=2))


@align_app.command("done")
def align_done_cmd(
    project: Path = typer.Option(..., "--project"),
    notes: str | None = typer.Option(None, "--notes", help="Short note, up to 2000 characters."),
) -> None:
    gate = AlignAcceptService(ProjectWorkspace.open(project))
    if must_ask(Effect.NO_STEP):
        result = submit_gate_stamp(gate, "done", notes)
    else:
        result = gate.mark_done(notes=notes, source=writer_label("cli"))
    typer.echo(json.dumps(result, indent=2))


@align_app.command("waive")
def align_waive_cmd(
    project: Path = typer.Option(..., "--project"),
    reason: str = typer.Option(..., "--reason", help="Why, up to 2000 characters."),
) -> None:
    gate = AlignAcceptService(ProjectWorkspace.open(project))
    if must_ask(Effect.NO_STEP):
        result = submit_gate_stamp(gate, "waived", reason)
    else:
        result = gate.waive(reason=reason, source=writer_label("cli"))
    typer.echo(json.dumps(result, indent=2))
