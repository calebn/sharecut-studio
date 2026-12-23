"""Host-only HTTP adapter for video camera import, listing, relink, and sync routes."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any, Literal, TypeVar

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr

from podcast_mcp.gui.routes.deps import coded_http_error, resolve_project
from podcast_mcp.models import Camera, CameraMedia, EpisodeProject, SourceRecording, load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    SyncEvidence,
    VideoImportOptions,
    collect_media,
    import_video_camera,
    plan_camera_import,
    plan_vendor_video_folder,
    relink_camera_media,
    sync_camera_to_track,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.redact import mentions_host_path
from podcast_mcp.util.video_gate import video_enabled
from podcast_mcp.util.workspace_paths import resolve_within

router = APIRouter()
_T = TypeVar("_T")

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_CONFLICT_CODES = frozenset(
    {"no_video", "relink_ambiguous", "insufficient_disk_space", "collect_plan_changed"}
)
_NOT_FOUND_CODES = frozenset({"relink_missing"})


class _FromAttr(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class _StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VideoCameraImportRequest(BaseModel):
    source_paths: list[StrictStr] = Field(..., min_length=1)
    follows_track_id: StrictStr = Field(..., min_length=1)
    label: StrictStr | None = None
    storage_mode: Literal["auto", "reference", "clone", "copy"] = "auto"
    manual_offset_sec: StrictFloat | StrictInt | None = Field(default=None, allow_inf_nan=False)
    lip_offset_ms: StrictFloat | StrictInt = Field(default=0.0, allow_inf_nan=False)


class VideoCameraPreflightRequest(_StrictInput):
    source_paths: list[StrictStr] = Field(..., min_length=1)
    storage_mode: Literal["auto", "reference", "clone", "copy"] = "auto"


class VideoCameraRelinkRequest(BaseModel):
    media_id: StrictStr = Field(..., min_length=1)
    search_roots: list[StrictStr] = Field(..., min_length=1)


class VideoCameraSyncRequest(BaseModel):
    camera_id: StrictStr | None = None
    media_id: StrictStr | None = None
    manual_offset_sec: StrictFloat | StrictInt | None = Field(default=None, allow_inf_nan=False)
    lip_offset_ms: StrictFloat | StrictInt = Field(default=0.0, allow_inf_nan=False)


class VideoCameraSyncSummaryResponse(BaseModel):
    id: str
    lead_source_id: str
    offset_sec: float
    drift_ppm: float
    lip_offset_ms: float
    method: str
    confidence: float
    confirmed: bool
    synced: bool


class VideoCameraMediaResponse(BaseModel):
    media_id: str
    source_id: str
    kind: str
    label: str | None = None
    display_path: str
    storage_mode: str | None = None
    quick_fp: str | None = None
    size_bytes: int | None = None
    duration_sec: float | None = None
    width: int | None = None
    height: int | None = None
    rotation: Literal[0, 90, 180, 270] | None = None
    display_width: int | None = None
    display_height: int | None = None
    codec: str | None = None
    file_state: Literal["present", "missing", "released"] = "present"
    outside_project: bool = False
    synced: bool
    sync: list[VideoCameraSyncSummaryResponse]


class VideoCameraResponse(BaseModel):
    camera_id: str
    label: str
    follows_track_id: str
    wide: bool
    media: list[VideoCameraMediaResponse]


class VideoCollectRequest(_StrictInput):
    apply: StrictBool = False
    # The plan the host saw; an apply is refused when the copy would now differ from it.
    expect_files: StrictInt | None = Field(default=None, ge=0)
    expect_bytes: StrictInt | None = Field(default=None, ge=0)


CollectItemStatus = Literal[
    "would_collect",
    "collected",
    "inside",
    "offline",
    "changed",
    "not_file",
    "no_space",
    "failed",
]


class VideoCollectItemResponse(BaseModel):
    path: str
    status: CollectItemStatus
    dest: str | None = None
    bytes: int
    error: str | None = None


class VideoCollectResponse(BaseModel):
    apply: bool
    would_collect: int
    collected: int
    inside: int
    offline: int
    failures: int
    bytes_to_copy: int
    bytes_copied: int
    free_bytes: int | None = None
    items: list[VideoCollectItemResponse]


class VideoCamerasResponse(BaseModel):
    visible: bool = False
    cameras: list[VideoCameraResponse] = Field(default_factory=list)


class VideoImportedMediaResponse(_FromAttr):
    media_id: str
    source_id: str
    path: str
    kind: str
    storage_mode: str
    quick_fp: str
    sha256: str
    size_bytes: int
    sync_method: str
    sync_confidence: float
    synced: bool


class VideoCameraImportResponse(BaseModel):
    camera_id: str
    label: str
    follows_track_id: str
    lead_source_id: str
    media: list[VideoImportedMediaResponse]
    warnings: list[str]


class VideoPreflightFileResponse(_FromAttr):
    path: str
    size_bytes: int
    duration_sec: float | None = None
    display_width: int | None = None
    display_height: int | None = None
    codec: str | None = None
    storage_mode: Literal["reference", "clone", "copy"] | None = None
    copy_bytes: int
    preview_bytes: int
    refusal: str | None = None


class VideoCameraPreflightResponse(_FromAttr):
    """What the import would do. ``ready`` is false while a file or the disk stops it."""

    ready: bool
    files: list[VideoPreflightFileResponse]
    source_bytes: int
    copy_bytes: int
    preview_bytes: int
    free_bytes: int | None = None
    enough_space: bool | None = None
    problem: str | None = None


class VideoCameraRelinkResponse(BaseModel):
    camera_id: str
    media_id: str
    source_id: str
    previous_path: str
    path: str
    verified_by: str


class VideoCameraSyncItemResponse(_FromAttr):
    camera_id: str
    media_id: str
    lead_source_id: str
    method: str
    confidence: float
    offset_sec: float
    synced: bool
    detail: str


class VideoCameraSyncResponse(BaseModel):
    results: list[VideoCameraSyncItemResponse]


class VideoFolderDiscoveryRequest(_StrictInput):
    folder_path: StrictStr = Field(..., min_length=1)


class VideoChapterGroupResponse(BaseModel):
    group_key: str
    camera_family: Literal["gopro", "chapter_suffix", "single"]
    file_relpaths: list[str]


class VideoFolderPersonResponse(BaseModel):
    speaker_label: str
    audio_relpaths: list[str]
    video_relpaths: list[str]
    chapter_groups: list[VideoChapterGroupResponse]
    suggested_track_id: str | None = None


class VideoFolderDiscoveryResponse(BaseModel):
    vendor: Literal["riverside", "zoom", "squadcast", "zencastr", "unknown"]
    folder_relpath: str
    people: list[VideoFolderPersonResponse]
    unmatched_relpaths: list[str]
    scanned_files: int
    truncated: bool = False


def _require_video_enabled() -> None:
    if not video_enabled():
        raise coded_http_error(403, "Video editing is disabled", code="video_disabled")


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


def _require_active_project_path(request: Request, path: str | None) -> Path:
    project_path = _active_project_path(request, path)
    if project_path is None:
        raise coded_http_error(400, "No active project is open.", code="no_active_project")
    return project_path


def _scrub_display_path(raw: str, workspace: Path) -> str:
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


def _resolve_input_path(raw: str, workspace: Path, *, field_name: str) -> Path:
    if not raw.strip():
        raise CodedValueError(
            f"{field_name} entries must be non-empty paths.", code="invalid_arguments"
        )
    if _CONTROL_RE.search(raw):
        raise CodedValueError(
            f"{field_name} entries must not contain control characters.",
            code="invalid_arguments",
        )
    raw_path = Path(raw)
    expanded = raw_path.expanduser()
    posix_parts = PurePosixPath(raw.replace("\\", "/")).parts
    if ".." in raw_path.parts or ".." in expanded.parts or ".." in posix_parts:
        raise CodedValueError(
            f"{field_name} entries must not contain '..' segments.", code="invalid_arguments"
        )
    if not expanded.is_absolute():
        candidate = workspace / expanded
        if candidate.is_symlink():
            raise CodedValueError(
                f"{field_name} entries must not be symbolic links.", code="invalid_arguments"
            )
        try:
            return resolve_within(workspace, raw)
        except ValueError as exc:
            raise CodedValueError(
                f"{field_name} entries must stay inside the project workspace.",
                code="invalid_arguments",
            ) from exc
    return expanded


def _resolve_input_paths(raw_paths: list[str], workspace: Path, *, field_name: str) -> list[Path]:
    return [_resolve_input_path(item, workspace, field_name=field_name) for item in raw_paths]


def _base_options(request: Request) -> VideoImportOptions:
    opts = getattr(request.app.state, "video_ingest_options", None)
    return opts if isinstance(opts, VideoImportOptions) else VideoImportOptions()


def _apply_sync_overrides(
    base: SyncEvidence | None,
    manual_offset_sec: float | None,
    lip_offset_ms: float,
) -> SyncEvidence:
    if base is None:
        return SyncEvidence(manual_offset_sec=manual_offset_sec, lip_offset_ms=lip_offset_ms)
    offset = manual_offset_sec if manual_offset_sec is not None else base.manual_offset_sec
    lip = lip_offset_ms if lip_offset_ms != 0.0 else base.lip_offset_ms
    return replace(base, manual_offset_sec=offset, lip_offset_ms=lip)


def _merged_sync_evidence(
    base_evidence: Any,
    manual_offset_sec: float | None,
    lip_offset_ms: float,
) -> Any:
    if manual_offset_sec is None and lip_offset_ms == 0.0:
        return base_evidence
    if callable(base_evidence):
        return lambda proj, lead, cam: _apply_sync_overrides(
            base_evidence(proj, lead, cam), manual_offset_sec, lip_offset_ms
        )
    return _apply_sync_overrides(base_evidence, manual_offset_sec, lip_offset_ms)


def _import_options(
    request: Request,
    manual_offset_sec: float | None,
    lip_offset_ms: float,
) -> VideoImportOptions:
    opts = _base_options(request)
    evidence = _merged_sync_evidence(opts.sync_evidence, manual_offset_sec, lip_offset_ms)
    if evidence is opts.sync_evidence:
        return opts
    return replace(opts, sync_evidence=evidence)


def _file_state(
    source: SourceRecording | None, workspace: Path
) -> Literal["present", "missing", "released"]:
    """Whether a camera file is on this computer: the offline slate reads it.

    A file this computer cannot reach (no permission, a stale network mount) reads as
    missing; the check never fails the camera list.
    """
    if source is None:
        return "missing"
    remote = source.storage.remote if source.storage is not None else None
    try:
        found = _stored_path(source, workspace).is_file()
    except (OSError, RuntimeError, ValueError):
        found = False
    if found:
        return "present"
    return "released" if remote is not None and remote.released else "missing"


def _stored_path(source: SourceRecording, workspace: Path) -> Path:
    stored = Path(source.path).expanduser()
    return stored if stored.is_absolute() else workspace / stored


def _outside_project(source: SourceRecording | None, workspace: Path) -> bool:
    """A file kept in place outside the project folder: what Collect media would copy."""
    if source is None or source.storage is None or source.storage.mode != "reference":
        return False
    try:
        stored = _stored_path(source, workspace)
        # Collect media copies a link's bytes too, wherever it points.
        return stored.is_symlink() or not stored.resolve().is_relative_to(workspace.resolve())
    except (OSError, RuntimeError, ValueError):
        return True


def _media_view(
    project: EpisodeProject, media: CameraMedia, workspace: Path
) -> VideoCameraMediaResponse:
    source = project.source_by_id(media.source_id)
    storage = source.storage if source is not None else None
    video = source.video if source is not None else None
    sync_rows = [
        VideoCameraSyncSummaryResponse(
            id=row.id,
            lead_source_id=row.lead_source_id,
            offset_sec=row.offset_sec,
            drift_ppm=row.drift_ppm,
            lip_offset_ms=row.lip_offset_ms,
            method=row.method,
            confidence=row.confidence,
            confirmed=row.confirmed,
            synced=row.usable,
        )
        for row in media.sync
    ]
    rotation = video.rotation if video is not None else None
    if video is not None:
        disp_w, disp_h = (
            (video.height, video.width) if rotation in (90, 270) else (video.width, video.height)
        )
    else:
        disp_w, disp_h = None, None
    return VideoCameraMediaResponse(
        media_id=media.id,
        source_id=media.source_id,
        kind=media.kind,
        label=media.label,
        display_path=_scrub_display_path(source.path, workspace) if source is not None else "",
        storage_mode=storage.mode if storage is not None else None,
        quick_fp=storage.quick_fp if storage is not None else None,
        size_bytes=storage.size_bytes if storage is not None else None,
        duration_sec=(
            video.duration_sec
            if video is not None
            else (source.duration_sec if source is not None else None)
        ),
        width=video.width if video is not None else None,
        height=video.height if video is not None else None,
        rotation=rotation,
        display_width=disp_w,
        display_height=disp_h,
        codec=video.codec if video is not None else None,
        file_state=_file_state(source, workspace),
        outside_project=_outside_project(source, workspace),
        synced=any(row.usable for row in media.sync),
        sync=sync_rows,
    )


def _camera_view(project: EpisodeProject, camera: Camera, workspace: Path) -> VideoCameraResponse:
    return VideoCameraResponse(
        camera_id=camera.id,
        label=camera.label,
        follows_track_id=camera.follows_track_id,
        wide=camera.wide,
        media=[_media_view(project, m, workspace) for m in camera.media],
    )


def _sync_targets(
    project: EpisodeProject, camera_id: str | None, media_id: str | None
) -> list[tuple[str, str]]:
    if camera_id is not None and not camera_id.strip():
        raise CodedValueError("camera_id must be a non-empty string.", code="invalid_arguments")
    if media_id is not None and not media_id.strip():
        raise CodedValueError("media_id must be a non-empty string.", code="invalid_arguments")
    if media_id is not None and camera_id is None:
        raise CodedValueError(
            "camera_id is required when media_id is provided.", code="invalid_arguments"
        )
    if camera_id is not None and media_id is not None:
        return [(camera_id, media_id)]
    if camera_id is not None:
        camera = next((c for c in project.timeline.cameras if c.id == camera_id), None)
        if camera is None:
            raise CodedValueError(
                f"Unknown camera {camera_id!r} in this project.", code="invalid_arguments"
            )
        if not camera.media:
            raise CodedValueError(
                f"Camera {camera_id!r} has no media to sync.", code="invalid_arguments"
            )
        return [(camera.id, m.id) for m in camera.media]
    targets = [(cam.id, m.id) for cam in project.timeline.cameras for m in cam.media]
    if not targets:
        raise CodedValueError("This project has no camera media to sync.", code="no_video")
    return targets


@router.get("/api/video/cameras", response_model=VideoCamerasResponse)
def video_cameras_list(request: Request, path: str | None = Query(None)) -> VideoCamerasResponse:
    if not video_enabled():
        return VideoCamerasResponse(visible=False, cameras=[])
    project_path = _active_project_path(request, path)
    if project_path is None:
        return VideoCamerasResponse(visible=False, cameras=[])
    project = load_project(project_path)
    if not project.timeline.cameras:
        return VideoCamerasResponse(visible=False, cameras=[])
    workspace = project_path.parent
    return VideoCamerasResponse(
        visible=True,
        cameras=[_camera_view(project, cam, workspace) for cam in project.timeline.cameras],
    )


@router.post("/api/video/cameras/import", response_model=VideoCameraImportResponse)
def video_cameras_import(
    body: VideoCameraImportRequest,
    request: Request,
    path: str | None = Query(None),
) -> VideoCameraImportResponse:
    _require_video_enabled()
    project_path = _require_active_project_path(request, path)
    workspace = project_path.parent
    resolved_paths = _call(
        lambda: _resolve_input_paths(body.source_paths, workspace, field_name="source_paths")
    )
    manual_offset = float(body.manual_offset_sec) if body.manual_offset_sec is not None else None
    options = _import_options(request, manual_offset, float(body.lip_offset_ms))
    result = _call(
        lambda: import_video_camera(
            ProjectWorkspace.open(project_path),
            source_paths=resolved_paths,
            follows_track_id=body.follows_track_id,
            options=options,
            label=body.label,
            storage_mode=body.storage_mode,
        )
    )
    media_rows = [
        VideoImportedMediaResponse.model_validate(item).model_copy(
            update={"path": _scrub_display_path(item.path, workspace)}
        )
        for item in result.media
    ]
    warnings = ["Warning withheld" if mentions_host_path(msg) else msg for msg in result.warnings]
    return VideoCameraImportResponse(
        camera_id=result.camera_id,
        label=result.label,
        follows_track_id=result.follows_track_id,
        lead_source_id=result.lead_source_id,
        media=media_rows,
        warnings=warnings,
    )


@router.post("/api/video/cameras/preflight", response_model=VideoCameraPreflightResponse)
def video_cameras_preflight(
    body: VideoCameraPreflightRequest,
    request: Request,
    path: str | None = Query(None),
) -> VideoCameraPreflightResponse:
    """Files, sizes, storage and disk space of a camera import. Changes nothing."""
    _require_video_enabled()
    project_path = _require_active_project_path(request, path)
    workspace = project_path.parent
    found: list[Path] = []
    unusable: list[VideoPreflightFileResponse] = []
    for raw in body.source_paths:
        try:
            found.append(_resolve_input_path(raw, workspace, field_name="source_paths"))
        except (CodedValueError, OSError, RuntimeError):  # RuntimeError: no such ~user
            unusable.append(
                VideoPreflightFileResponse(
                    path=raw,
                    size_bytes=0,
                    copy_bytes=0,
                    preview_bytes=0,
                    refusal="Enter the file's full path. Links and '..' don't work here.",
                )
            )
    plan = _call(
        lambda: plan_camera_import(
            ProjectWorkspace.open(project_path),
            source_paths=found,
            options=_base_options(request),
            storage_mode=body.storage_mode,
        )
    )
    wire = VideoCameraPreflightResponse.model_validate(plan)
    wire.files.extend(unusable)
    wire.ready = wire.ready and not unusable
    for row in wire.files:
        row.path = _scrub_display_path(row.path, workspace)
        if row.refusal and mentions_host_path(row.refusal):
            row.refusal = "This file can't be imported."
    return wire


@router.post("/api/video/cameras/{camera_id}/relink", response_model=VideoCameraRelinkResponse)
def video_camera_relink(
    camera_id: str,
    body: VideoCameraRelinkRequest,
    request: Request,
    path: str | None = Query(None),
) -> VideoCameraRelinkResponse:
    _require_video_enabled()
    project_path = _require_active_project_path(request, path)
    project = load_project(project_path)
    if not project.timeline.cameras:
        raise _coded_error(CodedValueError("This project has no video.", code="no_video"))
    workspace = project_path.parent
    roots = _call(
        lambda: _resolve_input_paths(body.search_roots, workspace, field_name="search_roots")
    )
    result = _call(
        lambda: relink_camera_media(
            ProjectWorkspace.open(project_path),
            camera_id=camera_id,
            media_id=body.media_id,
            search_roots=roots,
        )
    )
    return VideoCameraRelinkResponse(
        camera_id=result.camera_id,
        media_id=result.media_id,
        source_id=result.source_id,
        previous_path=_scrub_display_path(result.previous_path, workspace),
        path=_scrub_display_path(result.path, workspace),
        verified_by=result.verified_by,
    )


@router.post("/api/video/cameras/sync", response_model=VideoCameraSyncResponse)
def video_cameras_sync(
    body: VideoCameraSyncRequest,
    request: Request,
    path: str | None = Query(None),
) -> VideoCameraSyncResponse:
    _require_video_enabled()
    project_path = _require_active_project_path(request, path)
    project = load_project(project_path)
    if not project.timeline.cameras:
        raise _coded_error(CodedValueError("This project has no video.", code="no_video"))
    targets = _call(lambda: _sync_targets(project, body.camera_id, body.media_id))
    manual_offset = float(body.manual_offset_sec) if body.manual_offset_sec is not None else None
    evidence = _merged_sync_evidence(
        _base_options(request).sync_evidence, manual_offset, float(body.lip_offset_ms)
    )

    def _run_sync() -> list[VideoCameraSyncItemResponse]:
        ws = ProjectWorkspace.open(project_path)
        items: list[VideoCameraSyncItemResponse] = []
        for cam_id, med_id in targets:
            row = sync_camera_to_track(ws, camera_id=cam_id, media_id=med_id, evidence=evidence)
            detail = "Sync updated" if mentions_host_path(row.detail) else row.detail
            items.append(
                VideoCameraSyncItemResponse.model_validate(row).model_copy(
                    update={"detail": detail}
                )
            )
        return items

    return VideoCameraSyncResponse(results=_call(_run_sync))


@router.post("/api/video/cameras/discover-folder", response_model=VideoFolderDiscoveryResponse)
def video_cameras_discover_folder(
    body: VideoFolderDiscoveryRequest,
    request: Request,
    path: str | None = Query(None),
) -> VideoFolderDiscoveryResponse:
    _require_video_enabled()
    project_path = _require_active_project_path(request, path)
    workspace = project_path.parent
    result = _call(
        lambda: plan_vendor_video_folder(
            ProjectWorkspace.open(project_path),
            body.folder_path,
        )
    )
    people = [
        VideoFolderPersonResponse(
            speaker_label=person.speaker_label,
            audio_relpaths=[_scrub_display_path(p, workspace) for p in person.audio_relpaths],
            video_relpaths=[_scrub_display_path(p, workspace) for p in person.video_relpaths],
            chapter_groups=[
                VideoChapterGroupResponse(
                    group_key=group.group_key,
                    camera_family=group.camera_family,
                    file_relpaths=[_scrub_display_path(f, workspace) for f in group.file_relpaths],
                )
                for group in person.chapter_groups
            ],
            suggested_track_id=person.suggested_track_id,
        )
        for person in result.people
    ]
    return VideoFolderDiscoveryResponse(
        vendor=result.vendor,
        folder_relpath=_scrub_display_path(result.folder_relpath, workspace),
        people=people,
        unmatched_relpaths=[_scrub_display_path(p, workspace) for p in result.unmatched_relpaths],
        scanned_files=result.scanned_files,
        truncated=result.truncated,
    )


@router.post("/api/video/cameras/collect", response_model=VideoCollectResponse)
def video_cameras_collect(
    body: VideoCollectRequest,
    request: Request,
    path: str | None = Query(None),
) -> VideoCollectResponse:
    """Collect media: copy files kept in place into the project; a dry run unless ``apply``."""
    _require_video_enabled()
    project_path = _require_active_project_path(request, path)
    workspace = project_path.parent
    wire = _call(
        lambda: collect_media(
            str(project_path),
            apply=body.apply,
            expect_files=body.expect_files,
            expect_bytes=body.expect_bytes,
        ).wire()
    )
    return VideoCollectResponse(
        apply=wire["apply"],
        would_collect=wire["would_collect"],
        collected=wire["collected"],
        inside=wire["inside"],
        offline=wire["offline"],
        failures=wire["failures"],
        bytes_to_copy=wire["bytes_to_copy"],
        bytes_copied=wire["bytes_copied"],
        free_bytes=wire["free_bytes"],
        items=[
            VideoCollectItemResponse(
                path=_scrub_display_path(item["path"], workspace),
                status=item["status"],
                dest=_scrub_display_path(item["dest"], workspace) if item["dest"] else None,
                bytes=item["bytes"],
                error=item["error"],
            )
            for item in wire["items"]
        ],
    )
