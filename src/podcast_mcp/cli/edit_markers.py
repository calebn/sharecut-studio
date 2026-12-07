"""Chapter, ducking, and envelope subcommands registered on ``podcast edit``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer

import podcast_mcp.services.document_sync as document_sync
from podcast_mcp.edits.chapter_rules import chapter_update_payload
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService, TimelineService
from podcast_mcp.util.coded_error import CodedValueError


def edit_list_envelope_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str = typer.Option(..., "--track"),
) -> None:
    """Print a track's volume envelope points with their ids: the `expected_points` baseline."""
    ws = ProjectWorkspace.open(project)
    typer.echo(json.dumps({"points": EditService(ws).envelope_points(track)}, indent=2))


def edit_duck_cmd(
    project: Path = typer.Option(..., "--project"),
    track: list[str] | None = typer.Option(
        None,
        "--track",
        help="Track to duck; repeat for several. Omitted: every unmuted music track "
        "(including a music segment lane) and every track with a duck-under-dialogue segment.",
    ),
    dialogue_track: list[str] | None = typer.Option(
        None,
        "--dialogue-track",
        help="Dialogue track whose speech ducks the bed; repeat for several. Omitted: all.",
    ),
    depth_db: float | None = typer.Option(
        None,
        "--depth-db",
        min=-40.0,
        max=0.0,
        help="Dip depth in dB. Omitted: the project's mix.music_under_vo_db (-18 by default).",
    ),
    timing: str | None = typer.Option(
        None,
        "--timing",
        help="JSON object of timing overrides (attack_sec, hold_sec, release_sec, min_gap_sec, min_speech_sec).",
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Plan only; write nothing."),
    plan_token: str | None = typer.Option(
        None, "--plan-token", help="Apply only if the plan still matches this dry run's token."
    ),
    propose: bool = typer.Option(
        False,
        "--propose",
        help="Queue a pending ducking proposal for review instead of applying directly.",
    ),
) -> None:
    """Duck music under speech: one undo step writes the dip as volume keyframes.

    Prints the result as JSON. A dry run also prints each track's points and speech regions.
    """
    if dry_run and propose:
        raise CodedValueError(
            "Pass either --dry-run or --propose, not both.", code="ducking_bad_param"
        )
    try:
        parsed_timing = json.loads(timing) if timing is not None else None
    except json.JSONDecodeError as exc:
        raise CodedValueError(
            f"Invalid JSON for --timing: {exc.msg}", code="ducking_bad_param"
        ) from exc
    given: dict[str, Any] = {
        "track_ids": track or None,
        "dialogue_track_ids": dialogue_track or None,
        "depth_db": depth_db,
        **document_sync.validate_ducking_timing(parsed_timing),
        "expected_plan_token": plan_token,
    }
    payload: dict[str, Any] = {k: v for k, v in given.items() if v is not None}
    if dry_run or not propose:
        payload["dry_run"] = dry_run
        command_type: document_sync.DocumentCommandType = "ApplyDucking"
    else:
        command_type = "ProposeDucking"
    result = document_sync.submit_host_command_result(str(project), command_type, payload)
    typer.echo(json.dumps(result, indent=2))


def edit_add_chapter_cmd(
    project: Path = typer.Option(..., "--project"),
    at_time: float = typer.Option(..., "--at-time"),
    title: str = typer.Option(..., "--title"),
    propose: bool = typer.Option(
        False,
        "--propose",
        help="Queue a pending chapter proposal for review instead of applying directly.",
    ),
) -> None:
    command_type: document_sync.DocumentCommandType = "ProposeChapter" if propose else "AddChapter"
    result = document_sync.submit_host_command_result(
        project, command_type, {"time": at_time, "title": title}, client_id="cli"
    )
    typer.echo(json.dumps(result, indent=2))


def edit_update_chapter_cmd(
    project: Path = typer.Option(..., "--project"),
    title: str = typer.Option(..., "--title", help="Title of the chapter to change."),
    at_time: float | None = typer.Option(
        None, "--at-time", help="Its start in timeline seconds, when two chapters share the title."
    ),
    new_title: str | None = typer.Option(None, "--new-title"),
    new_time: float | None = typer.Option(
        None, "--new-time", help="New start in timeline seconds."
    ),
) -> None:
    chapters = ProjectWorkspace.open(project).project.chapters
    payload = chapter_update_payload(chapters, title, at_time, new_title, new_time)
    result = document_sync.submit_host_command_result(
        project, "UpdateChapter", payload, client_id="cli"
    )
    typer.echo(json.dumps(result, indent=2))


def edit_remove_chapter_cmd(
    project: Path = typer.Option(..., "--project"),
    title: str = typer.Option(..., "--title"),
) -> None:
    ws = ProjectWorkspace.open(project)
    times = [c.time for c in ws.project.chapters if c.title == title]
    for time in times:
        document_sync.submit_host_command_result(
            project, "DeleteChapter", {"time": time, "title": title}, client_id="cli"
        )
    typer.echo(json.dumps({"removed": bool(times), "title": title}, indent=2))


def edit_list_chapters_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(json.dumps(TimelineService(ws).list_chapters(), indent=2))


def register_marker_commands(edit_app: typer.Typer) -> None:
    """Register chapter, ducking, and envelope subcommands onto ``edit_app``."""
    edit_app.command("list-envelope")(edit_list_envelope_cmd)
    edit_app.command("duck")(edit_duck_cmd)
    edit_app.command("add-chapter")(edit_add_chapter_cmd)
    edit_app.command(
        "update-chapter",
        help="Rename or retime one chapter. Refuses a blank title or a second another chapter starts in.",
    )(edit_update_chapter_cmd)
    edit_app.command("remove-chapter")(edit_remove_chapter_cmd)
    edit_app.command("list-chapters")(edit_list_chapters_cmd)
