from __future__ import annotations

import json
from pathlib import Path

import typer

from podcast_mcp.cli.agent_policy import new_files_only
from podcast_mcp.cli.cancel import CANCELLED_EXIT_CODE, sigint_cancel
from podcast_mcp.cli.cut_speech import cli_actor
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import ClipService
from podcast_mcp.services.document_sync import submit_host_command_result
from podcast_mcp.util.progress import CancelledProgress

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


def _known_clips(project: Path, ids: str) -> list[str]:
    """The clip ids in ``ids``; exits when one of them, or every one, is missing."""
    asked = list(dict.fromkeys(x.strip() for x in ids.split(",") if x.strip()))
    known = {clip.id for clip in ClipService(ProjectWorkspace.open(project)).list()}
    missing = [clip_id for clip_id in asked if clip_id not in known]
    if missing or not asked:
        typer.echo(f"No clip has the id {', '.join(missing) or repr(ids)}.", err=True)
        raise typer.Exit(1)
    return asked


@clips_app.command("approve")
def clips_approve_cmd(
    project: Path = typer.Option(..., "--project"),
    ids: str = typer.Option(..., "--ids"),
) -> None:
    asked = _known_clips(project, ids)
    submit_host_command_result(project, "ApproveSocialClips", {"ids": asked}, client_id=cli_actor())
    typer.echo(f"Approved {len(asked)} clip(s).")


@clips_app.command("export")
def clips_export_cmd(
    project: Path = typer.Option(..., "--project"),
    ids: str | None = typer.Option(None, "--ids"),
) -> None:
    ws = ProjectWorkspace.open(project)
    id_list = None if ids is None else _known_clips(project, ids)
    with sigint_cancel() as cancel_requested:
        try:
            with new_files_only(ws.project, "clips.export") as replaceable:
                exported = ClipService(ws).export(
                    id_list, cancel_check=cancel_requested, replaceable=replaceable
                )
        except CancelledProgress:
            typer.echo("Export cancelled.", err=True)
            raise typer.Exit(CANCELLED_EXIT_CODE) from None
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(1) from exc
    typer.echo(json.dumps(exported, indent=2))
