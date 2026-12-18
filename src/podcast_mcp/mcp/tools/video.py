from __future__ import annotations

from mcp.server import MCPServer

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.video_probe import camera_frame_probe


def camera_frame_tool(project_path: str, camera_id: str, at_sec: float) -> str:
    return to_json(camera_frame_probe(project_path, camera_id, at_sec))


def register(mcp: MCPServer) -> None:
    mcp.tool(
        description=(
            "Read which frame one camera shows at a timeline second, and the picture the program "
            "shows there. Read-only. A project with no cameras is refused with project_has_no_video."
        )
    )(camera_frame_tool)
