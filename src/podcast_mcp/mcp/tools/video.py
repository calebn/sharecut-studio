from __future__ import annotations

from typing import Literal

from mcp.server import MCPServer

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.document import camera_frame_probe, program_show
from podcast_mcp.services.document_sync import submit_host_command_result
from podcast_mcp.util.coded_error import CodedValueError


def camera_frame_tool(project_path: str, camera_id: str, at_sec: float) -> str:
    return to_json(camera_frame_probe(project_path, camera_id, at_sec))


def video_program_tool(
    project_path: str,
    action: Literal["show", "mode", "params"],
    mode: Literal["auto", "manual"] | None = None,
    director: dict[str, float] | None = None,
) -> str:
    if action == "show":
        return to_json(program_show(project_path))
    if action == "mode":
        if mode is None:
            raise CodedValueError(
                "action mode needs mode: auto or manual", code="invalid_arguments"
            )
        return to_json(submit_host_command_result(project_path, "SetProgramMode", {"mode": mode}))
    if director is None:
        raise CodedValueError(
            "action params needs director: the settings to change", code="invalid_arguments"
        )
    return to_json(submit_host_command_result(project_path, "SetDirectorParams", director))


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
            "recut_window_sec; in auto a shot-length change re-cuts the show. Pinned, "
            "reviewed and open-comment shots never change. Each change is one undo step; an "
            "agent's change waits for the host. Codes: project_has_no_video, "
            "director_params_empty, invalid_director_params, invalid_arguments."
        )
    )(video_program_tool)
