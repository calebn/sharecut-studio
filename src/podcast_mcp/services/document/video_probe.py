from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from podcast_mcp.edits.program_direct import LockedBy, duration_of, locks, switch_count
from podcast_mcp.engines.camera_frame import CameraFrame, Hole, HoleSpan, Picture
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import Director, EpisodeProject
from podcast_mcp.models.video import ShotSource
from podcast_mcp.services.document.read_only_open import open_read_only
from podcast_mcp.services.media import ProgramEditOutcome, ProgramMode
from podcast_mcp.util.coded_error import CodedValueError


@dataclass(frozen=True)
class CameraFrameProbe:
    camera_id: str
    at_sec: float
    kind: Literal["frame", "hole"]
    result: CameraFrame | Hole
    picture: Picture


class ProgramShotView(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    start: float
    end: float
    cam: str
    also: list[str]
    layout: int
    source: ShotSource
    reviewed: bool
    reason: str | None
    locked_by: LockedBy | None


class ProgramCameraView(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    label: str
    follows_track_id: str
    wide: bool
    synced: bool


class ProgramView(BaseModel):
    model_config = ConfigDict(frozen=True)

    mode: ProgramMode
    director: dict[str, Any]
    switch_count: int
    summary: str
    cameras: list[ProgramCameraView]
    shots: list[ProgramShotView]
    unreviewed_ids: list[str]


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


def program_view(project: EpisodeProject) -> ProgramView:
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
        cameras=[
            ProgramCameraView(
                id=cam.id,
                label=cam.label,
                follows_track_id=cam.follows_track_id,
                wide=cam.wide,
                synced=not any(
                    isinstance(span, HoleSpan) and span.hole.reason == "unsynced"
                    for span in timeline.camera_spans(cam, 0.0, duration)
                ),
            )
            for cam in project.timeline.cameras
        ],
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
    )


def program_show(project_path: Path | str) -> ProgramView:
    return program_view(_video_project(project_path))
