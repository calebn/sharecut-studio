"""CLI subcommands for live episode review approval (``podcast review approval``)."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import LiveApprovalService
from podcast_mcp.util.coded_error import CodedError, describe_error

approval_app = typer.Typer(
    help="Inspect or clear episode review approval state across active review links.",
)


@approval_app.command("status")
def review_approval_status_cmd(
    project: Path = typer.Option(..., "--project", help="Path to episode.sharecut"),
) -> None:
    """Show episode approval status (none, approved, or changed_since_approved) and changed bands."""
    ws = ProjectWorkspace.open(project)
    try:
        result = LiveApprovalService.host_status(ws)
    except (CodedError, ValueError, FileNotFoundError) as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, indent=2))


@approval_app.command("clear")
def review_approval_clear_cmd(
    project: Path = typer.Option(..., "--project", help="Path to episode.sharecut"),
    share_id: str | None = typer.Option(
        None,
        "--share-id",
        help="Clear only one share's approval; omit to clear all episode approvals.",
    ),
) -> None:
    """Clear episode approval state without modifying episode audio or history."""
    ws = ProjectWorkspace.open(project)
    try:
        result = LiveApprovalService.host_clear(ws, share_id=share_id)
    except (CodedError, ValueError, FileNotFoundError) as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, indent=2))
