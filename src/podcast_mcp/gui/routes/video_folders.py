"""Host-only routes for camera files the host picks: their window, a folder of them, everyone at once."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, StrictStr

from podcast_mcp.gui.host_file_dialog import pick_files, pick_folder
from podcast_mcp.gui.response_schemas_host import (
    ProjectPickCancelledResponse,
    ProjectPickUnavailableResponse,
)
from podcast_mcp.gui.response_schemas_media import ExportJobStartedResponse
from podcast_mcp.gui.routes._video_ingest_common import (
    answered,
    job_started,
    require_project,
    require_video_enabled,
    resolve_input_paths,
)
from podcast_mcp.gui.routes.deps import host_pick, is_loopback_peer
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs import JobManager
from podcast_mcp.services.media import (
    CAMERA_FILE_TYPES,
    CameraToImport,
    plan_vendor_video_folder,
)

router = APIRouter()


class _FromAttr(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VideoFolderDiscoveryRequest(_Strict):
    folder_path: StrictStr = Field(..., min_length=1)


class VideoPickRequest(_Strict):
    what: Literal["files", "folder"]


class VideoPickSelectedResponse(BaseModel):
    """The files, or the one folder, as an import and a scan take them."""

    paths: list[str]


VideoPickResponse = (
    VideoPickSelectedResponse | ProjectPickCancelledResponse | ProjectPickUnavailableResponse
)


class VideoChapterGroupResponse(_FromAttr):
    group_key: str
    camera_family: Literal["gopro", "chapter_suffix", "single"]
    file_paths: list[str]
    #: Bytes of each file, in the same order.
    file_sizes: list[int]


class VideoFolderPersonResponse(_FromAttr):
    speaker_label: str
    audio_paths: list[str]
    video_paths: list[str]
    chapter_groups: list[VideoChapterGroupResponse]
    suggested_track_id: str | None = None


class VideoFolderDiscoveryResponse(_FromAttr):
    vendor: Literal["riverside", "zoom", "squadcast", "zencastr", "unknown"]
    folder: str
    people: list[VideoFolderPersonResponse]
    unmatched_paths: list[str]
    scanned_files: int
    truncated: bool = False


class VideoPersonCameraRequest(_Strict):
    source_paths: list[StrictStr] = Field(..., min_length=1)
    label: StrictStr = Field(..., min_length=1)
    follows_track_id: StrictStr = Field(..., min_length=1)


class VideoCamerasImportRunRequest(_Strict):
    cameras: list[VideoPersonCameraRequest] = Field(..., min_length=1)
    storage_mode: Literal["auto", "reference", "clone", "copy"] = "auto"
    lip_offset_ms: StrictFloat | StrictInt = Field(default=0.0, allow_inf_nan=False)


@router.post("/api/video/cameras/discover-folder", response_model=VideoFolderDiscoveryResponse)
def video_cameras_discover_folder(
    body: VideoFolderDiscoveryRequest,
    request: Request,
    path: str | None = Query(None),
) -> VideoFolderDiscoveryResponse:
    require_video_enabled()
    project_path = require_project(request, path)
    result = answered(
        lambda: plan_vendor_video_folder(
            ProjectWorkspace.open(project_path),
            body.folder_path,
            anywhere=is_loopback_peer(request),
        )
    )
    return VideoFolderDiscoveryResponse.model_validate(result)


@router.post(
    "/api/video/cameras/pick",
    response_model=VideoPickResponse,
    response_model_exclude_unset=True,
)
def video_cameras_pick(body: VideoPickRequest, request: Request) -> dict[str, object]:
    """Ask for camera files, or a folder of them, in this computer's own dialog.

    A browser never tells a page where a file is, and a camera file is too large to upload.
    """
    require_video_enabled()
    if body.what == "files":
        return host_pick(
            request,
            lambda: pick_files(
                "Choose camera files", kind="Video files", extensions=CAMERA_FILE_TYPES
            ),
            lambda result: {"paths": list(result.paths)},
        )
    return host_pick(
        request,
        lambda: pick_folder("Choose a folder of camera files"),
        lambda result: {"paths": [result.path]},
    )


@router.post("/api/video/cameras/import/run", response_model=ExportJobStartedResponse)
def video_cameras_import_run(
    body: VideoCamerasImportRunRequest, request: Request, path: str | None = Query(None)
) -> ExportJobStartedResponse:
    """Import a camera for each person and line them up by sound, as a job with a Cancel."""
    require_video_enabled()
    project_path = require_project(request, path)
    workspace = project_path.parent
    cameras = answered(
        lambda: [
            CameraToImport(
                label=row.label,
                follows_track_id=row.follows_track_id,
                source_paths=tuple(
                    resolve_input_paths(row.source_paths, workspace, field_name="source_paths")
                ),
            )
            for row in body.cameras
        ]
    )
    jobs: JobManager = request.app.state.jobs
    return job_started(
        lambda: jobs.start_video_import(
            project_path,
            {
                "cameras": cameras,
                "storage_mode": body.storage_mode,
                "lip_offset_ms": float(body.lip_offset_ms),
            },
        )
    )
