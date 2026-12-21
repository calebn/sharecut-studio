from __future__ import annotations

from typing import Literal

from mcp.server import MCPServer

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.document import camera_frame_probe, program_show
from podcast_mcp.services.document_sync import DocumentCommandType, submit_host_command_result
from podcast_mcp.util.coded_error import CodedValueError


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
    shot_id: str | None,
    cam: str | None,
    also: list[str] | None,
    start: float | None,
    end: float | None,
) -> tuple[DocumentCommandType, dict[str, object]]:
    if action == "mode":
        _need(action, mode=mode)
        return "SetProgramMode", {"mode": mode}
    if action == "params":
        _need(action, director=director)
        return "SetDirectorParams", dict(director or {})
    if action == "pin":
        _need(action, cam=cam, start=start)
        span = {"start": start} if end is None else {"start": start, "end": end}
        return "PinShot", {"cam": cam, **span, "also": also or []}
    if action == "unpin":
        return "UnpinShots", {"shot_ids": shot_ids, "start": start, "end": end}
    if action == "angle":
        _need(action, shot_id=shot_id, cam=cam)
        return "SetShotAngle", {"shot_id": shot_id, "cam": cam, "also": also or []}
    if action == "review":
        return "MarkShotsReviewed", {"shot_ids": shot_ids}
    raise CodedValueError(f"unknown action {action}", code="invalid_arguments")


def video_program_tool(
    project_path: str,
    action: Literal["show", "mode", "params", "pin", "unpin", "angle", "review"],
    mode: Literal["auto", "manual"] | None = None,
    director: dict[str, float] | None = None,
    shot_ids: list[str] | None = None,
    shot_id: str | None = None,
    cam: str | None = None,
    also: list[str] | None = None,
    start: float | None = None,
    end: float | None = None,
) -> str:
    if action == "show":
        return to_json(program_show(project_path))
    command, payload = _steer(action, mode, director, shot_ids, shot_id, cam, also, start, end)
    return to_json(submit_host_command_result(project_path, command, payload))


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
            "settings, switch count and every shot with its reason and lock. action mode: "
            "auto cuts the whole show now and re-cuts the window around each later edit; "
            "manual keeps the shots and edits only move them. action params: director is a "
            "dict of min_shot_sec, max_shot_sec, interjection_sec, lead_in_sec, "
            "recut_window_sec; in auto a shot-length change re-cuts the show. action pin: "
            "cam, start and optional end (and also for a split or grid) pins that range to a "
            "camera; with no end the pin runs to the next cut: the end of the shot under start, "
            "else the next shot's start, else the episode end. In "
            "auto the director heals the fragments beside the pin, and a pin overwrites "
            "whatever lies under its range. Each change replies shot_id, the shot a pin made or "
            "an angle changed. action unpin: shot_ids or start and end; it "
            "frees pinned or reviewed shots, and still_locked lists those an open comment "
            "holds. action angle: shot_id, cam (and also) re-angles one shot and pins "
            "it. action review: shot_ids, or none for every unreviewed director shot; do not "
            "call review as an agent, because reviewed means a person watched the shot. "
            "The director never re-cuts pinned, reviewed or open-comment shots. Host-only; "
            "the agent rules (changes HOLD, review Refuse) are enforced by the host-agent "
            "gate; each change is one undo step. Codes: project_has_no_video, "
            "director_params_empty, invalid_director_params, invalid_arguments (a pin "
            "outside the episode), invalid_payload, camera_not_found, camera_unsynced, camera_has_no_media_here, shot_not_found."
        )
    )(video_program_tool)
