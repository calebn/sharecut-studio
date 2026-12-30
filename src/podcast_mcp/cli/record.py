from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import typer
from pydantic import BaseModel

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import RecordStaleLinksError, ShareService
from podcast_mcp.services.record import (
    LandBusyError,
    RecordControlService,
    RecordLandingError,
    RecordStateError,
    RecordUploadError,
    add_unused_video,
    delete_unused_video,
    record_video_status,
    refuse_removed_audio,
)
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError, describe_error

record_app = typer.Typer(help="Host control of a live recording room.")


def _svc(project: Path) -> RecordControlService:
    return RecordControlService(ProjectWorkspace.open(project))


def _invoke(project: Path, op: Callable[[RecordControlService], Any]) -> None:
    try:
        out = op(_svc(project))
    except FileNotFoundError as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    except (RecordStateError, RecordLandingError, CodedValueError) as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    shown = out.model_dump(mode="json") if isinstance(out, BaseModel) else out
    typer.echo(json.dumps(shown, indent=2))


def _run(
    project: Path, op: str, *, quiet_please: bool = False, without: list[str] | None = None
) -> None:
    def call(ctrl: RecordControlService) -> Any:
        if op == "state":
            return ctrl.snapshot()
        if op == "roster":
            return {"participants": ctrl.roster()}
        if op == "start":
            return ctrl.start(quiet_please=quiet_please, without=without or [])
        if op == "pause":
            return ctrl.pause()
        if op == "resume":
            return ctrl.resume()
        if op == "land":
            return ctrl.land()
        return ctrl.stop()

    _invoke(project, call)


@record_app.command("state")
def record_state(project: Path = typer.Option(..., "--project")) -> None:
    """Print the live record-session snapshot."""
    _run(project, "state")


@record_app.command("roster")
def record_roster(project: Path = typer.Option(..., "--project")) -> None:
    """Print connected participants."""
    _run(project, "roster")


@record_app.command("start")
def record_start(
    project: Path = typer.Option(..., "--project"),
    quiet_please: bool = typer.Option(
        False,
        "--quiet-please",
        help="Run the 3-second Quiet please countdown first (first take, when the room setting is on).",
    ),
    without: list[str] = typer.Option(
        [],
        "--without",
        help="Start without this guest, who has not accepted and will not be recorded. Repeat for more.",
    ),
) -> None:
    """Start a take (host only); immediate unless --quiet-please."""
    _run(project, "start", quiet_please=quiet_please, without=without)


@record_app.command("pause")
def record_pause(project: Path = typer.Option(..., "--project")) -> None:
    """Pause the current take."""
    _run(project, "pause")


@record_app.command("resume")
def record_resume(project: Path = typer.Option(..., "--project")) -> None:
    """Resume a paused take."""
    _run(project, "resume")


@record_app.command("stop")
def record_stop(project: Path = typer.Option(..., "--project")) -> None:
    """Stop the current take."""
    _run(project, "stop")


@record_app.command("room-tone")
def record_room_tone(project: Path = typer.Option(..., "--project")) -> None:
    """Ask every recorded device to capture one minute of room tone now (lobby or stopped)."""
    _invoke(project, lambda ctrl: ctrl.room_tone_countdown())


@record_app.command("pre-roll")
def record_pre_roll(
    project: Path = typer.Option(..., "--project"),
    on: bool = typer.Option(
        ...,
        "--on/--off",
        help="Turn the 3-second Quiet please countdown before the first take on or off.",
    ),
) -> None:
    """Set the Quiet please countdown for this room (new rooms inherit it)."""
    _invoke(project, lambda ctrl: ctrl.set_pre_roll(on))


@record_app.command("guests-see-notes")
def record_guests_see_notes(
    project: Path = typer.Option(..., "--project"),
    on: bool = typer.Option(
        ...,
        "--on/--off",
        help="Let guests see other people's live comments in the recording room.",
    ),
) -> None:
    """Set whether guests see other people's live comments in this room."""
    _invoke(project, lambda ctrl: ctrl.set_guests_see_notes(on))


@record_app.command("target")
def record_target(
    project: Path = typer.Option(..., "--project"),
    target: str = typer.Argument(
        "end",
        help=(
            "Where the session lands: end, start, or a JSON object for insert "
            '({"kind":"insert","at_sec":12.5}) or replace '
            '({"kind":"replace","from_sec":12.5,"to_sec":20,"track_ids":["p_host"]})'
        ),
    ),
) -> None:
    """Set where this room's session lands (before the first take)."""
    _invoke(project, lambda ctrl: ctrl.set_target(target))


@record_app.command("marker")
def record_marker(
    project: Path = typer.Option(..., "--project"),
    body: str = typer.Option("Marker", "--body", help="Comment text"),
) -> None:
    """Stamp the open take now; `land` turns it into a timeline comment."""
    _invoke(project, lambda ctrl: ctrl.marker(body))


@record_app.command("land")
def record_land(project: Path = typer.Option(..., "--project")) -> None:
    """Land saved full-quality recordings into raw/ and place clips on the timeline."""
    _run(project, "land")


@record_app.command("discard-take")
def record_discard_take(
    project: Path = typer.Option(..., "--project"),
    take_index: int = typer.Option(..., "--take-index"),
) -> None:
    """Delete a terminal take before landing; refused while its recordings are still saving.

    Camera video already saved on this computer is kept until you delete it."""
    _invoke(project, lambda ctrl: ctrl.discard_take(take_index))


