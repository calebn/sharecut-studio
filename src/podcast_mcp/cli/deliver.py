"""``podcast deliver``: inspect Deliver output status and readiness."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import DeliverService

deliver_app = typer.Typer(help="Deliver stage status and output readiness.")


@deliver_app.command("status")
def deliver_status_cmd(
    project: Path = typer.Option(..., "--project", "-p", help="Path to episode.sharecut"),
    as_json: bool = typer.Option(False, "--json", help="Print Deliver status as JSON"),
) -> None:
    """Show Deliver output rows, skipped outputs, and the Next suggested step."""
    view = DeliverService(ProjectWorkspace.open(project)).status(role="host")
    if as_json:
        typer.echo(json.dumps(view.model_dump(), indent=2, ensure_ascii=False))
        return
    for row in view.rows:
        typer.echo(f"{row.id}: {row.title} — {row.status}")
    if view.next:
        typer.echo(f"Next: {view.next}")
