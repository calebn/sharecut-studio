"""Host-only HTTP adapter for video camera check, listing, relink, and sync routes."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr

from podcast_mcp.gui.response_schemas_media import ExportJobStartedResponse
from podcast_mcp.gui.routes._video_ingest_common import (
    active_project_path,
    answered,
    base_options,
    job_started,
    require_project,
    require_video_enabled,
    resolve_input_path,
    resolve_input_paths,
    video_error,
)
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    EpisodeProject,
    SourceRecording,
    load_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs import JobManager
from podcast_mcp.services.media import (
    CameraFileState,
    camera_file_row,
    camera_syncs,
    check_changed_file,
    check_find_missing,
    check_relink,
    collect_media,
    place_camera,
    plan_camera_import,
    remove_camera,
    shown_media_path,
    stored_media_path,
    use_timecode_place,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.redact import mentions_host_path
from podcast_mcp.util.video_gate import video_enabled

router = APIRouter()


class _FromAttr(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class _StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VideoCameraPreflightRequest(_StrictInput):
    source_paths: list[StrictStr] = Field(..., min_length=1)
    #: The camera that gets the files; leave it out for a new one.
    camera_id: StrictStr | None = Field(default=None, min_length=1)
    storage_mode: Literal["auto", "reference", "clone", "copy"] = "auto"
    #: Those of ``source_paths`` whose sound is to make new people.
    new_people_paths: list[StrictStr] = Field(default_factory=list)
    #: The name of one new person whom all of them are of. Without it they are told by file name.
    new_person_label: StrictStr | None = None


class VideoCameraRelinkRequest(BaseModel):
    media_id: StrictStr = Field(..., min_length=1)
    #: Leave it out to go on with the changed file that is in the place of the imported one.
    search_roots: list[StrictStr] | None = Field(default=None, min_length=1)


class VideoFindMissingRequest(_StrictInput):
    search_roots: list[StrictStr] = Field(..., min_length=1)


class VideoCameraRemoveRequest(_StrictInput):
    #: One file of the camera; leave it out for the camera with all its files.
    media_id: StrictStr | None = Field(default=None, min_length=1)


class VideoCameraRemoveResponse(_FromAttr):
    camera_id: str
    label: str
    media_ids: list[str]
    camera_removed: bool


class VideoCameraSyncRequest(BaseModel):
    #: An offset fits one file, so it is refused without a camera.
    camera_id: StrictStr | None = None
    #: Which file, for a camera with several.
    media_id: StrictStr | None = None
    manual_offset_sec: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)
    lip_offset_ms: StrictFloat | StrictInt = Field(default=0.0, allow_inf_nan=False)


class VideoCameraTimecodeRequest(_StrictInput):
    """The proposed place of one file, as its row showed it."""

    camera_id: StrictStr = Field(..., min_length=1)
    media_id: StrictStr = Field(..., min_length=1)
    lead_source_id: StrictStr = Field(..., min_length=1)
    starts_at_sec: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)


class VideoCameraSyncRunRequest(_StrictInput):
    #: Leave both out for every camera.
    camera_id: StrictStr | None = Field(default=None, min_length=1)
    media_id: StrictStr | None = Field(default=None, min_length=1)
    #: Also measure files that are in sync; without it they are left as they are.
    remeasure: StrictBool = False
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


class VideoCameraProposedPlaceResponse(BaseModel):
    """Where only its timecode puts a file. The show doesn't use it before someone takes it."""

    lead_source_id: str
    #: The second of that recording at which the file starts.
    starts_at_sec: float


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
    file_state: CameraFileState = "present"
    outside_project: bool = False
    synced: bool
    proposed: VideoCameraProposedPlaceResponse | None = None
    sync: list[VideoCameraSyncSummaryResponse]


class VideoCameraResponse(BaseModel):
    camera_id: str
    label: str
    follows_track_id: str
    wide: bool
    media: list[VideoCameraMediaResponse]


class VideoCollectRunRequest(_StrictInput):
    # The plan the host saw; the run is refused when the copy would now differ from it.
    expect_files: StrictInt = Field(..., ge=0)
    expect_bytes: StrictInt = Field(..., ge=0)


