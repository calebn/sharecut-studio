from __future__ import annotations

from pathlib import Path
from typing import Literal

from mcp.server import MCPServer

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import check_camera_paths, list_cameras
from podcast_mcp.util.coded_error import CodedValueError


def video_cameras_tool(
    project_path: str,
    action: Literal["list", "check"] = "list",
    paths: list[str] | None = None,
    camera_id: str | None = None,
    storage_mode: Literal["auto", "reference", "clone", "copy"] = "auto",
) -> str:
    ws = ProjectWorkspace.open(project_path, adopt=False)
    if action == "list":
        rows = list_cameras(ws.project, ws.path.parent)
        return to_json({"cameras": [row.to_dict() for row in rows]})
    if not paths:
        raise CodedValueError("action check needs paths", code="invalid_arguments")
    full = [ws.path.parent / Path(path).expanduser() for path in paths]
    return to_json(check_camera_paths(ws, full, camera_id=camera_id, storage_mode=storage_mode))


def register(mcp: MCPServer) -> None:
    mcp.tool(
        description=(
            "Look at the show's cameras and at camera files to import. Read-only. action list: "
            "every camera with its id, label, the track it follows, wide (it shows everyone) and "
            "its files; a file has media_id, name, path, state (present, changed for another "
            "file in its place, missing, or released for one that is only in the bucket), "
            "duration_sec, synced, and the sync it has: sync_method, confidence and starts_at_sec, the second at which the file starts in the recording lead_source_id. "
            "The show uses a camera only where it is synced. action check: paths, camera files "
            "(for a new camera, or camera_id to add them to one) or one folder with everyone's; "
            "a path is absolute or from the project folder. For files it says per file how it "
            "would be kept (storage_mode), the bytes to copy and for previews, and refusal, why "
            "it can't come in; enough_space, and same_time when files look like two cameras. For "
            "a folder also cameras (who can come in, and the track each follows) and left_out with "
            "the reason. ready "
            "false means that nothing would come in. An agent does not import, line up, relink or "
            "remove cameras: the host does it in the Video studio or with podcast video camera "
            "import, sync, relink and remove. Someone without a track can come in with the sound of "
            "their file (New person there, or import --new-person). Codes: invalid_arguments, project_not_found."
        )
    )(video_cameras_tool)
