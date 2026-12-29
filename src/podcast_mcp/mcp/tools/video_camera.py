from __future__ import annotations

from pathlib import Path
from typing import Literal

from mcp.server import MCPServer

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_host_command_result
from podcast_mcp.services.media import camera_label, check_camera_paths, list_cameras
from podcast_mcp.util.coded_error import CodedValueError


def video_cameras_tool(
    project_path: str,
    action: Literal["list", "check", "rename"] = "list",
    paths: list[str] | None = None,
    camera_id: str | None = None,
    storage_mode: Literal["auto", "reference", "clone", "copy"] = "auto",
    name: str | None = None,
) -> str:
    ws = ProjectWorkspace.open(project_path, adopt=False)
    if action == "list":
        rows = list_cameras(ws.project, ws.path.parent)
        return to_json({"cameras": [row.to_dict() for row in rows]})
    if action == "rename":
        if camera_id is None or name is None:
            raise CodedValueError(
                "action rename needs camera_id and name", code="invalid_arguments"
            )
        # Held for the host, the name still knows which camera it was meant for.
        meant = {"camera_id": camera_id, "instead_of": camera_label(ws, camera_id)}
        payload = {**meant, "label": name}
        return to_json(submit_host_command_result(project_path, "SetCameraLabel", payload))
    if not paths:
        raise CodedValueError("action check needs paths", code="invalid_arguments")
    full = [ws.path.parent / Path(path).expanduser() for path in paths]
    return to_json(check_camera_paths(ws, full, camera_id=camera_id, storage_mode=storage_mode))


def register(mcp: MCPServer) -> None:
    mcp.tool(
        description=(
            "Look at the show's cameras and at camera files to import (both read-only), or rename a "
            "camera. action list: "
            "every camera with its id, label, the track it follows, wide (it shows everyone) and "
            "its files; a file has media_id, name, path, state (present, changed for another "
            "file in its place, missing, or released for one that is only in the bucket), "
            "duration_sec, synced, and the sync it has: sync_method, confidence and starts_at_sec, the second at which the file starts in the recording lead_source_id. "
            "proposed marks a file that is not synced, whose timecode only suggests that start: "
            "the host takes it, with Use this place in Cameras or podcast video camera sync "
            "--use-timecode, and then checks the lips or a clap. "
            "The show uses a camera only where it is synced. action check: paths, camera files "
            "(for a new camera, or camera_id to add them to one) or one folder with everyone's; "
            "a path is absolute or from the project folder. For files it says per file how it "
            "would be kept (storage_mode), the bytes to copy and for previews, and refusal, why "
            "it can't come in; enough_space, and same_time when files look like two cameras. For "
            "a folder also cameras (who can come in, and the track each follows) and left_out with "
            "the reason. ready "
            "false means that nothing would come in. action rename: camera_id and name, what the "
            "camera is called on its buttons, shots, messages and hand-off files; one that got "
            "another name before the host approved it keeps that. An agent does not import, line up, relink or "
            "remove cameras: the host does it in the Video studio or with podcast video camera "
            "import, sync, relink and remove. Someone without a track can come in with the sound of "
            "their file (New person there, or import --new-person). Codes: "
            "invalid_arguments, camera_not_found, camera_name_changed, project_not_found."
        )
    )(video_cameras_tool)