class VideoCollectCountsResponse(BaseModel):
    apply: bool
    would_collect: int
    collected: int
    inside: int
    offline: int
    changed: int
    not_file: int
    no_space: int
    failed: int
    failures: int
    bytes_to_copy: int
    bytes_copied: int
    free_bytes: int | None = None


class VideoCamerasResponse(BaseModel):
    visible: bool = False
    cameras: list[VideoCameraResponse] = Field(default_factory=list)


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
    #: Which sound track a new person gets, where the file has several.
    sound_note: str | None = None


class VideoPlannedPersonResponse(_FromAttr):
    label: str
    #: Their files, by place in the ``source_paths`` of the request.
    files: list[int]


class VideoCameraPreflightResponse(_FromAttr):
    """What the import would do. ``ready`` is false while a file or the disk stops it."""

    ready: bool
    files: list[VideoPreflightFileResponse]
    source_bytes: int
    copy_bytes: int
    preview_bytes: int
    free_bytes: int | None = None
    enough_space: bool | None = None
    #: Some files were recorded at the same time, so they may be of two cameras.
    same_time: bool = False
    #: What the sound of new people takes on the disk.
    sound_bytes: int = 0
    people: list[VideoPlannedPersonResponse] = Field(default_factory=list)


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


def _outside_project(source: SourceRecording | None, workspace: Path) -> bool:
    """A file kept in place outside the project folder: what Collect media would copy."""
    if source is None or source.storage is None or source.storage.mode != "reference":
        return False
    try:
        stored = stored_media_path(source, workspace)
        # Collect media copies a link's bytes too, wherever it points.
        return stored.is_symlink() or not stored.resolve().is_relative_to(workspace.resolve())
    except (OSError, RuntimeError, ValueError):
        return True


def _media_view(
    project: EpisodeProject,
    camera: Camera,
    media: CameraMedia,
    workspace: Path,
    in_sync: Sequence[CameraSync],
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
            synced=row in in_sync,
        )
        for row in media.sync
    ]
    row = camera_file_row(project, camera, media, workspace, in_sync)
    proposed = None
    if row.proposed and row.lead_source_id is not None and row.starts_at_sec is not None:
        proposed = VideoCameraProposedPlaceResponse(
            lead_source_id=row.lead_source_id, starts_at_sec=row.starts_at_sec
        )
    rotation = video.rotation if video is not None else None
    if video is not None:
        disp_w, disp_h = video.shown_size
    else:
        disp_w, disp_h = None, None
    return VideoCameraMediaResponse(
        media_id=media.id,
        source_id=media.source_id,
        kind=media.kind,
        label=row.name,
        display_path=row.path,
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
        file_state=row.state,
        outside_project=_outside_project(source, workspace),
        synced=bool(in_sync),
        proposed=proposed,
        sync=sync_rows,
    )


def _camera_view(project: EpisodeProject, camera: Camera, workspace: Path) -> VideoCameraResponse:
    syncs = camera_syncs(project, camera)
    return VideoCameraResponse(
        camera_id=camera.id,
        label=camera.label,
        follows_track_id=camera.follows_track_id,
        wide=camera.wide,
        media=[
            _media_view(project, camera, m, workspace, syncs.get(m.id, ())) for m in camera.media
        ],
    )


def _search_folders(typed: list[str], workspace: Path) -> list[Path]:
    try:
        return resolve_input_paths(typed, workspace, field_name="search_roots")
    except CodedValueError as exc:
        raise CodedValueError(
            "Enter each folder's full path. Links and '..' don't work here.", code=exc.code
        ) from exc


def _video_project(project_path: Path) -> EpisodeProject:
    project = load_project(project_path)
    if not project.timeline.cameras:
        raise video_error(CodedValueError("This project has no video.", code="no_video"))
    return project


