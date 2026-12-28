from __future__ import annotations

from functools import partial
from typing import Any, Literal

from mcp.server import MCPServer

from podcast_mcp.export.names import ExportFilesExistError
from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.models.actor import must_ask
from podcast_mcp.models.irreversible import Effect
from podcast_mcp.models.video import Aspect, OverlayKind
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import camera_frame_probe, program_show
from podcast_mcp.services.document_sync import DocumentCommandType, submit_host_command_result
from podcast_mcp.services.media import (
    camera_label,
    camera_of_shot,
    find_auto_framing,
    frame_all_shots,
    list_project_overlays,
    render_video_export,
    video_export_request,
)
from podcast_mcp.services.pipeline import held_video_request
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import current_cancel_check

_OVERLAY_COMMANDS: dict[str, DocumentCommandType] = {
    "add": "AddOverlay",
    "move": "MoveOverlay",
    "trim": "TrimOverlay",
    "update": "UpdateOverlay",
    "remove": "RemoveOverlay",
}
_OVERLAY_LOOK = {"framing", "whole", "source_start", "sound", "name", "subtitle", "align"}
_PICTURE_COMMANDS: dict[str, DocumentCommandType] = {
    "frame_shot": "SetShotFraming",
    "frame_camera": "SetCameraFraming",
    "captions": "SetCaptions",
    "colors": "SetVideoColors",
    "font": "SetVideoFont",
    "outputs": "SetOutputs",
}


def camera_frame_tool(project_path: str, camera_id: str, at_sec: float) -> str:
    return to_json(camera_frame_probe(project_path, camera_id, at_sec))


def _need(action: str, **named: object) -> None:
    missing = [name for name, value in named.items() if value is None]
    if missing:
        raise CodedValueError(
            f"action {action} needs {', '.join(missing)}", code="invalid_arguments"
        )


def _steer(
    action: str,
    mode: str | None,
    director: dict[str, float] | None,
    shot_ids: list[str] | None,
    cam: str | None,
    also: list[str] | None,
    start: float | None,
    end: float | None,
    track_id: str | None,
    name: str | None,
) -> tuple[DocumentCommandType, dict[str, object]]:
    if action == "mode":
        _need(action, mode=mode)
        return "SetProgramMode", {"mode": mode}
    if action == "params":
        _need(action, director=director)
        return "SetDirectorParams", dict(director or {})
    if action in {"wide", "not_wide"}:
        _need(action, cam=cam)
        return "SetCameraWide", {"camera_id": cam, "wide": action == "wide"}
    if action == "follow":
        _need(action, cam=cam, track_id=track_id)
        return "SetCameraFollows", {"camera_id": cam, "track_id": track_id}
    if action == "rename":
        _need(action, cam=cam, name=name)
        return "SetCameraLabel", {"camera_id": cam, "label": name}
    if action == "pin":
        _need(action, cam=cam, start=start)
        span = {"start": start} if end is None else {"start": start, "end": end}
        return "PinShot", {"cam": cam, **span, "also": also or []}
    if action == "unpin":
        return "UnpinShots", {"shot_ids": shot_ids, "start": start, "end": end}
    if action == "angle":
        _need(action, shot_ids=shot_ids, cam=cam)
        if shot_ids is None or len(shot_ids) != 1:
            raise CodedValueError("action angle takes one shot", code="invalid_arguments")
        return "SetShotAngle", {"shot_id": shot_ids[0], "cam": cam, "also": also or []}
    if action == "review":
        return "MarkShotsReviewed", {"shot_ids": shot_ids}
    raise CodedValueError(f"unknown action {action}", code="invalid_arguments")


def video_program_tool(
    project_path: str,
    action: Literal[
        "show",
        "mode",
        "params",
        "wide",
        "not_wide",
        "follow",
        "rename",
        "pin",
        "unpin",
        "angle",
        "review",
    ],
    mode: Literal["auto", "manual"] | None = None,
    director: dict[str, float] | None = None,
    shot_ids: list[str] | None = None,
    cam: str | None = None,
    also: list[str] | None = None,
    start: float | None = None,
    end: float | None = None,
    track_id: str | None = None,
    name: str | None = None,
) -> str:
    if action == "show":
        return to_json(program_show(project_path))
    command, payload = _steer(
        action, mode, director, shot_ids, cam, also, start, end, track_id, name
    )
    if action == "rename" and cam is not None:
        # Held for the host, the name still knows which camera it was meant for.
        ws = ProjectWorkspace.open(project_path, adopt=False)
        payload["instead_of"] = camera_label(ws, cam)
    return to_json(submit_host_command_result(project_path, command, payload))


