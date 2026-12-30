from __future__ import annotations

import json
from dataclasses import asdict
from enum import StrEnum
from pathlib import Path

import typer

from podcast_mcp.cli.agent_policy import new_files_only
from podcast_mcp.cli.cut_speech import cli_actor
from podcast_mcp.models import JOIN_FADE_LIMIT_MAX_MS
from podcast_mcp.models.agent_policy import AgentReview
from podcast_mcp.project.damaged_file import restore_damaged_file
from podcast_mcp.project.io import require_episode_project_file
from podcast_mcp.project.upgrade import upgrade_workspace
from podcast_mcp.services.app import ProjectWorkspace, resolve_workspace_dir
from podcast_mcp.services.document import EpisodeService, TranscriptService
from podcast_mcp.services.document_sync import submit_host_command_result
from podcast_mcp.services.media import storage_in_ledger
from podcast_mcp.services.pipeline import WHISPER_MODEL_IDS

episode_app = typer.Typer(help="Manage episode projects.")


class OnOff(StrEnum):
    on = "on"
    off = "off"


@episode_app.command("init")
def episode_init(
    dir: Path = typer.Option(
        ..., "--dir", help="Episode workspace folder, as a full path (~ allowed)"
    ),
    name: str = typer.Option("episode", "--name", help="Episode display name"),
) -> None:
    ws = ProjectWorkspace.create_new(resolve_workspace_dir(dir), name=name)
    typer.echo(f"Created {ws.path}")


@episode_app.command("cat")
def episode_cat(
    project: Path = typer.Option(..., "--project", help="episode.sharecut"),
    snapshot: str | None = typer.Option(
        None,
        "--snapshot",
        help="History entry or saved snapshot id (history list): print that file as stored",
    ),
) -> None:
    """Print the project as readable JSON, transcripts included (the file itself is compact).

    With --snapshot, print one history or saved snapshot instead. Its words stay references,
    so it reads even when objects/ is incomplete.
    """
    from podcast_mcp.project.io import open_project, resolve_project_path
    from podcast_mcp.project.store import stored_snapshot_document

    if snapshot is not None:
        try:
            document = stored_snapshot_document(resolve_project_path(project), snapshot)
        except (OSError, ValueError) as exc:
            reason = " ".join(str(exc).split())
            typer.echo(f"Cannot read snapshot {snapshot}: {reason}", err=True)
            raise typer.Exit(1) from exc
        typer.echo(json.dumps(document, indent=2))
        return
    _, loaded = open_project(project)
    typer.echo(json.dumps(loaded.model_dump(mode="json", by_alias=True), indent=2))


@episode_app.command("add-track")
def track_add(
    project: Path = typer.Option(..., "--project", help="episode.sharecut"),
    id: str = typer.Option(..., "--id", help="Track id"),
    file: Path = typer.Option(..., "--file", help="Audio file, or a video file for its sound"),
    label: str | None = typer.Option(None, "--label", help="Display label"),
    role: str = typer.Option("dialogue", "--role", help="Track role"),
    speaker: str | None = typer.Option(None, "--speaker", help="Speaker name"),
) -> None:
    ws = ProjectWorkspace.open(project)
    msg = EpisodeService(ws).add_track(id, str(file), role=role, speaker=speaker, label=label)
    typer.echo(msg)


@episode_app.command("export-reaper")
def export_reaper(
    project: Path = typer.Option(..., "--project", help="Saved episode.sharecut"),
    output: Path = typer.Option(..., "--output", help="New directory for the portable package"),
) -> None:
    """Export an experimental editable REAPER project and its WAV media."""
    from podcast_mcp.services.media import export_reaper_session

    try:
        session = export_reaper_session(project, output)
    except OSError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(str(session))


@episode_app.command("export-aaf")
def export_aaf(
    project: Path = typer.Option(..., "--project", help="Saved episode.sharecut"),
    output: Path = typer.Option(..., "--output", help="New directory for the portable session"),
) -> None:
    """Export an experimental editable AAF session with embedded audio."""
    from podcast_mcp.services.media import export_aaf_session

    try:
        session = export_aaf_session(project, output)
    except OSError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(str(session))


@episode_app.command("export-audition")
def export_audition(
    project: Path = typer.Option(..., "--project", help="Saved episode.sharecut"),
    output: Path = typer.Option(..., "--output", help="New directory for the portable package"),
) -> None:
    """Export an experimental editable Audition session with WAV media."""
    from podcast_mcp.services.media import export_audition_session

    try:
        session = export_audition_session(project, output)
    except OSError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(str(session))


@episode_app.command("reorder-track")
def track_reorder(
    project: Path = typer.Option(..., "--project", help="episode.sharecut"),
    id: str = typer.Option(..., "--id", help="Track id"),
    index: int = typer.Option(..., "--index", help="0-based destination index"),
) -> None:
    out = submit_host_command_result(
        project,
        "ReorderTrack",
        {"track_id": id, "index": index},
        client_id=cli_actor(),
    )
    typer.echo(json.dumps(dict(out)))


@episode_app.command("set-track-volume")
def track_set_volume(
    project: Path = typer.Option(..., "--project", help="episode.sharecut"),
    id: str = typer.Option(..., "--id", help="Track id"),
    db: float = typer.Option(
        ..., "--db", help="Saved volume in dB (-60 to +12), on top of staging gain"
    ),
) -> None:
    out = submit_host_command_result(
        project,
        "SetTrackFader",
        {"track_id": id, "fader_db": db},
        client_id=cli_actor(),
    )
    typer.echo(json.dumps(dict(out)))


