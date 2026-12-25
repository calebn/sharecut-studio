"""Host-only routes that choose the picture or video of an overlay and keep it with the show."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from podcast_mcp.gui.host_file_dialog import HostPickResult, pick_files
from podcast_mcp.gui.response_schemas_host import (
    ProjectPickCancelledResponse,
    ProjectPickUnavailableResponse,
)
from podcast_mcp.gui.routes._video_ingest_common import (
    answered,
    require_project,
    require_video_enabled,
    resolve_input_path,
)
from podcast_mcp.gui.routes.deps import host_pick, is_loopback_peer
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    OverlayMediaKind,
    keep_overlay_file,
    overlay_file_types,
    read_overlay_file,
)

router = APIRouter()

_TITLES: dict[OverlayMediaKind | None, tuple[str, str]] = {
    None: ("Choose a picture or video", "Pictures and videos"),
    "still": ("Choose a picture", "Pictures"),
    "broll": ("Choose a video", "Videos"),
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OverlayPickRequest(_Strict):
    #: Only files for this kind of overlay, or for both without one.
    kind: OverlayMediaKind | None = None


class OverlayPickSelectedResponse(BaseModel):
    """The chosen file, which nothing has copied yet."""

    path: str
    kind: OverlayMediaKind
    #: A picture has none.
    duration_sec: float | None


OverlayPickResponse = (
    OverlayPickSelectedResponse | ProjectPickCancelledResponse | ProjectPickUnavailableResponse
)


class OverlayFileRequest(_Strict):
    file: StrictStr = Field(..., min_length=1)
    kind: OverlayMediaKind


class OverlayFileResponse(BaseModel):
    """What ``AddOverlay`` and ``UpdateOverlay`` take as ``ref`` and ``media_path``."""

    model_config = ConfigDict(from_attributes=True)

    ref: str
    media_path: str
    kind: OverlayMediaKind


@router.post(
    "/api/video/overlays/pick",
    response_model=OverlayPickResponse,
    response_model_exclude_unset=True,
)
def video_overlays_pick(body: OverlayPickRequest, request: Request) -> dict[str, object]:
    """Ask for the picture or video of an overlay in this computer's own dialog."""
    require_video_enabled()
    title, named = _TITLES[body.kind]

    def chosen(result: HostPickResult) -> dict[str, object]:
        file = answered(lambda: read_overlay_file(Path(result.paths[0]), body.kind))
        return {"path": str(file.path), "kind": file.kind, "duration_sec": file.duration_sec}

    return host_pick(
        request,
        lambda: pick_files(
            title, kind=named, extensions=overlay_file_types(body.kind), several=False
        ),
        chosen,
    )


@router.post("/api/video/overlays/files", response_model=OverlayFileResponse)
def video_overlays_file(
    body: OverlayFileRequest, request: Request, path: str | None = Query(None)
) -> OverlayFileResponse:
    """Keep the file of an overlay in the project folder, and name it as an overlay takes it."""
    require_video_enabled()
    project_path = require_project(request, path)
    kept = answered(
        lambda: keep_overlay_file(
            ProjectWorkspace.open(project_path),
            resolve_input_path(body.file, project_path.parent, field_name="file"),
            body.kind,
            anywhere=is_loopback_peer(request),
        )
    )
    return OverlayFileResponse.model_validate(kept)
