"""CLI adapter for pausing/resuming live review shares (keeps cli/review.py compact)."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import ShareService
from podcast_mcp.util.coded_error import CodedError, describe_error


def review_pause_share_cmd(
    project: Path = typer.Option(..., "--project"),
    token: str = typer.Option(..., "--token"),
    resume: bool = typer.Option(
        False, "--resume", help="Resume live updates instead of pausing them"
    ),
    base_url: str = typer.Option(
        "http://127.0.0.1:8765", "--base-url", help="Public origin for the printed share URL"
    ),
) -> None:
    """Pause or resume live updates on a live review link."""
    ws = ProjectWorkspace.open(project)
    try:
        result = ShareService(ws).set_paused(token, paused=not resume, public_base_url=base_url)
    except (KeyError, ValueError, CodedError) as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, indent=2))