def _check_sync_target(
    project: EpisodeProject, camera_id: str | None, media_id: str | None
) -> None:
    """Refuse a camera to listen to that isn't there or has no file."""
    if media_id is not None and camera_id is None:
        raise CodedValueError(
            "camera_id is required when media_id is provided.", code="invalid_arguments"
        )
    if camera_id is None:
        if not any(camera.media for camera in project.timeline.cameras):
            raise CodedValueError("This project has no camera media to sync.", code="no_video")
        return
    camera = next((c for c in project.timeline.cameras if c.id == camera_id), None)
    if camera is None:
        raise CodedValueError(
            f"Unknown camera {camera_id!r} in this project.", code="invalid_arguments"
        )
    if media_id is None and not camera.media:
        raise CodedValueError(
            f"Camera {camera_id!r} has no media to sync.", code="invalid_arguments"
        )


@router.get("/api/video/cameras", response_model=VideoCamerasResponse)
def video_cameras_list(request: Request, path: str | None = Query(None)) -> VideoCamerasResponse:
    if not video_enabled():
        return VideoCamerasResponse(visible=False, cameras=[])
    project_path = active_project_path(request, path)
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


@router.post("/api/video/cameras/preflight", response_model=VideoCameraPreflightResponse)
def video_cameras_preflight(
    body: VideoCameraPreflightRequest,
    request: Request,
    path: str | None = Query(None),
) -> VideoCameraPreflightResponse:
    """Files, sizes, storage and disk space of a camera import. Changes nothing."""
    require_video_enabled()
    project_path = require_project(request, path)
    workspace = project_path.parent
    found: list[Path] = []
    places: list[int] = []
    new: set[Path] = set()
    unusable: list[VideoPreflightFileResponse] = []
    for place, raw in enumerate(body.source_paths):
        try:
            found.append(resolve_input_path(raw, workspace, field_name="source_paths"))
            places.append(place)
            if raw in body.new_people_paths:
                new.add(found[-1])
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
    plan = answered(
        lambda: plan_camera_import(
            ProjectWorkspace.open(project_path),
            source_paths=found,
            camera_id=body.camera_id,
            options=base_options(request),
            storage_mode=body.storage_mode,
            people_from=new,
            label=body.new_person_label,
        )
    )
    wire = VideoCameraPreflightResponse.model_validate(plan)
    for person in wire.people:
        person.files = [places[at] for at in person.files]
    wire.files.extend(unusable)
    wire.ready = wire.ready and not unusable
    for row in wire.files:
        row.path = shown_media_path(row.path, workspace)
        if row.refusal and mentions_host_path(row.refusal):
            row.refusal = "This file can't be imported."
    return wire


@router.post("/api/video/cameras/{camera_id}/remove", response_model=VideoCameraRemoveResponse)
def video_camera_remove(
    camera_id: str,
    body: VideoCameraRemoveRequest,
    request: Request,
    path: str | None = Query(None),
) -> VideoCameraRemoveResponse:
    """Takes a camera or one of its files out of the project. Its files stay on disk."""
    require_video_enabled()
    project_path = require_project(request, path)
    result = answered(
        lambda: remove_camera(
            ProjectWorkspace.open(project_path), camera_id=camera_id, media_id=body.media_id
        )
    )
    return VideoCameraRemoveResponse.model_validate(result)


@router.post("/api/video/cameras/{camera_id}/relink/run", response_model=ExportJobStartedResponse)
def video_camera_relink_run(
    camera_id: str,
    body: VideoCameraRelinkRequest,
    request: Request,
    path: str | None = Query(None),
) -> ExportJobStartedResponse:
    """Find a camera file, or go on with a changed one, as a job with a Cancel.

    What can be told without reading all of the file is refused at once.
    """
    require_video_enabled()
    project_path = require_project(request, path)
    _video_project(project_path)
    workspace = project_path.parent
    ws, raw_roots = ProjectWorkspace.open(project_path), body.search_roots
    media: dict[str, Any] = {"camera_id": camera_id, "media_id": body.media_id}
    if raw_roots is None:
        media["probe"] = base_options(request).probe
        answered(lambda: check_changed_file(ws, **media))
    else:
        media["search_roots"] = answered(lambda: _search_folders(raw_roots, workspace))
        answered(lambda: check_relink(ws, **media))
    jobs: JobManager = request.app.state.jobs
    return job_started(lambda: jobs.start_video_relink(project_path, media))


