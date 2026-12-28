from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import typer

from podcast_mcp.cli.agent_policy import new_files_only
from podcast_mcp.cli.cancel import CANCELLED_EXIT_CODE, sigint_cancel
from podcast_mcp.cli.video_camera import camera_app
from podcast_mcp.models.video import Aspect
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import camera_frame_probe, program_show
from podcast_mcp.services.document_sync import DocumentCommandType, submit_host_command_result
from podcast_mcp.services.media import (
    SocialClipRenderOptions,
    VideoExportRequest,
    VideoRenderOptions,
    camera_of_shot,
    export_caption_file,
    find_auto_framing,
    frame_all_shots,
    list_project_overlays,
    render_video_export,
    social_clip_request,
)
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.text import count_noun

if TYPE_CHECKING:
    from podcast_mcp.engines.video_captions import CaptionFormat
    from podcast_mcp.engines.video_reframe import AspectRatio

video_app = typer.Typer(help="Camera and picture probes.")
program_app = typer.Typer(
    help="Direct the camera Program: show it, set mode or settings, pin, unpin, angle, review."
)
video_app.add_typer(program_app, name="program")
overlay_app = typer.Typer(
    help="B-roll, stills and lower thirds: list, add, move, trim, update, fit, remove."
)
video_app.add_typer(overlay_app, name="overlay")
framing_app = typer.Typer(
    help="Crop the picture or show all of it: one shot, or every shot of a camera."
)
video_app.add_typer(framing_app, name="framing")
video_app.add_typer(camera_app, name="camera")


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


