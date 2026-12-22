"""Host-only HTTP adapter for video export readiness, hand-off, chunk plan, and social clip routes."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Literal, TypeVar

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr

from podcast_mcp.gui.routes.deps import coded_http_error, resolve_project
from podcast_mcp.models import load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    SocialClipRenderOptions,
    VideoRenderOptions,
    check_video_export_readiness,
    export_video_handoff,
    plan_project_social_clip,
    plan_project_video_export,
    render_project_social_clip,
    render_project_video,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.redact import mentions_host_path
from podcast_mcp.util.video_gate import video_enabled

router = APIRouter()
_T = TypeVar("_T")

_NOT_FOUND_CODES = frozenset({"missing_media"})
_CONFLICT_CODES = frozenset({"no_video", "project_changed", "source_released", "video_not_ready"})
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")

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
ActiveEncoderTier = Literal["hw", "openh264"]
VideoCodec = Literal["h264", "hevc"]
CropAspect = Literal["16:9", "9:16", "1:1", "4:5"]
CaptionsFormat = Literal["none", "burned_in", "srt", "vtt"]


class _FromAttr(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class _StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VideoHandoffExportRequest(_StrictInput):
    fmt: HandoffFormat = "otio"
    output_path: StrictStr | None = None
    master_audio_path: StrictStr | None = None


class VideoExportPlanRequest(_StrictInput):
    preset_id: PresetId = "youtube_1080p"
    cached_chunk_hashes: dict[StrictStr, StrictStr] | list[StrictStr] | None = None
    allow_hevc_hardware: StrictBool = False


class SocialVideoClipPlanRequest(_StrictInput):
    clip_id: StrictStr = Field(..., min_length=1)
    start_sec: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)
    end_sec: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)
    preset_id: PresetId = "social_vertical"
    write_sidecar: StrictBool = False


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


class VideoHandoffExportResponse(BaseModel):
    format: HandoffFormat
    output_relpath: str
    handoff_digest: str
    bytes_written: int
    video_clip_count: int
    audio_clip_count: int
    marker_count: int
    duration_sec: float


class FrameRateResponse(_FromAttr):
    num: int
    den: int
    fps: float


class EncoderCandidateResponse(_FromAttr):
    tier: ActiveEncoderTier
    codec: VideoCodec
    encoder_name: str
    max_pixels: int | None = None


class ChunkShotSpanResponse(_FromAttr):
    source_id: str
    source_start_sec: float
    source_end_sec: float
    camera_id: str
    layout: str
    crop_key: str


class ChunkOverlaySpecResponse(_FromAttr):
    overlay_id: str
    kind: str
    rel_start_sec: float
    rel_end_sec: float
    content_digest: str


class ExportChunkSpecResponse(_FromAttr):
    index: int
    start_sec: float
    end_sec: float
    frame_count: int
    shot_spans: list[ChunkShotSpanResponse]
    overlays: list[ChunkOverlaySpecResponse]
    captions_digest: str
    preset_id: PresetId
    width: int
    height: int
    fps: FrameRateResponse


class IncrementalChunkEntryResponse(_FromAttr):
    index: int
    start_sec: float
    end_sec: float
    frame_count: int
    chunk_hash: str
    cache_hit: bool
    artifact_relpath: str


class IncrementalRenderPlanResponse(_FromAttr):
    preset_id: PresetId
    encoder: EncoderCandidateResponse
    entries: list[IncrementalChunkEntryResponse]
    cache_hits: list[IncrementalChunkEntryResponse]
    chunks_to_render: list[IncrementalChunkEntryResponse]


class ProjectChunkExportPlanResponse(_FromAttr):
    preset_id: PresetId
    width: int
    height: int
    fps: FrameRateResponse
    duration_sec: float
    encoder_ladder: list[EncoderCandidateResponse]
    active_encoder: EncoderCandidateResponse
    chunks: list[ExportChunkSpecResponse]
    render_plan: IncrementalRenderPlanResponse
    total_chunks: int
    cached_chunks: int
    chunks_to_render: int


class SocialClipSidecarResponse(BaseModel):
    schema_version: int
    clip_id: str
    video_relpath: str
    preset_id: PresetId
    aspect: CropAspect
    width: int
    height: int
    duration_sec: float
    master_audio_sha256: str
    subplan_hash: str
    encoder: EncoderCandidateResponse
    captions_format: CaptionsFormat


class SocialClipExportPlanResponse(BaseModel):
    clip_id: str
    video_relpath: str
    sidecar_relpath: str
    sidecar: SocialClipSidecarResponse


class SocialVideoClipPlanResponse(BaseModel):
    clip_id: str
    preset_id: PresetId
    start_sec: float
    end_sec: float
    duration_sec: float
    video_relpath: str
    sidecar_relpath: str
    sidecar_written: bool
    plan: SocialClipExportPlanResponse


class VideoExportRenderResponse(BaseModel):
    preset_id: PresetId
    output_relpath: str
    total_chunks: int
    cache_hits: int
    chunks_rendered: int
    encoder_tier: EncoderTier
    encoder_used: str
    plan_digest: str
    bytes_written: int
    duration_sec: float
    master_audio_muxed: bool


class SocialVideoClipRenderResponse(BaseModel):
    clip_id: str
    preset_id: PresetId
    video_relpath: str
    sidecar_relpath: str | None = None
    captions_burned_in: bool
    encoder_used: str
    plan_digest: str
    bytes_written: int
    duration_sec: float
    master_audio_muxed: bool


def _coded_error(exc: CodedValueError) -> HTTPException:
    raw = str(exc)
    detail = "Request failed" if mentions_host_path(raw) else raw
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


def _scrub_entries(
    entries: list[IncrementalChunkEntryResponse], workspace: Path
) -> list[IncrementalChunkEntryResponse]:
    return [
        entry.model_copy(
            update={"artifact_relpath": _scrub_relpath(entry.artifact_relpath, workspace)}
        )
        for entry in entries
    ]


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
    blockers = ["Blocker withheld" if mentions_host_path(msg) else msg for msg in model.blockers]
    warnings = ["Warning withheld" if mentions_host_path(msg) else msg for msg in model.warnings]
    return model.model_copy(update={"visible": True, "blockers": blockers, "warnings": warnings})


@router.post("/api/video/export/handoff", response_model=VideoHandoffExportResponse)
def video_export_handoff(
    body: VideoHandoffExportRequest,
    request: Request,
    path: str | None = Query(None),
) -> VideoHandoffExportResponse:
    ws = _require_video_workspace(request, path)
    workspace = ws.path.parent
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


@router.post("/api/video/export/plan", response_model=ProjectChunkExportPlanResponse)
def video_export_plan(
    body: VideoExportPlanRequest,
    request: Request,
    path: str | None = Query(None),
) -> ProjectChunkExportPlanResponse:
    ws = _require_video_workspace(request, path)
    workspace = ws.path.parent
    result = _call(
        lambda: plan_project_video_export(
            ws,
            preset_id=body.preset_id,
            cached_chunk_hashes=body.cached_chunk_hashes,
            allow_hevc_hardware=body.allow_hevc_hardware,
        )
    )
    model = ProjectChunkExportPlanResponse.model_validate(result)
    safe_plan = model.render_plan.model_copy(
        update={
            "entries": _scrub_entries(model.render_plan.entries, workspace),
            "cache_hits": _scrub_entries(model.render_plan.cache_hits, workspace),
            "chunks_to_render": _scrub_entries(model.render_plan.chunks_to_render, workspace),
        }
    )
    return model.model_copy(update={"render_plan": safe_plan})


@router.post("/api/video/export/social-clip", response_model=SocialVideoClipPlanResponse)
def video_export_social_clip(
    body: SocialVideoClipPlanRequest,
    request: Request,
    path: str | None = Query(None),
) -> SocialVideoClipPlanResponse:
    ws = _require_video_workspace(request, path)
    workspace = ws.path.parent
    result = _call(
        lambda: plan_project_social_clip(
            ws,
            clip_id=body.clip_id,
            start_sec=float(body.start_sec),
            end_sec=float(body.end_sec),
            preset_id=body.preset_id,
            write_sidecar=body.write_sidecar,
        )
    )
    vrel = _scrub_relpath(result.video_relpath, workspace)
    srel = _scrub_relpath(result.sidecar_relpath, workspace)
    sidecar_payload = dict(result.plan.sidecar)
    sidecar_payload["video_relpath"] = _scrub_relpath(
        str(sidecar_payload.get("video_relpath", vrel)), workspace
    )
    sidecar = SocialClipSidecarResponse.model_validate(sidecar_payload)
    plan = SocialClipExportPlanResponse(
        clip_id=result.plan.clip_id,
        video_relpath=_scrub_relpath(result.plan.video_relpath, workspace),
        sidecar_relpath=_scrub_relpath(result.plan.sidecar_relpath, workspace),
        sidecar=sidecar,
    )
    return SocialVideoClipPlanResponse(
        clip_id=result.clip_id,
        preset_id=result.preset_id,
        start_sec=result.start_sec,
        end_sec=result.end_sec,
        duration_sec=result.duration_sec,
        video_relpath=vrel,
        sidecar_relpath=srel,
        sidecar_written=result.sidecar_written,
        plan=plan,
    )


@router.post("/api/video/export/render", response_model=VideoExportRenderResponse)
def video_export_render(
    body: VideoExportRenderRequest,
    request: Request,
    path: str | None = Query(None),
) -> VideoExportRenderResponse:
    ws = _require_video_workspace(request, path)
    workspace = ws.path.parent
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
    result = _call(lambda: render_project_video(ws, options=options))
    return VideoExportRenderResponse(
        preset_id=result.preset_id,
        output_relpath=_scrub_relpath(result.output_relpath, workspace),
        total_chunks=result.total_chunks,
        cache_hits=result.cache_hits,
        chunks_rendered=result.chunks_rendered,
        encoder_tier=_scrub_tier(result.encoder_tier),
        encoder_used=result.encoder_used,
        plan_digest=result.plan_digest,
        bytes_written=result.bytes_written,
        duration_sec=result.duration_sec,
        master_audio_muxed=result.master_audio_muxed,
    )


def _scrub_tier(raw: str) -> EncoderTier:
    if raw == "hw":
        return "hw"
    if raw == "openh264":
        return "openh264"
    return "none"


@router.post("/api/video/export/social-clip/render", response_model=SocialVideoClipRenderResponse)
def video_export_social_clip_render(
    body: SocialVideoClipRenderRequest,
    request: Request,
    path: str | None = Query(None),
) -> SocialVideoClipRenderResponse:
    ws = _require_video_workspace(request, path)
    workspace = ws.path.parent
    options = SocialClipRenderOptions(
        preset_id=body.preset_id,
        burn_captions=body.burn_captions,
        highlight_active_word=body.highlight_active_word,
        write_sidecar=body.write_sidecar,
        require_master_audio=body.require_master_audio,
        allow_hevc_hardware=body.allow_hevc_hardware,
        master_audio_path=body.master_audio_path,
    )
    result = _call(
        lambda: render_project_social_clip(
            ws,
            clip_id=body.clip_id,
            start_sec=float(body.start_sec),
            end_sec=float(body.end_sec),
            options=options,
        )
    )
    return SocialVideoClipRenderResponse(
        clip_id=result.clip_id,
        preset_id=result.preset_id,
        video_relpath=_scrub_relpath(result.video_relpath, workspace),
        sidecar_relpath=(
            _scrub_relpath(result.sidecar_relpath, workspace)
            if result.sidecar_relpath is not None
            else None
        ),
        captions_burned_in=result.captions_burned_in,
        encoder_used=result.encoder_used,
        plan_digest=result.plan_digest,
        bytes_written=result.bytes_written,
        duration_sec=result.duration_sec,
        master_audio_muxed=result.master_audio_muxed,
    )
