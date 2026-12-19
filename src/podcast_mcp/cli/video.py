from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

import typer

from podcast_mcp.services.document import camera_frame_probe

video_app = typer.Typer(help="Camera and picture probes.")


@video_app.command("frame")
def video_frame_cmd(
    project: Path = typer.Option(..., "--project"),
    camera: str = typer.Option(..., "--camera", help="Camera id"),
    at: float = typer.Option(..., "--at", help="Timeline seconds"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    result = camera_frame_probe(project, camera, at)
    if json_out:
        typer.echo(json.dumps(asdict(result), indent=2))
        return
    detail = asdict(result.result)
    shown = result.picture
    typer.echo(f"{camera} at {at:g}s: {result.kind} {json.dumps(detail, sort_keys=True)}")
    typer.echo(f"picture: {shown.kind} {shown.camera_id or '-'}")
