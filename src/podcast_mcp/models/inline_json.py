from __future__ import annotations

from typing import Any

from podcast_mcp.models.video import Program


def timeline_video_fields(timeline: Any) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if timeline.cameras:
        data["cameras"] = [camera.model_dump(mode="json") for camera in timeline.cameras]
    if timeline.program != Program():
        data["program"] = timeline.program.model_dump(mode="json")
    return data