def video_overlay_tool(
    project_path: str,
    action: Literal["list", "add", "move", "trim", "update", "remove"],
    overlay_id: str | None = None,
    kind: OverlayKind | None = None,
    ref: str | None = None,
    start: float | None = None,
    end: float | None = None,
    z: int | None = None,
    media_path: str | None = None,
    look: dict[str, object] | None = None,
) -> str:
    if action == "list":
        ws = ProjectWorkspace.open(project_path, adopt=False)
        return to_json(list_project_overlays(ws).to_dict())
    if action not in _OVERLAY_COMMANDS:
        raise CodedValueError(f"unknown action {action}", code="invalid_arguments")
    given = {
        "overlay_id": overlay_id,
        "kind": kind,
        "ref": ref,
        "start": start,
        "end": end,
        "z": z,
        "media_path": media_path,
    }
    if look is not None and not look.keys() <= _OVERLAY_LOOK:
        raise CodedValueError(
            f"look takes only {', '.join(sorted(_OVERLAY_LOOK))}", code="invalid_payload"
        )
    payload = {k: v for k, v in {**given, **(look or {})}.items() if v is not None}
    return to_json(submit_host_command_result(project_path, _OVERLAY_COMMANDS[action], payload))


def _auto_frame(
    project_path: str, shot_id: str | None, camera_id: str | None, aspect: Aspect
) -> dict[str, object]:
    ws = ProjectWorkspace.open(project_path, adopt=False)
    auto = find_auto_framing(ws, aspect=aspect, camera_id=camera_id, shot_id=shot_id)
    found = None if auto.found is None else dict(auto.found.to_dict())
    if auto.payload is None:
        return {"changed": False, "summary": auto.why_unchanged, "found": found}
    command = _PICTURE_COMMANDS["frame_camera" if shot_id is None else "frame_shot"]
    return {**submit_host_command_result(project_path, command, auto.payload), "found": found}


def _auto_frame_all(project_path: str, camera_id: str | None, aspect: Aspect) -> dict[str, object]:
    done = frame_all_shots(
        ProjectWorkspace.open(project_path, adopt=False),
        partial(submit_host_command_result, project_path, "AutoFrameShots"),
        aspect=aspect,
        camera_id=camera_id,
        cancel_check=current_cancel_check(),
    )
    return dict(done.to_dict())


def video_picture_tool(
    project_path: str,
    action: Literal[
        "frame_shot",
        "frame_camera",
        "auto_frame",
        "auto_frame_all",
        "captions",
        "colors",
        "font",
        "outputs",
    ],
    shot_id: str | None = None,
    camera_id: str | None = None,
    framing: dict[str, object] | None = None,
    clear: Aspect | bool | None = None,
    look: dict[str, object] | None = None,
    outputs: list[dict[str, object]] | None = None,
    aspect: Aspect | None = None,
) -> str:
    if action in {"auto_frame", "auto_frame_all"}:
        everything = action == "auto_frame_all"
        rest = (framing, clear, look, outputs, shot_id if everything else None)
        if any(value is not None for value in rest):
            takes = "camera_id or nothing" if everything else "shot_id or camera_id"
            raise CodedValueError(f"{action} takes {takes}, and aspect", code="invalid_payload")
        if everything:
            return to_json(_auto_frame_all(project_path, camera_id, aspect or "9:16"))
        return to_json(_auto_frame(project_path, shot_id, camera_id, aspect or "9:16"))
    if action not in _PICTURE_COMMANDS:
        raise CodedValueError(f"unknown action {action}", code="invalid_arguments")
    if action == "frame_shot" and shot_id is not None and camera_id is None:
        # Held for the host, the crop still knows which picture it was made for.
        camera_id = camera_of_shot(ProjectWorkspace.open(project_path, adopt=False), shot_id)
    given = {
        "shot_id": shot_id,
        "camera_id": camera_id,
        "framing": framing,
        "clear": clear,
        "outputs": outputs,
        "aspect": aspect,
        **(look or {}),
    }
    payload = {k: v for k, v in given.items() if v is not None}
    return to_json(submit_host_command_result(project_path, _PICTURE_COMMANDS[action], payload))


def export_video_tool(
    project_path: str,
    preset: str | None = None,
    clip_id: str | None = None,
    start_s: float | None = None,
    end_s: float | None = None,
    burn_captions: bool = False,
    mark_word: bool = True,
    all_clips: bool = False,
) -> str:
    ws = ProjectWorkspace.open(project_path)
    ranged = start_s is not None or end_s is not None
    if all_clips and (clip_id is not None or ranged):
        raise CodedValueError(
            "all_clips takes no clip_id, start_s or end_s", code="invalid_arguments"
        )
    if clip_id is None and (ranged or (burn_captions and not all_clips)):
        raise CodedValueError(
            "start_s, end_s and burn_captions need clip_id", code="invalid_arguments"
        )
    of_show = clip_id is None and not all_clips
    asked: dict[str, Any] = {
        "preset": preset or ("youtube_1080p" if of_show else "social_vertical"),
        "clip_id": clip_id,
        "all_clips": all_clips,
        "start_s": start_s,
        "end_s": end_s,
        "burn_captions": burn_captions,
        "mark_word": mark_word,
    }
    request = video_export_request(ws, **asked)
    try:
        done = render_video_export(
            ws,
            request,
            cancel_check=current_cancel_check(),
            replaceable=() if must_ask(Effect.REPLACE_FILE) else None,
        )
        return to_json(done.to_dict())
    except ExportFilesExistError:
        held = held_video_request(ws.project, asked, request)
    return to_json(
        submit_host_command_result(project_path, "ExportVideo", held, client_id="mcp:host")
    )


