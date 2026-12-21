"""Host-only HTTP adapter for video reframe, auto-reframe, and captions routes."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Literal, TypeVar

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr

from podcast_mcp.gui.routes.deps import coded_http_error, resolve_project
from podcast_mcp.models import EpisodeProject, load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    FaceDetection,
    FaceLandmarks,
    Point2D,
    ReframeConfig,
    SampledFrameDetections,
    auto_reframe_camera,
    configure_program_captions,
    render_project_captions,
    set_camera_reframe,
    set_shot_reframe,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.redact import mentions_host_path
from podcast_mcp.util.video_gate import video_enabled

router = APIRouter()
_T = TypeVar("_T")

_CONFLICT_CODES = frozenset({"no_video", "video_metadata_missing"})
WireAspect = Literal["16:9", "9:16", "1:1"]
CropAspect = Literal["16:9", "9:16", "1:1", "4:5"]
CaptionFmt = Literal["ass", "srt", "vtt"]


class _FromAttr(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class _StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FrameBoxPayload(_StrictInput):
    aspect: WireAspect
    cx: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)
    cy: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)
    zoom: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)


class CameraReframeRequest(_StrictInput):
    framing: FrameBoxPayload | None = None


class ShotReframeRequest(_StrictInput):
    framing: FrameBoxPayload | dict[WireAspect, FrameBoxPayload] | None = None
    aspect: WireAspect | None = None


class Point2DPayload(_StrictInput):
    x: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)
    y: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)


class FaceLandmarksPayload(_StrictInput):
    right_eye: Point2DPayload
    left_eye: Point2DPayload
    nose_tip: Point2DPayload
    right_mouth: Point2DPayload
    left_mouth: Point2DPayload


class FaceDetectionPayload(_StrictInput):
    x: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)
    y: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)
    width: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)
    height: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)
    score: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)
    landmarks: FaceLandmarksPayload


class SampledFrameDetectionsPayload(_StrictInput):
    time_sec: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)
    detections: list[FaceDetectionPayload] = Field(default_factory=list)


class ReframeConfigPayload(_StrictInput):
    eye_line_ratio: StrictFloat | StrictInt = Field(default=0.35, allow_inf_nan=False)
    min_confidence: StrictFloat | StrictInt = Field(default=0.6, allow_inf_nan=False)
    deadband_x: StrictFloat | StrictInt = Field(default=0.04, allow_inf_nan=False)
    deadband_y: StrictFloat | StrictInt = Field(default=0.04, allow_inf_nan=False)
    outlier_mad_scale: StrictFloat | StrictInt = Field(default=2.5, allow_inf_nan=False)
    two_face_min_area_ratio: StrictFloat | StrictInt = Field(default=0.35, allow_inf_nan=False)
    two_face_margin: StrictFloat | StrictInt = Field(default=0.08, allow_inf_nan=False)
    min_valid_frames: StrictInt = 1
    zoom: StrictFloat | StrictInt = Field(default=1.0, allow_inf_nan=False)


class CameraAutoReframeRequest(_StrictInput):
    detections: list[SampledFrameDetectionsPayload] = Field(default_factory=list)
    aspect: CropAspect = "9:16"
    config: ReframeConfigPayload | None = None
    apply_to_camera: StrictBool = True


class CaptionsConfigRequest(_StrictInput):
    enabled: StrictBool
    style_id: StrictStr | None = None
    max_lines: StrictInt | None = None


class CaptionsRenderRequest(_StrictInput):
    fmt: CaptionFmt = "ass"
    aspect: CropAspect = "16:9"
    width: StrictInt | None = None
    height: StrictInt | None = None
    highlight_active_word: StrictBool = False


class ReframeUpdateResponse(_FromAttr):
    target_kind: Literal["camera", "shot"]
    target_id: str
    aspect: str | None = None
    cx: float | None = None
    cy: float | None = None
    zoom: float | None = None
    cleared: bool = False


class PixelCropResponse(BaseModel):
    x: int
    y: int
    width: int
    height: int


class AutoReframeResponse(_FromAttr):
    camera_id: str
    aspect: str
    cx: float
    cy: float
    zoom: float
    source: str
    pixel_crop: PixelCropResponse
    sampled_frames: int
    face_frames: int
    face_count_median: int
    split_recommended: bool
    outlier_count: int
    confidence: float
    applied: bool


class CaptionsConfigResponse(_FromAttr):
    enabled: bool
    style_id: str | None = None
    max_lines: int


class RenderedCaptionsResponse(_FromAttr):
    fmt: CaptionFmt
    aspect: CropAspect
    width: int
    height: int
    highlight_active_word: bool
    cue_count: int
    word_count: int
    captions_digest: str
    text: str


def _coded_error(exc: CodedValueError) -> HTTPException:
    raw = str(exc)
    detail = "Request failed" if mentions_host_path(raw) else raw
    status = 409 if exc.code in _CONFLICT_CODES else 400
    return coded_http_error(status, detail, code=exc.code)


def _call(fn: Callable[[], _T]) -> _T:
    try:
        return fn()
    except CodedValueError as exc:
        raise _coded_error(exc) from exc


def _require_video_project(request: Request, path: str | None) -> tuple[Path, EpisodeProject]:
    if not video_enabled():
        raise coded_http_error(403, "Video editing is disabled", code="video_disabled")
    if path is not None:
        project_path: Path | None = resolve_project(path, request)
    else:
        served = getattr(request.app.state, "served_project", None)
        project_path = resolve_project(str(served), request) if served is not None else None
    if project_path is None:
        raise coded_http_error(400, "No active project is open.", code="no_active_project")
    project = load_project(project_path)
    if not project.timeline.cameras:
        raise _coded_error(CodedValueError("This project has no video.", code="no_video"))
    return project_path, project


def _require_video_workspace(request: Request, path: str | None) -> ProjectWorkspace:
    project_path, _ = _require_video_project(request, path)
    return ProjectWorkspace.open(project_path)


def _to_point(pt: Point2DPayload) -> Point2D:
    return Point2D(x=float(pt.x), y=float(pt.y))


def _to_detections(
    frames: list[SampledFrameDetectionsPayload],
) -> list[SampledFrameDetections]:
    out: list[SampledFrameDetections] = []
    for frame in frames:
        faces = tuple(
            FaceDetection(
                x=float(det.x),
                y=float(det.y),
                width=float(det.width),
                height=float(det.height),
                score=float(det.score),
                landmarks=FaceLandmarks(
                    right_eye=_to_point(det.landmarks.right_eye),
                    left_eye=_to_point(det.landmarks.left_eye),
                    nose_tip=_to_point(det.landmarks.nose_tip),
                    right_mouth=_to_point(det.landmarks.right_mouth),
                    left_mouth=_to_point(det.landmarks.left_mouth),
                ),
            )
            for det in frame.detections
        )
        out.append(SampledFrameDetections(time_sec=float(frame.time_sec), detections=faces))
    return out


def _to_reframe_config(cfg: ReframeConfigPayload | None) -> ReframeConfig | None:
    if cfg is None:
        return None
    return ReframeConfig(
        eye_line_ratio=float(cfg.eye_line_ratio),
        min_confidence=float(cfg.min_confidence),
        deadband_x=float(cfg.deadband_x),
        deadband_y=float(cfg.deadband_y),
        outlier_mad_scale=float(cfg.outlier_mad_scale),
        two_face_min_area_ratio=float(cfg.two_face_min_area_ratio),
        two_face_margin=float(cfg.two_face_margin),
        min_valid_frames=int(cfg.min_valid_frames),
        zoom=float(cfg.zoom),
    )


def _framing_payload(
    framing: FrameBoxPayload | dict[WireAspect, FrameBoxPayload] | None,
) -> dict[str, object] | None:
    if framing is None:
        return None
    if isinstance(framing, FrameBoxPayload):
        return framing.model_dump()
    return {k: v.model_dump() for k, v in framing.items()}


@router.put("/api/video/cameras/{camera_id}/reframe", response_model=ReframeUpdateResponse)
def video_camera_reframe_set(
    camera_id: str,
    body: CameraReframeRequest,
    request: Request,
    path: str | None = Query(None),
) -> ReframeUpdateResponse:
    ws = _require_video_workspace(request, path)
    framing = body.framing.model_dump() if body.framing is not None else None
    result = _call(lambda: set_camera_reframe(ws, camera_id=camera_id, framing=framing))
    return ReframeUpdateResponse.model_validate(result)


@router.put("/api/video/shots/{shot_id}/reframe", response_model=ReframeUpdateResponse)
def video_shot_reframe_set(
    shot_id: str,
    body: ShotReframeRequest,
    request: Request,
    path: str | None = Query(None),
) -> ReframeUpdateResponse:
    ws = _require_video_workspace(request, path)
    framing = _framing_payload(body.framing)
    result = _call(
        lambda: set_shot_reframe(ws, shot_id=shot_id, framing=framing, aspect=body.aspect)
    )
    return ReframeUpdateResponse.model_validate(result)


@router.post(
    "/api/video/cameras/{camera_id}/auto-reframe",
    response_model=AutoReframeResponse,
)
def video_camera_auto_reframe(
    camera_id: str,
    body: CameraAutoReframeRequest,
    request: Request,
    path: str | None = Query(None),
) -> AutoReframeResponse:
    ws = _require_video_workspace(request, path)
    detections = _to_detections(body.detections)

    def _run() -> AutoReframeResponse:
        cfg = _to_reframe_config(body.config)
        res = auto_reframe_camera(
            ws,
            camera_id=camera_id,
            detections=detections,
            aspect=body.aspect,
            config=cfg,
            apply_to_camera=body.apply_to_camera,
        )
        return AutoReframeResponse.model_validate(res)

    return _call(_run)


@router.get("/api/video/captions/config", response_model=CaptionsConfigResponse)
def video_captions_config_get(
    request: Request,
    path: str | None = Query(None),
) -> CaptionsConfigResponse:
    _, project = _require_video_project(request, path)
    return CaptionsConfigResponse.model_validate(project.timeline.program.captions)


@router.put("/api/video/captions/config", response_model=CaptionsConfigResponse)
def video_captions_config_set(
    body: CaptionsConfigRequest,
    request: Request,
    path: str | None = Query(None),
) -> CaptionsConfigResponse:
    ws = _require_video_workspace(request, path)
    result = _call(
        lambda: configure_program_captions(
            ws,
            enabled=body.enabled,
            style_id=body.style_id,
            max_lines=body.max_lines,
        )
    )
    return CaptionsConfigResponse.model_validate(result)


@router.post("/api/video/captions/render", response_model=RenderedCaptionsResponse)
def video_captions_render(
    body: CaptionsRenderRequest,
    request: Request,
    path: str | None = Query(None),
) -> RenderedCaptionsResponse:
    ws = _require_video_workspace(request, path)
    result = _call(
        lambda: render_project_captions(
            ws,
            fmt=body.fmt,
            aspect=body.aspect,
            width=body.width,
            height=body.height,
            highlight_active_word=body.highlight_active_word,
        )
    )
    return RenderedCaptionsResponse.model_validate(result)
