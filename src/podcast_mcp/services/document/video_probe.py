from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from podcast_mcp.edits.program_direct import (
    LockedBy,
    comment_holds,
    locks,
    switch_count,
)
from podcast_mcp.engines.camera_frame import CameraFrame, Hole, Picture, camera_syncs
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import Director, EpisodeProject
from podcast_mcp.models.video import (
    Aspect,
    FrameBox,
    Overlay,
    OverlayKind,
    ShotSource,
    VideoFont,
)
from podcast_mcp.services.document.read_only_open import open_read_only
from podcast_mcp.services.media import (
    ProgramEditOutcome,
    ProgramMode,
    overlay_label,
    proposed_starts,
)
from podcast_mcp.util.coded_error import CodedValueError


@dataclass(frozen=True)
class CameraFrameProbe:
    camera_id: str
    at_sec: float
    kind: Literal["frame", "hole"]
    result: CameraFrame | Hole
    picture: Picture


class ProgramFramingView(BaseModel):
    model_config = ConfigDict(frozen=True)

    aspect: Aspect
    cx: float
    cy: float
    zoom: float
    whole: bool = False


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
    held_by_comment: str | None
    framing: list[ProgramFramingView]


class ProgramCameraView(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    label: str
    follows_track_id: str
    wide: bool
    synced: bool
    #: Its files, so a screen that lists them sees one come, go or get its sync.
    media_ids: list[str]
    synced_media_ids: list[str]
    #: By file, the second at which its timecode suggests it starts, for one that waits for a yes.
    proposed_starts: dict[str, float]
    #: Its crops, one for each aspect that has one.
    framing: list[ProgramFramingView]


class ProgramCaptionsView(BaseModel):
    model_config = ConfigDict(frozen=True)

    enabled: bool
    style_id: str | None
    max_lines: int


class ProgramColorsView(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    box: str
    highlight: str


class ProgramOutputView(BaseModel):
    model_config = ConfigDict(frozen=True)

    aspect: Aspect
    fps_num: int
    fps_den: int


class ProgramOverlayView(BaseModel):
    """What a timeline needs to draw an overlay; ``GET /api/video/overlays`` has the rest."""

    model_config = ConfigDict(frozen=True)

    id: str
    kind: OverlayKind
    #: The name on a title, or the file name of a picture or clip.
    label: str
    start: float
    end: float
    row: int
    #: The second of its clip that b-roll starts at, so its start can be drawn back that far.
    source_start: float


class ProgramView(BaseModel):
    model_config = ConfigDict(frozen=True)

    mode: ProgramMode
    director: dict[str, Any]
    switch_count: int
    summary: str
    cameras: list[ProgramCameraView]
    shots: list[ProgramShotView]
    overlays: list[ProgramOverlayView]
    unreviewed_ids: list[str]
    captions: ProgramCaptionsView
    colors: ProgramColorsView
    font: VideoFont
    outputs: list[ProgramOutputView]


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


def _framing_view(box: FrameBox) -> ProgramFramingView:
    return ProgramFramingView(
        aspect=box.aspect, cx=box.cx, cy=box.cy, zoom=box.zoom, whole=box.whole
    )


def _overlay_view(project: EpisodeProject, overlay: Overlay) -> ProgramOverlayView:
    return ProgramOverlayView(
        id=overlay.id,
        kind=overlay.kind,
        label=overlay_label(project, overlay),
        start=overlay.start,
        end=overlay.end,
        row=overlay.z,
        source_start=overlay.source_start,
    )


def program_view(project: EpisodeProject) -> ProgramView:
    program = project.timeline.program
    held = locks(project)
    commented = comment_holds(project)
    count = switch_count(program.shots)
    in_sync = [(cam, camera_syncs(project, cam)) for cam in project.timeline.cameras]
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
                synced=bool(syncs),
                media_ids=[media.id for media in cam.media],
                synced_media_ids=list(syncs),
                proposed_starts=dict(proposed_starts(project, cam)),
                framing=[_framing_view(box) for box in (cam.framing or {}).values()],
            )
            for cam, syncs in in_sync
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
                held_by_comment=commented.get(s.id),
                framing=[_framing_view(box) for box in (s.framing or {}).values()],
            )
            for s in program.shots
        ],
        overlays=[
            _overlay_view(project, overlay)
            for overlay in sorted(program.overlays, key=lambda o: (o.start, o.z, o.id))
        ],
        unreviewed_ids=[s.id for s in program.shots if s.source == "auto" and not s.reviewed],
        captions=ProgramCaptionsView(
            enabled=program.captions.enabled,
            style_id=program.captions.style_id,
            max_lines=program.captions.max_lines,
        ),
        colors=ProgramColorsView(
            text=program.colors.text,
            box=program.colors.box,
            highlight=program.colors.highlight,
        ),
        font=program.font,
        outputs=[
            ProgramOutputView(aspect=o.aspect, fps_num=o.fps_num, fps_den=o.fps_den)
            for o in program.outputs
        ],
    )


def program_show(project_path: Path | str) -> ProgramView:
    return program_view(_video_project(project_path))
