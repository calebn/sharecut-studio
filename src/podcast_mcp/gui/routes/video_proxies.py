"""Host-only HTTP adapter for derived video proxy, still, manifest, and cache storage routes."""

from __future__ import annotations

import asyncio
import math
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, TypeVar

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr
from starlette.concurrency import run_in_threadpool

from podcast_mcp.gui.pinned_file_response import PinnedFileResponse
from podcast_mcp.gui.routes.deps import (
    coded_http_error,
    resolve_project,
    safe_coded_detail,
)
from podcast_mcp.gui.routes.review_picture import SHOWN_FRAME_HEADERS
from podcast_mcp.models import EpisodeProject, load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import ReviewService
from podcast_mcp.services.media import (
    CameraVideoSource,
    OtherPreviews,
    PrepareState,
    VideoProxyService,
    camera_timelines,
    clear_other_previews,
    clear_pieces,
    draw_shown_frame,
    other_previews,
    picture_rows,
    piece_storage,
    project_clip_quick_fps,
    project_has_cameras,
    project_preview_quick_fps,
    resolve_preview_source,
    stand_in_rows,
    video_prepare_queue,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.redact import mentions_host_path
from podcast_mcp.util.video_gate import video_enabled
from podcast_mcp.util.workspace_admission import WorkspaceRef, operation, project_ref

router = APIRouter()
media_router = APIRouter()
_T = TypeVar("_T")

#: How often a long count looks whether the browser still waits for it.
_GONE_CHECK_SEC = 0.5

_NOT_FOUND_CODES = frozenset({"camera_media_missing", "not_found"})
_CONFLICT_CODES = frozenset(
    {"no_video", "video_metadata_missing", "video_file_changed", "video_file_missing"}
)
_SERVER_ERROR_CODES = frozenset(
    {"video_still_failed", "ffmpeg_unavailable", "video_encoder_unavailable"}
)
_ASSET_CACHE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, max-age=300",
    "Accept-Ranges": "bytes",
}