_EXPORT_VIDEO = (
    "Export the show as a video to export/, with the cameras, overlays, captions (when "
    "they are on) and the current mix. preset is youtube_1080p (the usual one), "
    "youtube_4k, social_vertical, social_square or social_portrait. With clip_id, export "
    "one social clip to export/clips/ instead (social_vertical unless preset says "
    "otherwise): a saved clip uses its own range, and any other name needs start_s and "
    "end_s in timeline seconds. burn_captions draws the clip's captions, and mark_word "
    "(on) gives the word being said the highlight color. all_clips exports every approved "
    "clip in one go instead, each named after its title, with the same preset and "
    "captions: one that can't be made doesn't stop the others, summary says how many "
    "are done, and failed names each other one with its reason. It can take minutes. When the "
    "client cancels the request the export stops and an earlier file stays; a show's parts "
    "already made are used next time. warnings names the parts where the picture is black "
    "because no camera recorded there, and an encoder that had to be replaced; pass them "
    "on. Codes: no_video, missing_media, no_encoder, disk_full, "
    "no_text_drawing (this FFmpeg can't draw text), social_clip_not_found, "
    "unknown_export_preset, "
    "invalid_arguments (a bad range or clip name, or a camera that is not synced). At "
    "either agent review setting, a call with a file that is already there waits: the "
    "reply is pending_host_approval and nothing is rendered until the host approves it in "
    "Studio, so stop and do not retry."
)


