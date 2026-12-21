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
program_app = typer.Typer(
    help="Direct the camera Program: show it, set mode or settings, pin, unpin, angle, review."
)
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
        typer.echo(view.model_dump_json(indent=2))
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


@program_app.command("pin")
def program_pin_cmd(
    cam: str = typer.Argument(..., help="Camera id"),
    project: Path = typer.Option(..., "--project"),
    start: float = typer.Option(..., "--start", help="Timeline seconds"),
    end: float | None = typer.Option(
        None, "--end", help="Timeline seconds. Omit it to pin to the next cut"
    ),
    also: list[str] = typer.Option([], "--also", help="Another camera for a split or grid"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    payload = {"cam": cam, "start": start, "end": end, "also": also}
    payload = {k: v for k, v in payload.items() if v is not None}
    _echo(f"pinned {cam}", submit_host_command_result(project, "PinShot", payload), json_out)


@program_app.command("unpin")
def program_unpin_cmd(
    project: Path = typer.Option(..., "--project"),
    shot: list[str] = typer.Option([], "--shot", help="Shot id, repeatable"),
    start: float | None = typer.Option(None, "--start", help="Timeline seconds"),
    end: float | None = typer.Option(None, "--end", help="Timeline seconds"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    payload = {"shot_ids": shot or None, "start": start, "end": end}
    result = submit_host_command_result(project, "UnpinShots", payload)
    _echo("unpinned", result, json_out)
    if result["still_locked"] and not json_out:
        typer.echo(f"still locked: {', '.join(result['still_locked'])}")


@program_app.command("angle")
def program_angle_cmd(
    shot: str = typer.Argument(..., help="Shot id"),
    cam: str = typer.Argument(..., help="Camera id"),
    project: Path = typer.Option(..., "--project"),
    also: list[str] = typer.Option([], "--also", help="Another camera for a split or grid"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    payload = {"shot_id": shot, "cam": cam, "also": also}
    _echo(
        f"{shot} on {cam}", submit_host_command_result(project, "SetShotAngle", payload), json_out
    )


@program_app.command("review")
def program_review_cmd(
    project: Path = typer.Option(..., "--project"),
    shot: list[str] = typer.Option([], "--shot", help="Shot id, repeatable; none means all"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    payload = {"shot_ids": shot or None}
    _echo("reviewed", submit_host_command_result(project, "MarkShotsReviewed", payload), json_out)
