from __future__ import annotations

import json
from pathlib import Path

import typer

from podcast_mcp.cli.cut_speech import cli_actor
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import ClipService
from podcast_mcp.services.document_sync import submit_host_command_result

clips_app = typer.Typer(help="Social clip candidates and export.")


@clips_app.command("propose")
def clips_propose_cmd(
    project: Path = typer.Option(..., "--project"),
    platform: str | None = typer.Option(None, "--platform"),
    max_clips: int | None = typer.Option(
        None, "--max", min=0, help="Maximum new candidates (0 uses the configured limit)."
    ),
) -> None:
    result = submit_host_command_result(
        project,
        "ProposeSocialClips",
        {"platform": platform, "max_clips": max_clips or None},
        client_id=cli_actor(),
        role="cli",
    )
    typer.echo(f"Proposed {result['proposed']} social clip(s).")


@clips_app.command("list")
def clips_list_cmd(
    project: Path = typer.Option(..., "--project"),
    approved: bool | None = typer.Option(
        None, "--approved/--pending", help="Only approved clips, or only pending ones"
    ),
) -> None:
    """Print the clips as JSON with the ids that `clips approve` and `doc submit` take."""
    ws = ProjectWorkspace.open(project)
    rows = [
        {
            "id": c.id,
            "track_id": c.track_id,
            "start": c.start,
            "end": c.end,
            "title": c.title_suggestion,
            "status": "approved" if c.approved else "pending",
        }
        for c in ClipService(ws).list(approved=approved)
    ]
    typer.echo(json.dumps(rows, indent=2))


@clips_app.command("report")
def clips_report_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(ClipService(ws).report())


@clips_app.command("approve")
def clips_approve_cmd(
    project: Path = typer.Option(..., "--project"),
    ids: str = typer.Option(..., "--ids"),
) -> None:
    submit_host_command_result(
        project,
        "ApproveSocialClips",
        {"ids": [x.strip() for x in ids.split(",") if x.strip()]},
        client_id=cli_actor(),
        role="cli",
    )
    typer.echo("Approved clips.")


@clips_app.command("export")
def clips_export_cmd(
    project: Path = typer.Option(..., "--project"),
    ids: str | None = typer.Option(None, "--ids"),
) -> None:
    ws = ProjectWorkspace.open(project)
    id_list = [x.strip() for x in ids.split(",") if x.strip()] if ids else None
    try:
        exported = ClipService(ws).export(id_list)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(exported, indent=2))
