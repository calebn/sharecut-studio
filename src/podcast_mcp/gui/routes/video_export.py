"""Host-only HTTP adapter for video export readiness, hand-off and renders."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Literal, TypeVar

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr

from podcast_mcp.gui.response_schemas_media import ExportJobStartedResponse
from podcast_mcp.gui.routes.deps import coded_exception_error, coded_http_error, resolve_project
from podcast_mcp.models import load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs import JobManager, JobSlotBusyError
from podcast_mcp.services.media import (
    SocialClipRenderOptions,
    VideoExportRequest,
    VideoRenderOptions,
    check_video_export_readiness,
    export_video_handoff,
    restore_freed,
    social_clip_request,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.redact import mentions_host_path
from podcast_mcp.util.video_gate import video_enabled

router = APIRouter()
_T = TypeVar("_T")

_NOT_FOUND_CODES = frozenset({"missing_media"})
_CONFLICT_CODES = frozenset({"no_video", "project_changed", "source_released", "video_not_ready"})
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
#: In place of a message that names a folder of this computer.
_CHECK_FILES = "Look in Cameras for one that is missing or can't be read."
_HIDDEN_BLOCKER = f"A file of this show can't be used. {_CHECK_FILES}"
_HIDDEN_WARNING = f"A file of this show may have a problem. {_CHECK_FILES}"

PresetId = Literal[
    "youtube_4k",
    "youtube_1080p",
    "social_vertical",
    "social_square",
    "social_portrait",
]
HandoffFormat = Literal["otio", "fcpxml"]
DeliverReadinessStatus = Literal["ready", "blocked", "warning"]
EncoderTier = Literal["hw", "openh264", "none"]


class _FromAttr(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class _StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VideoHandoffExportRequest(_StrictInput):
    fmt: HandoffFormat = "otio"
    output_path: StrictStr | None = None
    master_audio_path: StrictStr | None = None


class VideoExportRenderRequest(_StrictInput):
    preset_id: PresetId = "youtube_1080p"
    output_path: StrictStr | None = None
    master_audio_path: StrictStr | None = None
    cache_dir_rel: StrictStr | None = None
    allow_hevc_hardware: StrictBool = False
    require_master_audio: StrictBool = True


class SocialVideoClipRenderRequest(_StrictInput):
    clip_id: StrictStr = Field(..., min_length=1)
    start_sec: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)
    end_sec: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)
    preset_id: PresetId = "social_vertical"
    burn_captions: StrictBool = False
    highlight_active_word: StrictBool = False
    write_sidecar: StrictBool = True
    require_master_audio: StrictBool = True
    allow_hevc_hardware: StrictBool = False
    master_audio_path: StrictStr | None = None


class SocialVideoClipsRenderRequest(_StrictInput):
    preset_id: PresetId = "social_vertical"
    burn_captions: StrictBool = False
    highlight_active_word: StrictBool = False


class FrameRateResponse(_FromAttr):
    num: int
    den: int
    fps: float


class VideoExportReadinessResponse(_FromAttr):
    visible: bool = False
    preset_id: PresetId = "youtube_1080p"
    status: DeliverReadinessStatus = "blocked"
    blockers: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    master_audio_present: bool = False
    unsynced_cameras: int = 0
    missing_media_count: int = 0
    estimated_output_bytes: int = 0
    required_disk_bytes: int = 0
    available_disk_bytes: int = 0
    encoder_tier: EncoderTier = "none"
    encoder_name: str | None = None
    duration_sec: float = 0.0
    fps: FrameRateResponse | None = None
    camera_fps: FrameRateResponse | None = None
    #: Those of ``blockers`` that a social clip may not have. The host checks each clip.
    episode_blockers: list[str] = Field(default_factory=list)


class VideoHandoffExportResponse(BaseModel):
    format: HandoffFormat
    output_relpath: str
    handoff_digest: str
    bytes_written: int
    video_clip_count: int
    audio_clip_count: int
    marker_count: int
    duration_sec: float


def _coded_error(exc: CodedValueError) -> HTTPException:
    raw = str(exc)
    detail = _HIDDEN_BLOCKER if mentions_host_path(raw) else raw
    status = 404 if exc.code in _NOT_FOUND_CODES else 409 if exc.code in _CONFLICT_CODES else 400
    return coded_http_error(status, detail, code=exc.code)


def _call(fn: Callable[[], _T]) -> _T:
    try:
        return fn()
    except CodedValueError as exc:
        raise _coded_error(exc) from exc


def _active_project_path(request: Request, path: str | None) -> Path | None:
    if path is not None:
        return resolve_project(path, request)
    served = getattr(request.app.state, "served_project", None)
    return resolve_project(str(served), request) if served is not None else None


def _require_video_workspace(request: Request, path: str | None) -> ProjectWorkspace:
    if not video_enabled():
        raise coded_http_error(403, "Video editing is disabled", code="video_disabled")
    project_path = _active_project_path(request, path)
    if project_path is None:
        raise coded_http_error(400, "No active project is open.", code="no_active_project")
    project = load_project(project_path)
    if not project.timeline.cameras:
        raise _coded_error(CodedValueError("This project has no video.", code="no_video"))
    return ProjectWorkspace.open(project_path)


def _scrub_relpath(raw: str, workspace: Path) -> str:
    if not raw:
        return ""
    normalized = raw.replace("\\", "/")
    if normalized.startswith(("/", "~")) or _DRIVE_PREFIX_RE.match(normalized):
        if Path(raw).is_absolute():
            try:
                return Path(raw).resolve().relative_to(workspace.expanduser().resolve()).as_posix()
            except ValueError:
                pass
        return PurePosixPath(normalized).name
    posix = PurePosixPath(normalized)
    if ".." in posix.parts:
        return posix.name
    return posix.as_posix()


@router.get("/api/video/export/readiness", response_model=VideoExportReadinessResponse)
def video_export_readiness_get(
    request: Request,
    path: str | None = Query(None),
    preset_id: PresetId = Query("youtube_1080p"),
) -> VideoExportReadinessResponse:
    if not video_enabled():
        return VideoExportReadinessResponse(visible=False)
    project_path = _active_project_path(request, path)
    if project_path is None:
        return VideoExportReadinessResponse(visible=False)
    project = load_project(project_path)
    if not project.timeline.cameras:
        return VideoExportReadinessResponse(visible=False)
    ws = ProjectWorkspace.open(project_path)
    result = _call(lambda: check_video_export_readiness(ws, preset_id=preset_id))
    model = VideoExportReadinessResponse.model_validate(result)

    def shown(messages: list[str], withheld: str) -> list[str]:
        return [withheld if mentions_host_path(msg) else msg for msg in messages]

    return model.model_copy(
        update={
            "visible": True,
            "blockers": shown(model.blockers, _HIDDEN_BLOCKER),
            "episode_blockers": shown(model.episode_blockers, _HIDDEN_BLOCKER),
            "warnings": shown(model.warnings, _HIDDEN_WARNING),
        }
    )


@router.post("/api/video/export/handoff", response_model=VideoHandoffExportResponse)
def video_export_handoff(
    body: VideoHandoffExportRequest,
    request: Request,
    path: str | None = Query(None),
) -> VideoHandoffExportResponse:
    ws = _require_video_workspace(request, path)
    workspace = ws.path.parent
    if body.master_audio_path is None:
        restore_freed(ws, wait=False)
    result = _call(
        lambda: export_video_handoff(
            ws,
            fmt=body.fmt,
            output_path=body.output_path,
            master_audio_path=body.master_audio_path,
        )
    )
    return VideoHandoffExportResponse(
        format=result.format,
        output_relpath=_scrub_relpath(result.output_relpath, workspace),
        handoff_digest=result.handoff_digest,
        bytes_written=result.bytes_written,
        video_clip_count=result.video_clip_count,
        audio_clip_count=result.audio_clip_count,
        marker_count=result.marker_count,
        duration_sec=result.duration_sec,
    )


@router.post("/api/video/export/render", response_model=ExportJobStartedResponse)
def video_export_render(
    body: VideoExportRenderRequest,
    request: Request,
    path: str | None = Query(None),
) -> ExportJobStartedResponse:
    default_opts = VideoRenderOptions()
    options = VideoRenderOptions(
        preset_id=body.preset_id,
        output_path=body.output_path,
        master_audio_path=body.master_audio_path,
        cache_dir_rel=(
            body.cache_dir_rel if body.cache_dir_rel is not None else default_opts.cache_dir_rel
        ),
        allow_hevc_hardware=body.allow_hevc_hardware,
        require_master_audio=body.require_master_audio,
    )
    ws = _require_video_workspace(request, path)
    return _start_render(request, ws, VideoExportRequest(program=options))


def _start_render(
    request: Request, ws: ProjectWorkspace, render: VideoExportRequest
) -> ExportJobStartedResponse:
    jobs: JobManager = request.app.state.jobs
    try:
        job = _call(lambda: jobs.start_video_export(ws.path, render))
    except JobSlotBusyError as exc:
        raise coded_exception_error(409, exc, code="export_job_conflict") from exc
    return ExportJobStartedResponse.model_validate({"job_id": job.id, "job": job.snapshot()})


@router.post("/api/video/export/social-clip/render", response_model=ExportJobStartedResponse)
def video_export_social_clip_render(
    body: SocialVideoClipRenderRequest,
    request: Request,
    path: str | None = Query(None),
) -> ExportJobStartedResponse:
    options = SocialClipRenderOptions(
        preset_id=body.preset_id,
        burn_captions=body.burn_captions,
        highlight_active_word=body.highlight_active_word,
        write_sidecar=body.write_sidecar,
        require_master_audio=body.require_master_audio,
        allow_hevc_hardware=body.allow_hevc_hardware,
        master_audio_path=body.master_audio_path,
    )
    ws = _require_video_workspace(request, path)
    clip = social_clip_request(
        ws,
        body.clip_id,
        start_sec=float(body.start_sec),
        end_sec=float(body.end_sec),
        options=options,
    )
    return _start_render(request, ws, VideoExportRequest(clip=clip))


@router.post("/api/video/export/social-clips/render", response_model=ExportJobStartedResponse)
def video_export_social_clips_render(
    body: SocialVideoClipsRenderRequest,
    request: Request,
    path: str | None = Query(None),
) -> ExportJobStartedResponse:
    """Start a job that renders every approved clip, one after another."""
    options = SocialClipRenderOptions(
        preset_id=body.preset_id,
        burn_captions=body.burn_captions,
        highlight_active_word=body.highlight_active_word,
        write_sidecar=False,
    )
    ws = _require_video_workspace(request, path)
    return _start_render(request, ws, VideoExportRequest(all_clips=options))
