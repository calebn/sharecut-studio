from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import typer

from podcast_mcp.cli.context import get_progress
from podcast_mcp.models.actor import agent_is_held
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import (
    submit_host_command_result,
    submit_lane_merge,
    submit_lane_move,
    submit_speaker_plan,
    submit_speaker_split,
)
from podcast_mcp.services.media import CROSSTALK_MODES, SpeakerPlanService, SpeakerService

speaker_app = typer.Typer(help="Speaker enrollment and attribution.")


@speaker_app.command("doctor")
def speaker_doctor_cmd() -> None:
    typer.echo(json.dumps(SpeakerService.doctor_static(), indent=2))


@speaker_app.command("enroll")
def speaker_enroll_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
    start: float | None = typer.Option(None, "--start"),
    end: float | None = typer.Option(None, "--end"),
    home_track: str | None = typer.Option(None, "--home-track"),
) -> None:
    ws = ProjectWorkspace.open(project)
    result = SpeakerService(ws).enroll(
        track_id=track,
        speaker_id=speaker,
        start_sec=start,
        end_sec=end,
        home_track_id=home_track,
        progress=get_progress(),
    )
    typer.echo(json.dumps(result, indent=2))


@speaker_app.command("profiles")
def speaker_profiles_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(json.dumps(SpeakerService(ws).profiles(), indent=2))


@speaker_app.command("score")
def speaker_score_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str = typer.Option(..., "--track"),
    start: float = typer.Option(..., "--start"),
    end: float = typer.Option(..., "--end"),
) -> None:
    ws = ProjectWorkspace.open(project)
    result = SpeakerService(ws).score(track, start, end)
    typer.echo(json.dumps(result, indent=2))


@speaker_app.command("compare")
def speaker_compare_cmd(
    project: Path = typer.Option(..., "--project"),
    start: float = typer.Option(..., "--start"),
    end: float = typer.Option(..., "--end"),
    track_a: str | None = typer.Option(None, "--track-a"),
    start_a: float | None = typer.Option(None, "--start-a"),
    end_a: float | None = typer.Option(None, "--end-a"),
    track_b: str | None = typer.Option(None, "--track-b"),
    start_b: float | None = typer.Option(None, "--start-b"),
    end_b: float | None = typer.Option(None, "--end-b"),
) -> None:
    ws = ProjectWorkspace.open(project)
    svc = SpeakerService(ws)
    result: Mapping[str, Any]
    if (
        track_a
        and track_b
        and start_a is not None
        and end_a is not None
        and start_b is not None
        and end_b is not None
    ):
        result = svc.compare_pair(track_a, start_a, end_a, track_b, start_b, end_b)
    else:
        result = svc.compare_window(start, end)
    typer.echo(json.dumps(result, indent=2))


@speaker_app.command("label")
def speaker_label_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str = typer.Option(..., "--track"),
    start: float = typer.Option(..., "--start"),
    end: float = typer.Option(..., "--end"),
    dry_run: bool = typer.Option(True, "--dry-run/--apply"),
) -> None:
    """Label one track's words in a window with their speaker (``--apply`` saves, undoable)."""
    if dry_run:
        result = SpeakerService(ProjectWorkspace.open(project)).label(track, start, end)
    else:
        from podcast_mcp.services.document_sync import (
            host_command_result,
            submit_host_document_command,
        )

        reply = submit_host_document_command(
            project,
            "LabelSpeakerWindow",
            {"track_id": track, "start_sec": start, "end_sec": end},
            client_id="cli",
        )
        result = host_command_result(reply)
    typer.echo(json.dumps(result, indent=2))


@speaker_app.command("set-speaker-count")
def speaker_set_count_cmd(
    project: Path = typer.Option(..., "--project"),
    speakers: int = typer.Option(..., "--speakers"),
) -> None:
    ws = ProjectWorkspace.open(project)
    result: Mapping[str, Any]
    if not 1 <= speakers <= 64:
        raise typer.BadParameter("--speakers must be 1 to 64")
    if agent_is_held(ws.project):
        result = submit_host_command_result(project, "SetExpectedSpeakerCount", {"count": speakers})
    else:
        result = SpeakerService(ws).set_expected_speaker_count(speakers)
    typer.echo(json.dumps(result, indent=2))


@speaker_app.command("attribute")
def speaker_attribute_cmd(
    project: Path = typer.Option(..., "--project"),
    dry_run: bool = typer.Option(True, "--dry-run/--apply"),
) -> None:
    ws = ProjectWorkspace.open(project)
    if not dry_run and agent_is_held(ws.project):
        plans = SpeakerPlanService(ws)
        plan = plans.plan("attribute", progress=get_progress())
        result = submit_speaker_plan(plans, plan)
    else:
        result = SpeakerService(ws).attribute(dry_run=dry_run, progress=get_progress())
    typer.echo(json.dumps(result, indent=2))