@episode_app.command("set-join-fade-limit")
def set_join_fade_limit(
    project: Path = typer.Option(..., "--project", help="episode.sharecut"),
    ms: int | None = typer.Option(
        None,
        "--ms",
        min=0,
        max=JOIN_FADE_LIMIT_MAX_MS,
        help=(
            f"Longest automatic join fade in ms (default 40, 0 to {JOIN_FADE_LIMIT_MAX_MS}): "
            "ShareCut picks each join's fade up to this length; fades you set yourself can be longer"
        ),
    ),
    reset: bool = typer.Option(False, "--reset", help="Return to the app default (40 ms)"),
) -> None:
    if reset == (ms is not None):
        raise typer.BadParameter("Pass exactly one of --ms or --reset.")
    out = submit_host_command_result(
        project,
        "SetJoinFadeLimit",
        {"ms": None if reset else ms},
        client_id=cli_actor(),
    )
    typer.echo(json.dumps(dict(out)))


@episode_app.command("set-agent-review")
def set_agent_review(
    project: Path = typer.Option(..., "--project", help="episode.sharecut"),
    mode: AgentReview = typer.Option(
        ...,
        "--mode",
        help="required: your assistants' edits wait for you in the Review Queue (default). "
        "off: your assistants apply edits directly; you can still undo them in History",
    ),
) -> None:
    """Choose whether the assistants you connect wait for your review. Host only."""
    out = submit_host_command_result(
        project, "SetAgentReview", {"mode": mode}, client_id=cli_actor()
    )
    shown = {"agent_review": out["agent_review"], "previous": out.get("previous", mode)}
    if out.get("unchanged"):
        shown["unchanged"] = True
    typer.echo(json.dumps(shown))


@episode_app.command(
    "set-room-tone-extract",
    help="Choose whether pipeline runs cut a room-tone bed for this episode.",
)
def set_room_tone_extract(
    project: Path = typer.Option(..., "--project", help="episode.sharecut"),
    mode: OnOff = typer.Option(
        ...,
        "--mode",
        help="on: pipeline runs cut a room-tone bed from each dialogue track. off: they skip it. "
        "Saved with the episode",
    ),
) -> None:
    out = submit_host_command_result(
        project, "SetRoomToneExtract", {"enabled": mode is OnOff.on}, client_id=cli_actor()
    )
    typer.echo(json.dumps(dict(out)))


@episode_app.command("upgrade")
def episode_upgrade(
    project: Path = typer.Option(..., "--project", help="Older episode.sharecut to upgrade"),
    output: Path = typer.Option(..., "--output", help="New workspace directory for the result"),
) -> None:
    result = upgrade_workspace(project, output)
    typer.echo(
        json.dumps(
            {
                "project": str(result.project),
                "from_version": result.from_version,
                "to_version": result.to_version,
            }
        )
    )


@episode_app.command("restore-file")
def episode_restore_file(
    project: Path = typer.Option(..., "--project", help="episode.sharecut that can't be read"),
) -> None:
    """Write a damaged project file again from its history. The damaged one stays beside it."""
    restored = restore_damaged_file(require_episode_project_file(project), storage_in_ledger)
    typer.echo(json.dumps(asdict(restored)))


@episode_app.command("set-track-mute")
def track_set_mute(
    project: Path = typer.Option(..., "--project", help="episode.sharecut"),
    id: str = typer.Option(..., "--id", help="Track id"),
    muted: bool = typer.Option(True, "--muted/--unmuted", help="Saved mix mute"),
) -> None:
    out = submit_host_command_result(
        project,
        "SetTrackMute",
        {"track_id": id, "muted": muted},
        client_id=cli_actor(),
    )
    typer.echo(json.dumps(dict(out)))


@episode_app.command("mark-streams-current")
def mark_streams_current(
    project: Path = typer.Option(..., "--project", help="episode.sharecut"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(json.dumps(EpisodeService(ws).mark_streams_current().model_dump()))


def transcribe_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track", help="Single track id"),
    model: str | None = typer.Option(
        None,
        "--model",
        help=f"Whisper model for this run (options: {', '.join(WHISPER_MODEL_IDS)}).",
    ),
) -> None:
    ws = ProjectWorkspace.open(project)
    track_ids = TranscriptService(ws, model=model).transcribe(track)
    typer.echo(f"Transcribed {len(track_ids)} track(s).")
    if not track_ids:
        typer.echo("Warning: no tracks were transcribed.", err=True)


def export_transcript_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    with new_files_only("export-transcript") as replaceable:
        result = TranscriptService(ws).export(["md"], replaceable=replaceable)
    typer.echo(f"Wrote {result.files[0].path}")


def info_cmd(
    project: Path = typer.Option(..., "--project"),
    as_json: bool = typer.Option(
        False, "--json", help="Emit the full project JSON instead of the summary."
    ),
) -> None:
    ws = ProjectWorkspace.open(project)
    if as_json:
        # document_sync holds an unredacted command payload for crash recovery (#575); this
        # output gets pasted into bug reports, so leave it out.
        typer.echo(
            json.dumps(ws.project.model_dump(exclude={"document_sync"}), indent=2, default=str)
        )
        return
    typer.echo(json.dumps(EpisodeService(ws).summary().model_dump(), indent=2))