class _FromAttr(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class VideoStorageEvictRequest(BaseModel):
    target_bytes: StrictInt | None = Field(default=None, ge=0)
    active_quick_fps: list[StrictStr] = Field(default_factory=list)
    keep_1080p: StrictBool = True


class VideoCameraTimelineResponse(_FromAttr):
    """Where the edited show reads one camera's files. ``spans`` rows are show start, show end,
    index into ``files``, second in that file, and file seconds per show second."""

    camera_id: str
    synced: bool
    files: list[str]
    spans: list[tuple[float, float, int, float, float]]


class VideoTimelineResponse(BaseModel):
    """``picture`` rows are show start, show end, the lead camera (null: no picture), and the
    cameras tiled beside it. ``stand_ins`` rows are show start, show end, and the camera that a
    live switch shows there when none of its own has a picture. They cover where one has none."""

    visible: bool = False
    cameras: list[VideoCameraTimelineResponse] = Field(default_factory=list)
    picture: list[tuple[float, float, str | None, list[str]]] = Field(default_factory=list)
    stand_ins: list[tuple[float, float, str | None]] = Field(default_factory=list)


class VideoPrepareRequest(BaseModel):
    playhead_sec: StrictFloat | StrictInt = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    include_1080p: StrictBool = False
    retry: StrictBool = False
    screen: str = Field("", max_length=64, description="Tells the open windows apart.")


class VideoCameraPrepareResponse(_FromAttr):
    quick_fp: str
    state: PrepareState
    done: int
    total: int
    failed: int = 0
    error_code: str | None = None
    dropped: int = 0
    missing_file: str | None = None


class VideoPrepareResponse(BaseModel):
    visible: bool = False
    cameras: list[VideoCameraPrepareResponse] = Field(default_factory=list)


class VideoProxyStorageResponse(_FromAttr):
    visible: bool = False
    redirected_for_cloud_sync: bool = False
    cloud_sync_provider: str | None = None
    budget_bytes: int = 0
    volume_total_bytes: int = 0
    volume_free_bytes: int = 0
    total_used_bytes: int = 0
    reclaimable_bytes: int = 0
    pinned_bytes: int = 0
    over_budget: bool = False
    entry_count: int = 0
    proxies_540p_bytes: int = 0
    proxies_360p_bytes: int = 0
    proxies_1080p_bytes: int = 0
    sprites_bytes: int = 0
    stills_bytes: int = 0
    other_bytes: int = 0
    export_pieces_bytes: int = 0
    export_pieces_in_use: bool = False


class VideoCacheEvictionResponse(_FromAttr):
    evicted_quick_fps: list[str]
    skipped_active_quick_fps: list[str]
    skipped_unsafe_entries: list[str]
    bytes_freed: int
    bytes_before: int
    bytes_after: int
    budget_bytes: int
    export_pieces_bytes_freed: int = 0


class VideoOtherPreviewsResponse(_FromAttr):
    """The previews of the other episodes. ``counted_bytes`` of them count against the
    ``budget_bytes`` of ``/api/video/storage``. The drives of ``episodes_not_counted`` more
    didn't answer."""

    episodes: int
    bytes: int
    freeable_bytes: int
    counted_bytes: int
    episodes_not_counted: int


class VideoOtherPreviewsClearResponse(_FromAttr):
    bytes_freed: int
    episodes_not_reached: int


class VideoManifestSegmentResponse(_FromAttr):
    index: int
    start_sec: float
    end_sec: float
    byte_size: int
    asset_key: str


class VideoManifestSpriteResponse(_FromAttr):
    sheet_index: int
    byte_size: int
    asset_key: str


class VideoManifestStillResponse(_FromAttr):
    pts_ms: int
    byte_size: int
    asset_key: str


class VideoManifestResponse(BaseModel):
    schema_version: int
    audience: str
    quick_fp: str
    duration_sec: float
    tiers: dict[str, list[VideoManifestSegmentResponse]]
    sprites: list[VideoManifestSpriteResponse]
    stills: list[VideoManifestStillResponse]
    dropped: int


class VideoStillResponse(_FromAttr):
    quick_fp: str
    asset_key: str
    pts_ms: int
    byte_size: int
    cached: bool
    within_budget: bool


def _service(request: Request, workspace: Path) -> VideoProxyService:
    svc = getattr(request.app.state, "video_proxy_service", None)
    return svc if isinstance(svc, VideoProxyService) else VideoProxyService(workspace)


def _require_video_enabled() -> None:
    if not video_enabled():
        raise coded_http_error(403, "Video editing is disabled", code="video_disabled")


def _coded_error(exc: CodedValueError) -> HTTPException:
    detail = safe_coded_detail(exc)
    status = (
        404
        if exc.code in _NOT_FOUND_CODES
        else 409
        if exc.code in _CONFLICT_CODES
        else 500
        if exc.code in _SERVER_ERROR_CODES
        else 400
    )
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


def _require_project_path(request: Request, path: str | None) -> Path:
    project_path = _active_project_path(request, path)
    if project_path is None:
        raise coded_http_error(400, "No active project is open.", code="no_active_project")
    return project_path


def _load_active_project(request: Request, path: str | None) -> tuple[EpisodeProject, Path]:
    """The open project and its file."""
    project_path = _require_project_path(request, path)
    return load_project(project_path), project_path


def _shared_quick_fps(project: EpisodeProject, project_path: Path) -> frozenset[str]:
    """Camera files that published and paused links still show, whatever the edit has now."""
    return ReviewService(ProjectWorkspace(project_path, project)).shared_picture_files()


def _prepare_snapshot(request: Request, project_path: Path) -> Any:
    return video_prepare_queue().snapshot_for_state(
        request.app.state,
        project_path,
        load_project_fn=load_project,
    )


def _camera_context(
    request: Request, path: str | None, quick_fp: str
) -> tuple[VideoProxyService, CameraVideoSource]:
    _require_video_enabled()
    project, project_path = _load_active_project(request, path)
    workspace = project_path.parent
    source = _call(lambda: resolve_preview_source(project, workspace, quick_fp))
    return _service(request, workspace), source


@router.get("/api/video/storage", response_model=VideoProxyStorageResponse)
def video_storage_status(
    request: Request, keep_1080p: bool = Query(True), path: str | None = Query(None)
) -> VideoProxyStorageResponse:
    """Cache use; ``keep_1080p=false`` counts this project's 1080p files as reclaimable."""
    if not video_enabled():
        return VideoProxyStorageResponse(visible=False)
    project_path = _active_project_path(request, path)
    if project_path is None:
        return VideoProxyStorageResponse(visible=False)
    project = load_project(project_path)
    linked = _shared_quick_fps(project, project_path)
    status = _call(
        lambda: _service(request, project_path.parent).inspect_video_cache_storage(
            active_quick_fps={*project_preview_quick_fps(project, project_path.parent), *linked},
            linked_quick_fps=linked,
            keep_1080p=keep_1080p,
        )
    )
    pieces = piece_storage(project_path.parent)
    # Without a camera there is only what can still be cleared: a link keeps its own previews.
    if not (project_has_cameras(project) or status.reclaimable_bytes or pieces.bytes):
        return VideoProxyStorageResponse(visible=False)
    return VideoProxyStorageResponse.model_validate(status).model_copy(
        update={
            "visible": True,
            "export_pieces_bytes": pieces.bytes,
            "export_pieces_in_use": pieces.in_use,
        }
    )


@router.post("/api/video/storage/evict", response_model=VideoCacheEvictionResponse)
def video_storage_evict(
    body: VideoStorageEvictRequest, request: Request, path: str | None = Query(None)
) -> VideoCacheEvictionResponse:
    _require_video_enabled()
    project, project_path = _load_active_project(request, path)
    workspace = project_path.parent
    # A screen that spares the files in use names its cameras. B-roll in use goes with them.
    linked = _shared_quick_fps(project, project_path)
    keep = {
        *body.active_quick_fps,
        *(project_clip_quick_fps(project, workspace) if body.active_quick_fps else ()),
        *linked,
    }
    result = _call(
        lambda: _service(request, workspace).evict_video_cache(
            target_bytes=body.target_bytes,
            active_quick_fps=keep,
            linked_quick_fps=linked,
            keep_1080p=body.keep_1080p,
        )
    )
    safe_unsafe = [
        "unsafe_cache_root" if mentions_host_path(entry) else entry
        for entry in result.skipped_unsafe_entries
    ]
    return VideoCacheEvictionResponse.model_validate(result).model_copy(
        update={
            "skipped_unsafe_entries": safe_unsafe,
            "export_pieces_bytes_freed": clear_pieces(workspace),
        }
    )


def _open_workspace(request: Request, path: str | None) -> Path:
    _require_video_enabled()
    return _require_project_path(request, path).parent


def _studio_closes(request: Request) -> Callable[[], bool]:
    """Tells whether the server was asked to quit, which waits for every open request."""
    closes: Callable[[], bool] | None = getattr(request.app.state, "is_closing", None)
    return closes or (lambda: False)


@router.get("/api/video/storage/others", response_model=VideoOtherPreviewsResponse)
async def video_other_previews(
    request: Request, path: str | None = Query(None), again: bool = Query(False)
) -> VideoOtherPreviewsResponse:
    """What the previews of all other episodes take, by a count of the last minutes or *again*.

    It reads their folders, so it can be slow. It stops when the browser no longer waits for it.
    """
    gone = threading.Event()
    closes = _studio_closes(request)

    def count() -> OtherPreviews:
        workspace = _open_workspace(request, path)
        return other_previews(workspace, again=again, should_stop=lambda: gone.is_set() or closes())

    counting = asyncio.ensure_future(run_in_threadpool(count))
    try:
        while not (await asyncio.wait({counting}, timeout=_GONE_CHECK_SEC))[0]:
            if await request.is_disconnected():
                gone.set()
        return VideoOtherPreviewsResponse.model_validate(counting.result())
    finally:
        gone.set()


@router.post("/api/video/storage/others/clear", response_model=VideoOtherPreviewsClearResponse)
def video_other_previews_clear(
    request: Request, path: str | None = Query(None)
) -> VideoOtherPreviewsClearResponse:
    """Clear the previews of all other episodes, but for what links or open episodes need."""
    done = clear_other_previews(_open_workspace(request, path), should_stop=_studio_closes(request))
    return VideoOtherPreviewsClearResponse.model_validate(done)


@router.get("/api/video/manifest/{quick_fp}", response_model=VideoManifestResponse)
def video_manifest(
    quick_fp: str, request: Request, path: str | None = Query(None)
) -> VideoManifestResponse:
    svc, source = _camera_context(request, path, quick_fp)
    manifest = _call(lambda: svc.build_camera_manifest(source, "host"))
    return VideoManifestResponse(
        schema_version=manifest.schema_version,
        audience=manifest.audience,
        quick_fp=manifest.quick_fp,
        duration_sec=manifest.duration_sec,
        tiers={
            tier: [VideoManifestSegmentResponse.model_validate(seg) for seg in segs]
            for tier, segs in manifest.tiers.items()
        },
        sprites=[VideoManifestSpriteResponse.model_validate(s) for s in manifest.sprites],
        stills=[VideoManifestStillResponse.model_validate(s) for s in manifest.stills],
        dropped=manifest.dropped,
    )


@router.get("/api/video/timeline", response_model=VideoTimelineResponse)
def video_timeline(request: Request, path: str | None = Query(None)) -> VideoTimelineResponse:
    """Map show time to camera files and shots, so the monitor follows cuts and camera sync."""
    if not video_enabled():
        return VideoTimelineResponse()
    project_path = _active_project_path(request, path)
    if project_path is None:
        return VideoTimelineResponse()
    project = load_project(project_path)
    if not project_has_cameras(project):
        return VideoTimelineResponse()
    cameras, picture, stand_ins = _call(
        lambda: (camera_timelines(project), picture_rows(project), stand_in_rows(project))
    )
    return VideoTimelineResponse(
        visible=True,
        cameras=[VideoCameraTimelineResponse.model_validate(row) for row in cameras],
        picture=[(start, end, lead, list(also)) for start, end, lead, also in picture],
        stand_ins=list(stand_ins),
    )


def _prepare_response(
    svc: VideoProxyService,
    sources: Sequence[CameraVideoSource],
    workspace: WorkspaceRef | Path,
    include_1080p: bool,
) -> VideoPrepareResponse:
    rows = _call(
        lambda: video_prepare_queue().status(
            svc, sources, workspace=workspace, include_1080p=include_1080p
        )
    )
    return VideoPrepareResponse(
        visible=True, cameras=[VideoCameraPrepareResponse.model_validate(row) for row in rows]
    )


def _prepare_answer_from_snapshot(
    request: Request, snapshot: Any, workspace: Path, include_1080p: bool
) -> VideoPrepareResponse:
    """How far each camera of *snapshot* is; hidden once it has none."""
    if not snapshot.has_cameras:
        return VideoPrepareResponse()
    return _prepare_response(
        _service(request, workspace),
        snapshot.sources,
        snapshot.workspace_ref,
        include_1080p,
    )


@router.get("/api/video/prepare", response_model=VideoPrepareResponse)
def video_prepare_status(
    request: Request, include_1080p: bool = Query(False), path: str | None = Query(None)
) -> VideoPrepareResponse:
    """How many of each camera's previews exist, and whether the rest are being built."""
    if not video_enabled():
        return VideoPrepareResponse()
    project_path = _active_project_path(request, path)
    if project_path is None:
        return VideoPrepareResponse()
    snapshot = _prepare_snapshot(request, project_path)
    return _prepare_answer_from_snapshot(request, snapshot, project_path.parent, include_1080p)


@router.post("/api/video/prepare", response_model=VideoPrepareResponse)
def video_prepare_start(
    body: VideoPrepareRequest, request: Request, path: str | None = Query(None)
) -> VideoPrepareResponse:
    """Build the missing previews of every camera in the background, nearest the playhead first."""
    _require_video_enabled()
    project_path = _active_project_path(request, path)
    if project_path is None:
        raise coded_http_error(400, "No active project is open.", code="no_active_project")
    snapshot = _prepare_snapshot(request, project_path)
    if not snapshot.has_cameras:
        raise _coded_error(CodedValueError("This project has no video.", code="no_video"))
    svc = _service(request, project_path.parent)
    sources = snapshot.sources
    workspace = snapshot.workspace_ref
    playhead_sec = float(body.playhead_sec)
    _call(
        lambda: video_prepare_queue().request(
            svc,
            sources,
            workspace=workspace,
            playhead_sec=playhead_sec,
            places=snapshot.places(playhead_sec),
            include_1080p=body.include_1080p,
            retry=body.retry,
            also_keep=snapshot.shared_quick_fps,
            screen=body.screen,
        )
    )
    return _prepare_response(svc, sources, workspace, body.include_1080p)


@router.post("/api/video/prepare/cancel", response_model=VideoPrepareResponse)
def video_prepare_cancel(
    request: Request,
    include_1080p: bool = Query(False),
    only_1080p: bool = Query(False),
    path: str | None = Query(None),
) -> VideoPrepareResponse:
    """Stop building previews, or only 1080p ones (of every project), and keep finished files."""
    _require_video_enabled()
    project_path = _active_project_path(request, path)
    if project_path is None:
        raise coded_http_error(400, "No active project is open.", code="no_active_project")
    snapshot = _prepare_snapshot(request, project_path)
    workspace = snapshot.workspace_ref
    if only_1080p:
        video_prepare_queue().leave_out_1080p()
    else:
        video_prepare_queue().cancel(workspace)
    return _prepare_answer_from_snapshot(request, snapshot, project_path.parent, include_1080p)


@router.get("/api/video/still/{quick_fp}", response_model=VideoStillResponse)
def video_still(
    quick_fp: str,
    request: Request,
    source_sec: float = Query(0.0),
    keep: bool = Query(True),
    path: str | None = Query(None),
) -> VideoStillResponse:
    """The original's frame on screen at *source_sec*; ``keep=false`` for the paused monitor only."""
    _require_video_enabled()
    if not math.isfinite(source_sec) or source_sec < 0.0:
        raise coded_http_error(
            400, "source_sec must be a finite non-negative number", code="invalid_arguments"
        )
    svc, source = _camera_context(request, path, quick_fp)
    still = _call(lambda: svc.extract_full_res_still(source, source_sec, keep=keep))
    return VideoStillResponse.model_validate(still)


@media_router.get(
    "/api/video/frame",
    response_class=Response,
    responses={200: {"content": {"image/jpeg": {}}}},
)
def video_frame(
    request: Request,
    at_sec: float = Query(ge=0.0, allow_inf_nan=False),
    path: str | None = Query(None),
) -> Response:
    """A small picture of what the edited show has on screen at *at_sec*, for a comment there."""
    _require_video_enabled()
    project, project_path = _load_active_project(request, path)
    with operation(project_ref(project)):
        jpeg = _call(lambda: draw_shown_frame(project, project_path.parent, at_sec))
    return Response(jpeg, media_type="image/jpeg", headers=SHOWN_FRAME_HEADERS)


@media_router.head("/api/video/assets/{quick_fp}/{asset_path:path}", include_in_schema=False)
@media_router.get("/api/video/assets/{quick_fp}/{asset_path:path}")
def video_asset(
    quick_fp: str,
    asset_path: str,
    request: Request,
    path: str | None = Query(None),
) -> PinnedFileResponse:
    """Stream one validated proxy segment, sprite sheet, or full-res still with byte ranges."""
    svc, source = _camera_context(request, path, quick_fp)
    asset = _call(lambda: svc.resolve_cached_video_asset(source.quick_fp, asset_path))
    try:
        return PinnedFileResponse(
            asset.path,
            media_type=asset.media_type,
            content_disposition_type="inline",
            headers=_ASSET_CACHE_HEADERS,
        )
    except FileNotFoundError as exc:
        raise coded_http_error(404, "Cached video asset not found.", code="not_found") from exc
    except (OSError, ValueError) as exc:
        raise coded_http_error(
            400, "Cached video asset cannot be served.", code="invalid_arguments"
        ) from exc