@speaker_app.command("gate-track")
def speaker_gate_track_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    dry_run: bool = typer.Option(True, "--dry-run/--apply"),
) -> None:
    ws = ProjectWorkspace.open(project)
    if not dry_run and agent_is_held(ws.project):
        plans = SpeakerPlanService(ws)
        plan = plans.plan("gate", track_id=track, progress=get_progress())
        result = submit_speaker_plan(plans, plan)
    else:
        result = SpeakerService(ws).gate_track(
            track_id=track,
            dry_run=dry_run,
            progress=get_progress(),
        )
    typer.echo(json.dumps(result, indent=2))


def _parse_enroll(values: list[str]) -> dict[str, list[tuple[float, float]]]:
    spans: dict[str, list[tuple[float, float]]] = {}
    for value in values:
        name, sep, span = value.partition("=")
        start, colon, end = span.partition(":")
        if not sep or not colon or not name.strip():
            raise typer.BadParameter("--enroll must be NAME=START:END (source seconds)")
        try:
            spans.setdefault(name.strip(), []).append((float(start), float(end)))
        except ValueError as exc:
            raise typer.BadParameter("--enroll must be NAME=START:END (source seconds)") from exc
    return spans


@speaker_app.command("move-lane-span")
def speaker_move_lane_span_cmd(
    project: Path = typer.Option(..., "--project"),
    from_lane: str = typer.Option(..., "--from-lane", help="Lane the span is attributed to now"),
    to_lane: str = typer.Option(..., "--to-lane", help="Sibling lane to open the span on"),
    start: float = typer.Option(..., "--start", help="Source start (seconds)"),
    end: float = typer.Option(..., "--end", help="Source end (seconds)"),
) -> None:
    ws = ProjectWorkspace.open(project)
    if agent_is_held(ws.project):
        if start < 0:
            raise typer.BadParameter("--start must be 0 or more")
        result = submit_lane_move(
            ws,
            from_lane,
            to_lane,
            source_start=start,
            source_end=end,
        )
    else:
        result = SpeakerService(ws).move_lane_span(
            from_lane,
            to_lane,
            source_start=start,
            source_end=end,
        )
    typer.echo(json.dumps(result, indent=2))


@speaker_app.command("merge-lane")
def speaker_merge_lane_cmd(
    project: Path = typer.Option(..., "--project"),
    from_lane: str = typer.Option(..., "--from-lane", help="Split track that goes away"),
    to_lane: str = typer.Option(..., "--to-lane", help="Track of the same split that gets it all"),
) -> None:
    """Merge one lane of a speaker split into another when one person got two."""
    result = submit_lane_merge(ProjectWorkspace.open(project), from_lane, to_lane)
    typer.echo(json.dumps(result, indent=2))


@speaker_app.command("split")
def speaker_split_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str = typer.Option(..., "--track", help="Lane holding the one-track recording"),
    speakers: int | None = typer.Option(
        None, "--speakers", help="How many people talk (else the count set-speaker-count saved)"
    ),
    name: list[str] | None = typer.Option(
        None,
        "--name",
        help="Speaker name (repeat). Names go to voices in the order they first speak. "
        "A name given to --enroll is seeded from its own sample, and the others "
        "take the remaining voices in that order",
    ),
    enroll: list[str] | None = typer.Option(
        None, "--enroll", help="NAME=START:END of only that speaker (repeat; some or all speakers)"
    ),
    crosstalk: str = typer.Option(
        "owner",
        "--crosstalk",
        help="Flagged crosstalk plays on owner: the likeliest speaker's lane; "
        "both: every talking speaker's lane (twice in the mix); lane: a shared lane",
    ),
    room_tone_fill: bool = typer.Option(
        False, "--room-tone-fill", help="Lay room tone under each lane's mutes"
    ),
    dry_run: bool = typer.Option(True, "--dry-run/--apply"),
) -> None:
    mode = next((m for m in CROSSTALK_MODES if m == crosstalk), None)
    if mode is None:
        raise typer.BadParameter("--crosstalk must be owner, both or lane")
    ws = ProjectWorkspace.open(project)
    enrollment = _parse_enroll(enroll) if enroll else None
    if not dry_run and agent_is_held(ws.project):
        plans = SpeakerPlanService(ws)
        plan = plans.split_plan(
            track,
            speaker_count=speakers,
            names=name or None,
            enrollment=enrollment,
            progress=get_progress(),
        )
        result = submit_speaker_split(
            plans,
            plan,
            crosstalk_mode=mode,
            room_tone_fill=room_tone_fill,
        )
    else:
        result = SpeakerService(ws).split_speakers(
            track,
            speaker_count=speakers,
            names=name or None,
            enrollment=enrollment,
            crosstalk_mode=mode,
            room_tone_fill=room_tone_fill,
            dry_run=dry_run,
            progress=get_progress(),
        )
    typer.echo(json.dumps(result, indent=2))
