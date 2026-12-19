from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.edits.program_direct import LockedBy, duration_of, locks, switch_count
from podcast_mcp.engines.camera_frame import CameraFrame, Hole, HoleSpan, Picture
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import Director, EpisodeProject
from podcast_mcp.services.document.read_only_open import open_read_only
from podcast_mcp.services.media.video_program import ProgramEditOutcome, ProgramMode
from podcast_mcp.util.coded_error import CodedValueError


@dataclass(frozen=True)
class CameraFrameProbe:
    camera_id: str
    at_sec: float
    kind: Literal["frame", "hole"]
    result: CameraFrame | Hole
    picture: Picture


@dataclass(frozen=True)
class ProgramShotView:
    id: str
    start: float
    end: float
    cam: str
    also: list[str]
    layout: int
    source: str
    reviewed: bool
    reason: str | None
    locked_by: LockedBy | None


@dataclass(frozen=True)
class ProgramView:
    mode: ProgramMode
    director: dict[str, Any]
    switch_count: int
    summary: str
    shots: list[ProgramShotView]
    unreviewed_ids: list[str]
    unsynced_camera_ids: list[str]


def _video_project(project_path: Path | str) -> EpisodeProject:
    project = open_read_only(project_path).project
    if not project.timeline.cameras:
        raise CodedValueError("this project has no video", code="project_has_no_video")
    return project


def camera_frame_probe(project_path: Path | str, camera_id: str, at_sec: float) -> CameraFrameProbe:
    if not math.isfinite(at_sec) or at_sec < 0:
        raise CodedValueError(
            f"at_sec must be a finite number of seconds, zero or later; got {at_sec!r}",
            code="invalid_time",
        )
    project = _video_project(project_path)
    timeline = SessionTimeline(project)
    found = timeline.camera_frame_at(camera_id, at_sec)
    return CameraFrameProbe(
        camera_id=camera_id,
        at_sec=at_sec,
        kind="frame" if isinstance(found, CameraFrame) else "hole",
        result=found,
        picture=timeline.picture_at(at_sec),
    )


def program_show(project_path: Path | str) -> ProgramView:
    project = _video_project(project_path)
    program = project.timeline.program
    duration = duration_of(project)
    timeline = SessionTimeline(project, frozen=True)
    held = locks(project)
    count = switch_count(program.shots, duration)
    return ProgramView(
        mode="auto" if program.director.enabled else "manual",
        director={name: getattr(program.director, name) for name in Director.model_fields},
        switch_count=count,
        summary=ProgramEditOutcome(changed=False, switch_count=count).summary,
        shots=[
            ProgramShotView(
                id=s.id,
                start=s.start,
                end=s.end,
                cam=s.cam,
                also=list(s.also),
                layout=1 + len(s.also),
                source=s.source,
                reviewed=s.reviewed,
                reason=s.reason,
                locked_by=held.get(s.id),
            )
            for s in program.shots
        ],
        unreviewed_ids=[s.id for s in program.shots if s.source == "auto" and not s.reviewed],
        unsynced_camera_ids=[
            cam.id
            for cam in project.timeline.cameras
            if any(
                isinstance(span, HoleSpan) and span.hole.reason == "unsynced"
                for span in timeline.camera_spans(cam, 0.0, duration)
            )
        ],
    )
