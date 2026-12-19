from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any

import typer

from podcast_mcp.services.document import camera_frame_probe, program_show
from podcast_mcp.services.document_sync import submit_host_command_result

video_app = typer.Typer(help="Camera and picture probes.")
program_app = typer.Typer(help="Direct the camera Program: show it, set the mode or settings.")
video_app.add_typer(program_app, name="program")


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


def _echo(head: str, result: Mapping[str, Any], json_out: bool) -> None:
    if json_out:
        typer.echo(json.dumps(dict(result), indent=2))
        return
    state = "" if result["changed"] else " unchanged"
    typer.echo(f"{head}{state} · {result['summary']}")


@program_app.command("show")
def program_show_cmd(
    project: Path = typer.Option(..., "--project"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    view = program_show(project)
    if json_out:
        typer.echo(json.dumps(asdict(view), indent=2))
        return
    typer.echo(f"director {view.mode} · {view.summary} · {len(view.unreviewed_ids)} to review")


@program_app.command("mode")
def program_mode_cmd(
    mode: str = typer.Argument(..., help="auto or manual"),
    project: Path = typer.Option(..., "--project"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    result = submit_host_command_result(project, "SetProgramMode", {"mode": mode})
    _echo(f"director {mode}", result, json_out)


@program_app.command("params")
def program_params_cmd(
    project: Path = typer.Option(..., "--project"),
    min_shot: float | None = typer.Option(None, "--min-shot", help="Shortest shot, seconds"),
    max_shot: float | None = typer.Option(None, "--max-shot", help="Longest shot, seconds"),
    interjection: float | None = typer.Option(None, "--interjection", help="Seconds"),
    lead_in: float | None = typer.Option(None, "--lead-in", help="Seconds"),
    recut_window: float | None = typer.Option(None, "--recut-window", help="Seconds"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    given = {
        "min_shot_sec": min_shot,
        "max_shot_sec": max_shot,
        "interjection_sec": interjection,
        "lead_in_sec": lead_in,
        "recut_window_sec": recut_window,
    }
    payload = {k: v for k, v in given.items() if v is not None}
    result = submit_host_command_result(project, "SetDirectorParams", payload)
    _echo("director settings", result, json_out)