@record_app.command("refuse-removed-audio")
def record_refuse_removed_audio(
    project: Path = typer.Option(..., "--project"),
    session_id: str = typer.Option(..., "--session-id"),
    participant_id: str = typer.Option(..., "--participant-id"),
) -> None:
    """Accept no more audio from a removed guest, for one session. Can't be undone.

    What is in the episode stays. A complete take file their page already sent to this
    computer can still land, as can camera video already sent.
    """
    try:
        out = refuse_removed_audio(
            ProjectWorkspace.open(project).project, session_id, participant_id
        )
    except (CodedValueError, CodedKeyError, LandBusyError, RecordUploadError) as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(out, indent=2))


@record_app.command("tracks")
def record_tracks(project: Path = typer.Option(..., "--project")) -> None:
    """Show which track each person lands on: matched by name to an existing track, new, or ambiguous (two people or tracks share a name, or the track is already used by someone else)."""
    _invoke(project, lambda ctrl: ctrl.tracks())


@record_app.command("video")
def record_video(project: Path = typer.Option(..., "--project")) -> None:
    """Show each person's camera video per session: saved, coming, held or refused, and why.

    ``unused`` lists the files on this computer that the project does not use.
    """
    try:
        out = record_video_status(ProjectWorkspace.open(project).project)
    except FileNotFoundError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(out, indent=2))


def _on_unused_video(
    action: Callable[..., Any],
    project: Path,
    session_id: str,
    participant_id: str,
    take_index: int | None,
    segment_index: int | None,
) -> None:
    if segment_index is not None and take_index is None:
        typer.echo("--segment-index needs --take-index.", err=True)
        raise typer.Exit(1)
    segments = None
    if take_index is not None and segment_index is not None:
        segments = [(take_index, segment_index)]
    try:
        out = action(
            ProjectWorkspace.open(project),
            session_id,
            participant_id,
            segments=segments,
            take_index=take_index,
        )
    except (FileNotFoundError, CodedValueError, RecordUploadError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(out, indent=2))


@record_app.command("video-add")
def record_video_add(
    project: Path = typer.Option(..., "--project"),
    session_id: str = typer.Option(..., "--session-id"),
    participant_id: str = typer.Option(..., "--participant-id"),
    take_index: int | None = typer.Option(None, "--take-index"),
    segment_index: int | None = typer.Option(None, "--segment-index"),
) -> None:
    """Put held camera video on the timeline (`record video` lists it as unused).

    Without --take-index, adds all that can be added. A discarded take's video and damaged
    or unreadable files can't be added. A failed result stays listed; reason waiting_audio
    means the person's audio is not on the timeline yet.
    """
    _on_unused_video(
        add_unused_video, project, session_id, participant_id, take_index, segment_index
    )


@record_app.command("video-delete")
def record_video_delete(
    project: Path = typer.Option(..., "--project"),
    session_id: str = typer.Option(..., "--session-id"),
    participant_id: str = typer.Option(..., "--participant-id"),
    take_index: int | None = typer.Option(None, "--take-index"),
    segment_index: int | None = typer.Option(None, "--segment-index"),
) -> None:
    """Delete camera video that the project does not use. It can't be undone.

    This may be the only copy. Without --take-index, deletes everything `record video` lists
    as unused for this person in the session.
    """
    _on_unused_video(
        delete_unused_video, project, session_id, participant_id, take_index, segment_index
    )


@record_app.command("assign-track")
def record_assign_track(
    project: Path = typer.Option(..., "--project"),
    participant: str = typer.Option(
        ..., "--participant", help="Participant id from `record tracks`"
    ),
    track: str = typer.Option(
        ..., "--track", help='An existing track id, or "new" for a new track'
    ),
) -> None:
    """Correct which track a person's recordings land on, until the session is accepted.

    Staged takes move in one undo step; before landing the choice is remembered. The same track again pins it; `new` dismisses an ambiguous flag.
    """
    _invoke(project, lambda ctrl: ctrl.assign_track(participant, track))


def echo_live_keys_note(room: Mapping[str, Any]) -> None:
    """On a media server, links made here carry no keys for the room's encrypted live media (#6557)."""
    if note := room.get("live_keys_note") or ShareService.live_keys_note():
        typer.echo(f"\nNote: {note}", err=True)


def echo_stale_record_room(exc: RecordStaleLinksError) -> None:
    """A new room minted while earlier rooms' links may still work: its result, then how to end them."""
    typer.echo(json.dumps(exc.room, indent=2))
    echo_live_keys_note(exc.room)
    if exc.unverified:
        earlier = (
            "Earlier rooms could not be checked. Their invite links may still work. "
            "Run podcast review list-shares --project PROJECT to find their session IDs."
        )
    else:
        stale_ids = ", ".join(exc.stale_session_ids)
        earlier = f"Earlier rooms may still have working links: {stale_ids}."
    typer.echo(
        f"Error: New record room {exc.session_id} is ready. {earlier} "
        "To end an earlier room, run podcast review revoke-share "
        "--project PROJECT --session-id SESSION_ID. "
        "Replace PROJECT with the project file and SESSION_ID with an earlier room's ID. "
        f"Creating another room ends every room it can, including this one. (code {exc.code})",
        err=True,
    )