def register(mcp: MCPServer) -> None:
    mcp.tool(
        description=(
            "Read which frame one camera shows at a timeline second, and the picture the program "
            "shows there. Read-only. A project with no cameras is refused with project_has_no_video."
        )
    )(camera_frame_tool)
    mcp.tool(
        description=(
            "Direct the episode's camera Program. action show (read-only): mode, director "
            "settings, switch count, every shot with its reason, lock and crops, each camera "
            "with its default crop, the captions and the export frame rates. action mode: "
            "auto cuts the whole show now and re-cuts the window around each later edit; "
            "manual keeps the shots and edits only move them. action params: director is a "
            "dict of min_shot_sec, max_shot_sec, interjection_sec, lead_in_sec, "
            "recut_window_sec; in auto a shot-length change re-cuts the show. action wide: cam is "
            "a camera that shows everyone (not_wide: it no longer is), which the director uses "
            "to cover cuts and break up long shots; in auto it re-cuts the show. action follow: "
            "cam and track_id, the dialogue track of the person that camera films, as after a "
            "speaker split; the camera needs a new sync only when that track plays another "
            "recording, and in auto the show is re-cut. action rename: cam and name, what the "
            "camera is called on its buttons, shots, messages and hand-off files; one that got another "
            "name before the host approved it keeps that (camera_name_changed). action pin: "
            "cam, start and optional end (and also for a split or grid) pins that range to a "
            "camera; a grid closes up while one of its cameras has no picture, so each needs one "
            "somewhere in the range, and one of them all the way; with no end the pin runs to the next cut: the end of the shot under start, "
            "else the next shot's start, else the episode end. In "
            "auto the director heals the fragments beside the pin, and a pin overwrites "
            "whatever lies under its range. Each change replies shot_id, the shot a pin made or "
            "an angle changed. action unpin: shot_ids or start and end; it "
            "frees pinned or reviewed shots, and still_locked lists those an open comment "
            "holds. action angle: shot_ids with one shot, cam (and also) re-angles it and pins "
            "it; another cam drops the shot's crops. action review: shot_ids, or none for every unreviewed director shot; do not "
            "call review as an agent, because reviewed means a person watched the shot. "
            "The director never re-cuts pinned, reviewed or open-comment shots. Host-only; "
            "the agent rules (changes HOLD, review Refuse) are enforced by the host-agent "
            "gate; each change is one undo step. Codes: project_has_no_video, "
            "director_params_empty, invalid_director_params, invalid_arguments (a pin "
            "outside the episode), invalid_payload, camera_not_found, camera_unsynced, camera_has_no_media_here, shot_not_found."
        )
    )(video_program_tool)
    mcp.tool(
        description=(
            "Read and change the video overlays: b-roll clips, stills and speaker lower thirds "
            "that show over the cameras. Times are timeline seconds. action list (read-only): "
            "every overlay with its id, kind, start_sec, end_sec, ref, row z and media. "
            "action add: kind (broll, still or lower_third), ref, start, end and optional z, "
            "look and media_path. ref is a media source id for broll and still, and a "
            "speaker or track id for lower_third, which shows that speaker's name. look is an "
            "object with, for broll and still, whole (true shows all of the picture with black beside it, false fills the frame and crops it; "
            "a new still shows whole and new broll fills unless told otherwise), framing (a box per aspect, {} to clear), for broll source_start (the "
            "second of its clip it starts at) and sound (true plays its file's own sound too, on a track of its own that follows the b-roll, false leaves it silent, as new broll is) and, for a lower_third, name "
            "(shown for the speaker's own), subtitle (a smaller line under it, such as a role) "
            'and align (left, center or right); "" clears name or subtitle. media_path '
            "names a file inside the project folder and adds it as source ref in the same step. "
            "The reply names the new overlay_id, and source_id if a source was added; note, if set, tells about the sound. action "
            "move: overlay_id, start and optional z; it keeps its length. action trim: "
            "overlay_id and start, end or both; trimming the start of b-roll skips that much of "
            "its clip, and it goes back no further than the clip's first frame. action update: overlay_id and any of ref, media_path, look, start, end and z, "
            "all in one step; what look leaves out stays. action remove: "
            "overlay_id. One row (z) holds one overlay at a time, and a higher row shows on "
            "top. Overlays move with later cuts and inserts by themselves. Host-only; an "
            "agent's change waits for the host; each change is one undo step. Codes: "
            "project_has_no_video, overlay_not_found, missing_media, invalid_path (outside "
            "the project folder), invalid_payload (a missing or bad field, or end not after "
            "start), invalid_arguments (the row is taken there, or a trim under 0.05 s)."
        )
    )(video_overlay_tool)
    mcp.tool(
        description=(
            "Change how the finished picture looks: the crop of a shot or a camera, the "
            "captions, their colors and font, and the export frame rates. Read them with video_program_tool action "
            "show. framing is one crop box: aspect (16:9, 9:16 or 1:1), cx and cy (the center, "
            "0 to 1 across and down, default 0.5) and zoom (1 or more, default 1), or whole true "
            "to show all of the picture with black beside it, as for an upright phone in a wide show; its crop stays for whole false. action "
            "frame_shot: shot_id and framing, or clear with the aspect whose crop to remove; a "
            "shot keeps one crop per aspect, and a crop pins the shot so the director keeps it. "
            "The crop is for camera_id, or for the camera the shot shows now, and is refused once the shot shows another. Clearing leaves the pin. action frame_camera: camera_id and framing, or clear as "
            "above; its shots with no crop of their own use the one for their aspect. action auto_frame: shot_id or "
            "camera_id, and aspect (9:16 unless given); it looks for faces and saves the crop as "
            "frame_shot or frame_camera would, and found says what it saw (a change held for the host gives the crop in its summary instead). With no clear face "
            "nothing changes, nor where all of the picture shows (whole), and a crop that someone changed meanwhile stays (crop_changed). action auto_frame_all: "
            "aspect, and camera_id for only its shots; it looks at every shot by itself and saves a crop for each in one undo step, without pinning any. Pinned shots keep a crop they "
            "have, a shot without a clear face uses its camera's, and summary says how many of "
            "each; it takes a minute or more for a long show, and a cancel changes nothing. action captions: look, an object "
            "with any of enabled, style_id (default, bold in capitals, or clean on a see-through box) "
            "and max_lines; the rest stay. action colors: look, an object with any of text (name "
            "titles and captions), box (behind them) and highlight (the word being said, where "
            "captions mark it), each #RRGGBB, or clear true for the usual ones. action font: "
            "look with font, for name titles and captions: inter (the usual one), nunito (round), "
            "source_serif or bebas_neue (tall, only capitals). action outputs: "
            "outputs, a list of {aspect, fps_num, fps_den} to export at (30000 over 1001 is "
            "29.97); 4:5 exports use the rate of 9:16; the aspects left out keep theirs, or clear "
            "true for the presets' own rates again. Host-only; an "
            "agent's change waits for the host; each change is one undo step. Codes: "
            "project_has_no_video, shot_not_found, camera_not_found, crop_changed, model_needed (auto_frame and "
            "auto_frame_all need the face finder), video_metadata_missing (the camera has no video), "
            "invalid_arguments (auto_frame with neither or both ids), invalid_payload (a "
            "missing, extra or out-of-range field)."
        )
    )(video_picture_tool)
    mcp.tool(description=_EXPORT_VIDEO)(export_video_tool)