@program_app.command("wide")
def program_wide_cmd(
    camera: str = typer.Argument(..., help="Camera id"),
    project: Path = typer.Option(..., "--project"),
    off: bool = typer.Option(False, "--off", help="Use it as one person's angle again"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Say that a camera shows everyone, so the director uses it as the wide."""
    result = submit_host_command_result(
        project, "SetCameraWide", {"camera_id": camera, "wide": not off}
    )
    _echo(f"{camera} {'is not' if off else 'is'} the wide", result, json_out)


@program_app.command("follow")
def program_follow_cmd(
    camera: str = typer.Argument(..., help="Camera id"),
    track: str = typer.Argument(..., help="Dialogue track id"),
    project: Path = typer.Option(..., "--project"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Say whose picture a camera has, so the director shows it when they talk."""
    result = submit_host_command_result(
        project, "SetCameraFollows", {"camera_id": camera, "track_id": track}
    )
    _echo(f"{camera} follows {track}", result, json_out)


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


def _overlay_edit(
    project: Path, command: DocumentCommandType, done: str, json_out: bool, **given: object
) -> None:
    payload = {k: v for k, v in given.items() if v is not None}
    result = submit_host_command_result(project, command, payload)
    if json_out:
        typer.echo(json.dumps(dict(result), indent=2))
        return
    typer.echo(f"{done if result['changed'] else 'unchanged'} {result['overlay_id']}")
    if result.get("note"):
        typer.echo(result["note"])


def _framing(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise typer.BadParameter(f"not JSON: {exc}") from exc


_FRAMING_HELP = """A crop per aspect, as JSON: {"16:9": {"aspect": "16:9", "zoom": 1.2}}"""


@overlay_app.command("list")
def overlay_list_cmd(
    project: Path = typer.Option(..., "--project"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    found = list_project_overlays(ProjectWorkspace.open(project, adopt=False))
    if json_out:
        typer.echo(json.dumps(found.to_dict(), indent=2))
        return
    for item in found.overlays:
        typer.echo(
            f"{item.id} · {item.kind} {item.ref} · "
            f"{item.start_sec:g}s to {item.end_sec:g}s · row {item.z}"
            f"{' · plays its sound' if item.sound else ''}"
            f"{' · its sound was moved by hand' if item.sound_moved else ''}"
        )
    if not found.overlays:
        typer.echo("no overlays")


@overlay_app.command("add")
def overlay_add_cmd(
    kind: str = typer.Argument(..., help="broll, still or lower_third"),
    ref: str = typer.Argument(..., help="Media source id, or speaker or track id"),
    project: Path = typer.Option(..., "--project"),
    start: float = typer.Option(..., "--start", help="Timeline seconds"),
    end: float = typer.Option(..., "--end", help="Timeline seconds"),
    z: int | None = typer.Option(None, "--row", help="Row; a higher row shows on top"),
    media: str | None = typer.Option(
        None, "--media", help="File inside the project folder to add as this source"
    ),
    framing: Any = typer.Option(None, "--framing", parser=_framing, help=_FRAMING_HELP),
    source_start: float | None = typer.Option(
        None, "--from", help="B-roll: the second of its clip it starts at"
    ),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    _overlay_edit(
        project,
        "AddOverlay",
        "added",
        json_out,
        kind=kind,
        ref=ref,
        start=start,
        end=end,
        z=z,
        media_path=media,
        framing=framing,
        source_start=source_start,
    )


@overlay_app.command("move")
def overlay_move_cmd(
    overlay: str = typer.Argument(..., help="Overlay id"),
    project: Path = typer.Option(..., "--project"),
    start: float = typer.Option(..., "--start", help="Timeline seconds"),
    z: int | None = typer.Option(None, "--row", help="Row; a higher row shows on top"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    _overlay_edit(project, "MoveOverlay", "moved", json_out, overlay_id=overlay, start=start, z=z)


@overlay_app.command("trim")
def overlay_trim_cmd(
    overlay: str = typer.Argument(..., help="Overlay id"),
    project: Path = typer.Option(..., "--project"),
    start: float | None = typer.Option(None, "--start", help="Timeline seconds"),
    end: float | None = typer.Option(None, "--end", help="Timeline seconds"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    _overlay_edit(
        project, "TrimOverlay", "trimmed", json_out, overlay_id=overlay, start=start, end=end
    )


@overlay_app.command("update")
def overlay_update_cmd(
    overlay: str = typer.Argument(..., help="Overlay id"),
    project: Path = typer.Option(..., "--project"),
    ref: str | None = typer.Option(None, "--ref", help="Media source id, or speaker or track id"),
    media: str | None = typer.Option(
        None, "--media", help="File inside the project folder to add as this source"
    ),
    framing: Any = typer.Option(
        None, "--framing", parser=_framing, help=f"{_FRAMING_HELP}; {{}} clears it"
    ),
    start: float | None = typer.Option(None, "--start", help="Timeline seconds"),
    end: float | None = typer.Option(None, "--end", help="Timeline seconds"),
    z: int | None = typer.Option(None, "--row", help="Row; a higher row shows on top"),
    source_start: float | None = typer.Option(
        None, "--from", help="B-roll: the second of its clip it starts at"
    ),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    _overlay_edit(
        project,
        "UpdateOverlay",
        "changed",
        json_out,
        overlay_id=overlay,
        ref=ref,
        media_path=media,
        framing=framing,
        start=start,
        end=end,
        z=z,
        source_start=source_start,
    )


@overlay_app.command("text")
def overlay_text_cmd(
    overlay: str = typer.Argument(..., help="Id of a lower third"),
    project: Path = typer.Option(..., "--project"),
    name: str | None = typer.Option(
        None, "--name", help='Name to show; "" shows the speaker\'s own again'
    ),
    subtitle: str | None = typer.Option(
        None, "--subtitle", help='Smaller line under the name; "" takes it away'
    ),
    align: str | None = typer.Option(None, "--align", help="left, center or right"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Change what a lower third says and the side it stands on."""
    texts = {"name": name, "subtitle": subtitle, "align": align}
    _overlay_edit(project, "UpdateOverlay", "changed", json_out, overlay_id=overlay, **texts)


@overlay_app.command("fit")
def overlay_fit_cmd(
    overlay: str = typer.Argument(..., help="Id of b-roll or a still"),
    project: Path = typer.Option(..., "--project"),
    whole: bool = typer.Option(
        ...,
        "--whole/--fill",
        help="Show all of the picture with black beside it, or fill the frame and crop it",
    ),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Show all of a picture, or fill the frame with it. A new still shows whole, new b-roll fills."""
    payload = {"overlay_id": overlay, "whole": whole}
    _overlay_edit(project, "UpdateOverlay", "changed", json_out, **payload)


@overlay_app.command("sound")
def overlay_sound_cmd(
    overlay: str = typer.Argument(..., help="Id of b-roll"),
    project: Path = typer.Option(..., "--project"),
    on: bool = typer.Option(
        ..., "--on/--off", help="Play the sound of its file too, or only show the picture"
    ),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Play b-roll's own sound, on the track B-roll sound. It follows the b-roll. New b-roll is silent.

    A sound that was moved by hand no longer follows. --on lines it up with the b-roll again.
    """
    payload = {"overlay_id": overlay, "sound": on}
    _overlay_edit(project, "UpdateOverlay", "changed", json_out, **payload)


@overlay_app.command("remove")
def overlay_remove_cmd(
    overlay: str = typer.Argument(..., help="Overlay id"),
    project: Path = typer.Option(..., "--project"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    _overlay_edit(project, "RemoveOverlay", "removed", json_out, overlay_id=overlay)


def _picture_edit(
    project: Path,
    command: DocumentCommandType,
    done: str,
    json_out: bool,
    payload: Mapping[str, object],
) -> None:
    given = {k: v for k, v in payload.items() if v is not None}
    result = submit_host_command_result(project, command, given)
    if json_out:
        typer.echo(json.dumps(dict(result), indent=2))
        return
    typer.echo(done if result["changed"] else "unchanged")


def _framing_change(
    aspect: str,
    crop: tuple[float | None, float | None, float | None],
    whole: bool | None,
    clear: bool,
) -> dict[str, object]:
    if clear:
        if whole is not None:
            flag = "--whole" if whole else "--fill"
            raise typer.BadParameter(f"give --clear or {flag}, not both")
        return {"clear": aspect}
    cx, cy, zoom = crop
    box = {"aspect": aspect, "cx": cx, "cy": cy, "zoom": zoom, "whole": whole}
    return {"framing": {k: v for k, v in box.items() if v is not None}}


_ASPECT = typer.Option(..., "--aspect", help="16:9, 9:16 or 1:1")
_CX = typer.Option(
    None, "--cx", help="Center across the frame, 0 (left) to 1 (right)", show_default="0.5"
)
_CY = typer.Option(
    None, "--cy", help="Center down the frame, 0 (top) to 1 (bottom)", show_default="0.5"
)
_ZOOM = typer.Option(None, "--zoom", help="1 or more", show_default="1")
_WHOLE = typer.Option(
    None,
    "--whole/--fill",
    help="Show all of the picture, black beside it, or fill the frame with the crop it had",
)


@framing_app.command("shot")
def framing_shot_cmd(
    shot: str = typer.Argument(..., help="Shot id. A crop also pins the shot"),
    project: Path = typer.Option(..., "--project"),
    aspect: str = _ASPECT,
    cx: float | None = _CX,
    cy: float | None = _CY,
    zoom: float | None = _ZOOM,
    whole: bool | None = _WHOLE,
    clear: bool = typer.Option(False, "--clear", help="Remove the shot's crop for this aspect"),
    camera: str | None = typer.Option(
        None, "--camera", help="The camera the crop is for: refused once the shot shows another"
    ),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    change = _framing_change(aspect, (cx, cy, zoom), whole, clear)
    done = f"{'cleared' if clear else 'framed'} {shot} {aspect}"
    made_for = camera or camera_of_shot(ProjectWorkspace.open(project, adopt=False), shot)
    payload = {"shot_id": shot, "camera_id": made_for, **change}
    _picture_edit(project, "SetShotFraming", done, json_out, payload)


@framing_app.command("camera")
def framing_camera_cmd(
    camera: str = typer.Argument(..., help="Camera id"),
    project: Path = typer.Option(..., "--project"),
    aspect: str = typer.Option("16:9", "--aspect", help="16:9, 9:16 or 1:1"),
    cx: float | None = _CX,
    cy: float | None = _CY,
    zoom: float | None = _ZOOM,
    whole: bool | None = _WHOLE,
    clear: bool = typer.Option(False, "--clear", help="Remove the camera's crop for this aspect"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    change = _framing_change(aspect, (cx, cy, zoom), whole, clear)
    done = f"{'cleared' if clear else 'framed'} {camera} {aspect}"
    _picture_edit(project, "SetCameraFraming", done, json_out, {"camera_id": camera, **change})


def _frame_all_shots(project: Path, aspect: str, camera: str | None, json_out: bool) -> None:
    try:
        with sigint_cancel() as cancel_requested:
            done = frame_all_shots(
                ProjectWorkspace.open(project, adopt=False),
                partial(submit_host_command_result, project, "AutoFrameShots"),
                aspect=cast(Aspect, aspect),
                camera_id=camera,
                cancel_check=cancel_requested,
            )
    except CancelledProgress as exc:
        typer.echo("Cancelled. No crop was changed.", err=True)
        raise typer.Exit(CANCELLED_EXIT_CODE) from exc
    typer.echo(json.dumps(dict(done.to_dict()), indent=2) if json_out else done.summary)


@framing_app.command("auto")
def framing_auto_cmd(
    project: Path = typer.Option(..., "--project"),
    shot: str | None = typer.Option(None, "--shot", help="Frame this shot, which pins it"),
    camera: str | None = typer.Option(
        None, "--camera", help="Or this camera, with one crop for all its shots"
    ),
    all_shots: bool = typer.Option(
        False,
        "--all-shots",
        help="Each shot by itself, of --camera or of all; pinned shots keep a crop they have",
    ),
    aspect: str = typer.Option("9:16", "--aspect", help="16:9, 9:16 or 1:1"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Find the faces and crop around them; with no clear face nothing changes."""
    if all_shots:
        if shot is not None:
            raise typer.BadParameter("--all-shots takes --camera or nothing, not --shot")
        _frame_all_shots(project, aspect, camera, json_out)
        return
    ws = ProjectWorkspace.open(project, adopt=False)
    auto = find_auto_framing(ws, aspect=cast(Aspect, aspect), camera_id=camera, shot_id=shot)
    found = auto.found
    if found is None or auto.payload is None:
        kept = {
            "changed": False,
            "summary": auto.why_unchanged,
            "found": None if found is None else dict(found.to_dict()),
        }
        typer.echo(json.dumps(kept, indent=2) if json_out else auto.why_unchanged)
        return
    command: DocumentCommandType = "SetCameraFraming" if shot is None else "SetShotFraming"
    done = (
        f"framed {shot or camera} {aspect} at {found.cx:.2f}, {found.cy:.2f}, zoom {found.zoom:.2f}"
    )
    result = submit_host_command_result(project, command, auto.payload)
    if json_out:
        typer.echo(json.dumps({**result, "found": dict(found.to_dict())}, indent=2))
    else:
        typer.echo(done if result["changed"] else "unchanged")


@video_app.command("captions")
def video_captions_cmd(
    project: Path = typer.Option(..., "--project"),
    enabled: bool | None = typer.Option(None, "--on/--off", help="Burn captions in"),
    style: str | None = typer.Option(
        None, "--style", help="default, bold (in capitals) or clean (on a see-through box)"
    ),
    max_lines: int | None = typer.Option(None, "--max-lines", help="Most lines at once"),
    file: str | None = typer.Option(
        None, "--file", help="Write them to export/ as srt, vtt or ass, and change nothing"
    ),
    aspect: str | None = typer.Option(
        None, "--aspect", help="With --file: 16:9 (the usual one), 9:16, 1:1 or 4:5"
    ),
    mark_word: bool = typer.Option(
        False, "--mark-word", help="With --file ass: mark the word being said"
    ),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Change the burned-in captions, or write them to a file; what you leave out stays."""
    payload = {"enabled": enabled, "style_id": style, "max_lines": max_lines}
    if file is not None:
        if any(value is not None for value in payload.values()):
            raise typer.BadParameter(
                "--file writes the captions as they are set: change settings in a command of their own"
            )
        if mark_word and file != "ass":
            raise typer.BadParameter(
                "--mark-word goes with --file ass: SRT and VTT can't mark a word"
            )
        ws = ProjectWorkspace.open(project, adopt=False)
        with new_files_only(ws.project, "video.captions") as replaceable:
            made = export_caption_file(
                ws,
                fmt=cast("CaptionFormat", file),
                aspect=cast("AspectRatio", aspect or "16:9"),
                highlight_active_word=mark_word,
                replaceable=replaceable,
            )
        wrote = f"Wrote {made.output_relpath} ({count_noun(made.cue_count, 'caption')})"
        typer.echo(json.dumps(asdict(made), indent=2) if json_out else wrote)
        return
    if aspect is not None or mark_word:
        raise typer.BadParameter("--aspect and --mark-word go with --file")
    _picture_edit(project, "SetCaptions", "captions changed", json_out, payload)


@video_app.command("colors")
def video_colors_cmd(
    project: Path = typer.Option(..., "--project"),
    text: str | None = typer.Option(None, "--text", help="Name titles and captions, like FFFFFF"),
    box: str | None = typer.Option(None, "--box", help="The box behind them, like 0F172A"),
    highlight: str | None = typer.Option(
        None, "--highlight", help="The word being said, in captions that mark it, like FFD400"
    ),
    clear: bool = typer.Option(False, "--clear", help="Go back to the usual colors"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Change the show's colors in its video; what you leave out stays."""
    colors = {"text": text, "box": box, "highlight": highlight}
    # An unquoted # starts a comment in a shell, so a color works without it.
    payload = {k: v and f"#{v.removeprefix('#')}" for k, v in colors.items()}
    _picture_edit(
        project, "SetVideoColors", "colors changed", json_out, {**payload, "clear": clear or None}
    )


@video_app.command("font")
def video_font_cmd(
    font: str = typer.Argument(..., help="inter, nunito, source_serif or bebas_neue"),
    project: Path = typer.Option(..., "--project"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Set the font of the show's name titles and captions."""
    _picture_edit(project, "SetVideoFont", "font changed", json_out, {"font": font})


def _output_rate(text: str) -> dict[str, object]:
    aspect, _, rate = text.partition("=")
    num, _, den = rate.partition("/")
    try:
        return {"aspect": aspect, "fps_num": int(num), "fps_den": int(den or 1)}
    except ValueError as exc:
        raise typer.BadParameter("give ASPECT=FPS, like 16:9=30 or 9:16=30000/1001") from exc


@video_app.command("outputs")
def video_outputs_cmd(
    rates: list[Any] = typer.Argument(
        None, parser=_output_rate, help="ASPECT=FPS, like 16:9=30 or 9:16=30000/1001"
    ),
    project: Path = typer.Option(..., "--project"),
    clear: bool = typer.Option(False, "--clear", help="Go back to the preset frame rates"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Set the frame rate an aspect exports at; the aspects you leave out keep theirs.

    4:5 exports use the rate of 9:16.
    """
    if clear == bool(rates):
        raise typer.BadParameter("give at least one ASPECT=FPS, or --clear")
    change: dict[str, object] = {"clear": True} if clear else {"outputs": rates}
    _picture_edit(project, "SetOutputs", "outputs changed", json_out, change)


def _export(ws: ProjectWorkspace, request: VideoExportRequest, json_out: bool, op: str) -> None:
    with sigint_cancel() as cancel_requested, new_files_only(ws.project, op) as replaceable:
        try:
            result = render_video_export(
                ws, request, cancel_check=cancel_requested, replaceable=replaceable
            ).to_dict()
        except CancelledProgress:
            typer.echo("Export cancelled. A file from an earlier export is unchanged.", err=True)
            raise typer.Exit(CANCELLED_EXIT_CODE) from None
        cancelled = bool(result.get("cancelled"))
        if cancel_requested() and not cancelled:
            typer.echo("Cancel came too late.", err=True)
    if json_out:
        typer.echo(json.dumps(result, indent=2))
    else:
        for line in _exported_lines(result):
            typer.echo(line)
        for warning in result["warnings"]:
            typer.echo(f"Warning: {warning}", err=True)
    if cancelled:
        raise typer.Exit(CANCELLED_EXIT_CODE)
    if result.get("failed"):
        raise typer.Exit(1)


def _exported_lines(result: Mapping[str, Any]) -> list[str]:
    if "clips" in result:
        files = (f"{c['video_relpath']} ({c['duration_sec']:.1f} s)" for c in result["clips"])
        return [result["summary"], *files]
    path = result.get("output_relpath") or result["video_relpath"]
    return [f"Exported {path} ({result['duration_sec']:.1f} s, {result['encoder_used']})"]


@video_app.command("export")
def video_export_cmd(
    project: Path = typer.Option(..., "--project"),
    preset: str = typer.Option(
        "youtube_1080p",
        "--preset",
        help="youtube_4k, youtube_1080p, social_vertical, social_square or social_portrait",
    ),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Export the show as a video with the current mix, to export/."""
    options = VideoRenderOptions(preset_id=preset)
    _export(
        ProjectWorkspace.open(project),
        VideoExportRequest(program=options),
        json_out,
        "video.export",
    )


@video_app.command("clip")
def video_clip_cmd(
    clip_id: str | None = typer.Argument(
        None, help="A social clip's id, or a new name with a range"
    ),
    project: Path = typer.Option(..., "--project"),
    all_clips: bool = typer.Option(
        False, "--all", help="Every approved clip, each named after its title"
    ),
    start: float | None = typer.Option(
        None, "--start", help="Timeline seconds; the saved clip's own range when left out"
    ),
    end: float | None = typer.Option(None, "--end"),
    preset: str = typer.Option("social_vertical", "--preset", help="As for export"),
    captions: bool = typer.Option(False, "--captions", help="Burn the captions in"),
    mark_word: bool = typer.Option(
        True, "--mark-word/--no-mark-word", help="Mark the word being said in the captions"
    ),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Export one social clip, or with --all every approved one, as a video to export/clips/.

    With --all, a clip that can't be made doesn't stop the others. It then exits 1.
    """
    if all_clips and (clip_id is not None or start is not None or end is not None):
        raise typer.BadParameter("--all takes no clip, --start or --end")
    if clip_id is None and not all_clips:
        raise typer.BadParameter("give a clip, or --all for every approved one")
    ws = ProjectWorkspace.open(project)
    options = SocialClipRenderOptions(
        preset_id=preset,
        burn_captions=captions,
        highlight_active_word=mark_word,
        write_sidecar=False,
    )
    if clip_id is None:
        _export(ws, VideoExportRequest(all_clips=options), json_out, "video.clip")
        return
    clip = social_clip_request(ws, clip_id, start_sec=start, end_sec=end, options=options)
    _export(ws, VideoExportRequest(clip=clip), json_out, "video.clip")
