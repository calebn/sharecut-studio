"""Host-only HTTP adapter for auto framing, of a shot, a camera or all shots, caption pictures and the caption file.

Framing and caption settings change through the document commands (``SetShotFraming``,
``SetCameraFraming`` and ``SetCaptions``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path
from typing import Annotated, Literal, TypeVar

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr

from podcast_mcp.gui.response_schemas_media import ExportJobStartedResponse
from podcast_mcp.gui.routes._video_ingest_common import job_started
from podcast_mcp.gui.routes.deps import (
    coded_http_error,
    resolve_project,
    safe_coded_detail,
)
from podcast_mcp.models import EpisodeProject, load_project
from podcast_mcp.models.video import Aspect, CaptionLook, CaptionSettings
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs import JobManager
from podcast_mcp.services.media import (
    FaceDetection,
    FaceLandmarks,
    Point2D,
    ReframeConfig,
    SampledFrameDetections,
    auto_reframe_camera,
    draw_caption_picture,
    export_caption_file,
    program_caption_timing,
)
from podcast_mcp.services.pipeline import OnnxOverrideUnsupportedError
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.newest_read import NewestRead
from podcast_mcp.util.project_state import file_revision
from podcast_mcp.util.video_gate import video_enabled

router = APIRouter()
_USUAL_LINES = CaptionSettings().max_lines
_T = TypeVar("_T")

_CONFLICT_CODES = frozenset(
    {"no_caption_words", "no_video", "source_released", "video_metadata_missing"}
)
_WRITE_FAILED = {"disk_full": 507, "caption_file_write_failed": 500}
CropAspect = Literal["16:9", "9:16", "1:1", "4:5"]
CaptionFmt = Literal["ass", "srt", "vtt"]


class _FromAttr(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class _StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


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
    shot_id: str | None = Field(
        default=None, description="Look for faces in this shot only, not in all of the show."
    )
    config: ReframeConfigPayload | None = None


class AutoFrameShotsRequest(_StrictInput):
    aspect: Aspect = "9:16"
    camera_id: str | None = Field(
        default=None, description="Only the shots of this camera, not those of all."
    )


_TRY_STYLE = "See the captions in this style, on or off, before it is saved."


def _tried_captions(
    style_id: CaptionLook | None, max_lines: int = _USUAL_LINES
) -> CaptionSettings | None:
    if style_id is None:
        return None
    return CaptionSettings(enabled=True, style_id=style_id, max_lines=max_lines)


class CaptionFileRequest(_StrictInput):
    fmt: CaptionFmt = "srt"
    aspect: CropAspect = "16:9"
    highlight_active_word: StrictBool = False


class CaptionPictureRequest(_StrictInput):
    aspect: CropAspect = "16:9"
    lines: list[Annotated[StrictStr, Field(min_length=1, max_length=400)]] = Field(
        min_length=1, max_length=8
    )
    margin_v: StrictInt = Field(default=0, ge=0)
    style_id: CaptionLook | None = Field(default=None, description=_TRY_STYLE)


class CaptionCueResponse(_FromAttr):
    start_sec: float
    end_sec: float
    lines: list[str]
    margin_v: int


class CaptionCuesResponse(BaseModel):
    """What captions an export of the program shows when; none while captions are off."""

    cues: list[CaptionCueResponse]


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


class CaptionFileResponse(_FromAttr):
    """The caption file in the export folder; ``output_relpath`` starts at the project folder."""

    fmt: CaptionFmt
    aspect: CropAspect
    output_relpath: str
    cue_count: int


def _coded_error(exc: CodedValueError) -> HTTPException:
    detail = safe_coded_detail(exc)
    status = 409 if exc.code in _CONFLICT_CODES else _WRITE_FAILED.get(exc.code, 400)
    return coded_http_error(status, detail, code=exc.code)


def _call(fn: Callable[[], _T]) -> _T:
    try:
        return fn()
    except CodedValueError as exc:
        raise _coded_error(exc) from exc
    except OnnxOverrideUnsupportedError as exc:
        raise coded_http_error(409, str(exc), code=exc.code) from exc


def _video_project_path(request: Request, path: str | None) -> Path:
    if not video_enabled():
        raise coded_http_error(403, "Video editing is disabled", code="video_disabled")
    if path is not None:
        project_path: Path | None = resolve_project(path, request)
    else:
        served = getattr(request.app.state, "served_project", None)
        project_path = resolve_project(str(served), request) if served is not None else None
    if project_path is None:
        raise coded_http_error(400, "No active project is open.", code="no_active_project")
    return project_path


def _load_video_project(project_path: Path) -> EpisodeProject:
    project = load_project(project_path)
    if not project.timeline.cameras:
        raise _coded_error(CodedValueError("This project has no video.", code="no_video"))
    return project


def _require_video_workspace(request: Request, path: str | None) -> ProjectWorkspace:
    project_path = _video_project_path(request, path)
    _load_video_project(project_path)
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
            shot_id=body.shot_id,
            config=cfg,
        )
        return AutoReframeResponse.model_validate(res)

    return _call(_run)


@router.post("/api/video/shots/auto-frame/run", response_model=ExportJobStartedResponse)
def video_shots_auto_frame_run(
    body: AutoFrameShotsRequest, request: Request, path: str | None = Query(None)
) -> ExportJobStartedResponse:
    """Frame every shot around its faces, as a job with a Cancel that saves in one undo step."""
    project_path = _video_project_path(request, path)
    _load_video_project(project_path)
    jobs: JobManager = request.app.state.jobs
    return job_started(
        lambda: jobs.start_video_frame(project_path, aspect=body.aspect, camera_id=body.camera_id)
    )


@router.post("/api/video/captions/file", response_model=CaptionFileResponse)
def video_captions_file(
    body: CaptionFileRequest,
    request: Request,
    path: str | None = Query(None),
) -> CaptionFileResponse:
    """Write the captions to the export folder, over a file of the same shape made before."""
    ws = _require_video_workspace(request, path)
    result = _call(
        lambda: export_caption_file(
            ws,
            fmt=body.fmt,
            aspect=body.aspect,
            highlight_active_word=body.highlight_active_word,
        )
    )
    return CaptionFileResponse.model_validate(result)


#: The web app asks again after every edit, and drops its earlier request without the host
#: knowing, so quick edits share one read. It runs on a thread of its own, not on one that
#: the other routes need.
_CUE_READS: NewestRead[tuple[Path, CropAspect, CaptionLook | None, int], CaptionCuesResponse] = (
    NewestRead("caption-cues")
)


def drop_waiting_caption_reads() -> None:
    """Leave the captions that nobody will see any more (Studio is closing)."""
    _CUE_READS.drop_waiting()


@router.get("/api/video/captions/cues", response_model=CaptionCuesResponse)
async def video_captions_cues(
    request: Request,
    aspect: CropAspect = Query("16:9"),
    path: str | None = Query(None),
    style_id: CaptionLook | None = Query(None, description=_TRY_STYLE),
    max_lines: int = Query(_USUAL_LINES, ge=1, le=8, description="Goes with style_id."),
) -> CaptionCuesResponse:
    """When the program shows which captions, for the picture in the app."""
    settings = _tried_captions(style_id, max_lines)

    def ask() -> Future[CaptionCuesResponse]:
        project_path = _video_project_path(request, path)

        def read() -> CaptionCuesResponse:
            project = _load_video_project(project_path)
            cues = _call(lambda: program_caption_timing(project, aspect, settings=settings))
            return CaptionCuesResponse(
                cues=[CaptionCueResponse.model_validate(cue) for cue in cues]
            )

        # The file is replaced by every edit, so its identity is the state of the show.
        key = (project_path, aspect, style_id, max_lines)
        return _CUE_READS.ask(key, file_revision(project_path), read)

    # Shielded, so that a request that ends early doesn't take the answer from the others.
    return await asyncio.shield(asyncio.wrap_future(await run_in_threadpool(ask)))


@router.post(
    "/api/video/captions/picture",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}}},
)
def video_captions_picture(
    body: CaptionPictureRequest, request: Request, path: str | None = Query(None)
) -> Response:
    """One caption, drawn see-through at its place in the frame as an export draws it."""
    project = _load_video_project(_video_project_path(request, path))
    png = _call(
        lambda: draw_caption_picture(
            project,
            body.aspect,
            body.lines,
            margin_v=body.margin_v,
            settings=_tried_captions(body.style_id),
        )
    )
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})