@router.post("/api/video/cameras/relink/run", response_model=ExportJobStartedResponse)
def video_cameras_find_missing_run(
    body: VideoFindMissingRequest, request: Request, path: str | None = Query(None)
) -> ExportJobStartedResponse:
    """Find every camera file that is missing, as a job with a Cancel."""
    require_video_enabled()
    project_path = require_project(request, path)
    _video_project(project_path)
    ws = ProjectWorkspace.open(project_path)
    roots = answered(lambda: _search_folders(body.search_roots, project_path.parent))
    answered(lambda: check_find_missing(ws, search_roots=roots))
    jobs: JobManager = request.app.state.jobs
    return job_started(lambda: jobs.start_video_relink(project_path, {"search_roots": roots}))


@router.post("/api/video/cameras/sync", response_model=VideoCameraSyncResponse)
def video_cameras_sync(
    body: VideoCameraSyncRequest,
    request: Request,
    path: str | None = Query(None),
) -> VideoCameraSyncResponse:
    """Put one camera file at an offset that the host typed."""
    require_video_enabled()
    project_path = require_project(request, path)
    _video_project(project_path)
    camera_id = body.camera_id
    if camera_id is None:
        # Cameras started at different moments, so one offset is wrong for all but one.
        raise video_error(
            CodedValueError(
                "An offset fits one file. Pick the camera it is for.",
                code="invalid_arguments",
            )
        )
    placed = answered(
        lambda: place_camera(
            ProjectWorkspace.open(project_path),
            camera_id=camera_id,
            media_id=body.media_id,
            offset_sec=float(body.manual_offset_sec),
            lip_offset_ms=float(body.lip_offset_ms),
        )
    )
    item = VideoCameraSyncItemResponse.model_validate(placed)
    if mentions_host_path(item.detail):
        item.detail = "Sync updated"
    return VideoCameraSyncResponse(results=[item])


@router.post("/api/video/cameras/sync/timecode", response_model=VideoCameraSyncResponse)
def video_cameras_sync_timecode(
    body: VideoCameraTimecodeRequest, request: Request, path: str | None = Query(None)
) -> VideoCameraSyncResponse:
    """Take the place that its timecode proposes for one camera file, if it still does."""
    require_video_enabled()
    project_path = require_project(request, path)
    _video_project(project_path)
    placed = answered(
        lambda: use_timecode_place(ProjectWorkspace.open(project_path), **body.model_dump())
    )
    return VideoCameraSyncResponse(results=[VideoCameraSyncItemResponse.model_validate(placed)])


@router.post("/api/video/cameras/sync/run", response_model=ExportJobStartedResponse)
def video_cameras_sync_run(
    body: VideoCameraSyncRunRequest, request: Request, path: str | None = Query(None)
) -> ExportJobStartedResponse:
    """Line cameras up with the sound they follow, by listening, as a job with a Cancel."""
    require_video_enabled()
    project_path = require_project(request, path)
    project = _video_project(project_path)
    answered(lambda: _check_sync_target(project, body.camera_id, body.media_id))
    jobs: JobManager = request.app.state.jobs
    return job_started(lambda: jobs.start_video_sync(project_path, body.model_dump()))


@router.post("/api/video/cameras/collect", response_model=VideoCollectCountsResponse)
def video_cameras_collect(
    request: Request, path: str | None = Query(None)
) -> VideoCollectCountsResponse:
    """What Collect media would copy into the project; it changes nothing."""
    require_video_enabled()
    project_path = require_project(request, path)
    return VideoCollectCountsResponse.model_validate(
        answered(lambda: collect_media(str(project_path)).counts())
    )


@router.post("/api/video/cameras/collect/run", response_model=ExportJobStartedResponse)
def video_cameras_collect_run(
    body: VideoCollectRunRequest, request: Request, path: str | None = Query(None)
) -> ExportJobStartedResponse:
    """Collect media: copy files kept in place into the project, as a job with a Cancel."""
    require_video_enabled()
    project_path = require_project(request, path)
    jobs: JobManager = request.app.state.jobs
    return job_started(
        lambda: jobs.start_video_collect(
            project_path, expect_files=body.expect_files, expect_bytes=body.expect_bytes
        )
    )
