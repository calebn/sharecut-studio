from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from podcast_mcp.engines.camera_frame import CameraFrame, Hole, Picture
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.coded_error import CodedValueError


@dataclass(frozen=True)
class CameraFrameProbe:
    camera_id: str
    at_sec: float
    kind: Literal["frame", "hole"]
    result: CameraFrame | Hole
    picture: Picture


def camera_frame_probe(project_path: Path | str, camera_id: str, at_sec: float) -> CameraFrameProbe:
    if not math.isfinite(at_sec) or at_sec < 0:
        raise CodedValueError(
            f"at_sec must be a finite number of seconds, zero or later; got {at_sec!r}",
            code="invalid_time",
        )
    project = ProjectWorkspace.open(project_path, adopt=False).project
    if not project.timeline.cameras:
        raise CodedValueError("this project has no video", code="project_has_no_video")
    timeline = SessionTimeline(project)
    found = timeline.camera_frame_at(camera_id, at_sec)
    return CameraFrameProbe(
        camera_id=camera_id,
        at_sec=at_sec,
        kind="frame" if isinstance(found, CameraFrame) else "hole",
        result=found,
        picture=timeline.picture_at(at_sec),
    )
