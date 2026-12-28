"""Host-only routes that choose the picture or video of an overlay and keep it with the show."""

from __future__ import annotations

from dataclasses import dataclass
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
from podcast_mcp.gui.routes.deps import coded_http_error, host_pick, is_loopback_peer
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    OverlayMediaKind,
    keep_overlay_file,
    overlay_file_types,
    read_overlay_file,
)
from podcast_mcp.util.progress import CancelledProgress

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
    #: Whether it is a video whose sound b-roll can play too.
    has_sound: bool


OverlayPickResponse = (
    OverlayPickSelectedResponse | ProjectPickCancelledResponse | ProjectPickUnavailableResponse
)


class OverlayFileRequest(_Strict):
    file: StrictStr = Field(..., min_length=1)
    kind: OverlayMediaKind
    #: Make the sound of a video ready too, for b-roll that plays it.
    sound: bool = False
    #: The sender's own name for this copy, to ask how far it is or to end it.
    copy_id: str | None = Field(None, pattern=r"^[A-Za-z0-9-]{8,64}$")


class OverlayFileResponse(BaseModel):
    """What ``AddOverlay`` and ``UpdateOverlay`` take as ``ref`` and ``media_path``."""

    model_config = ConfigDict(from_attributes=True)

    ref: str
    media_path: str
    kind: OverlayMediaKind
    #: What to tell about the sound: which of several it is, or what is missing of it.
    note: str | None = None


class OverlayCopyResponse(BaseModel):
    """How far a copy is. The total is 0 until the file is known."""

    model_config = ConfigDict(from_attributes=True)

    read_bytes: int
    total_bytes: int


@dataclass
class OverlayCopy:
    """A file on its way into a show. Not a job: those wait for a video export to end."""

    read_bytes: int = 0
    total_bytes: int = 0
    cancelled: bool = False

    def on_bytes(self, read: int, total: int) -> None:
        self.read_bytes, self.total_bytes = read, total
        if self.cancelled:
            raise CancelledProgress


def _running(request: Request) -> dict[str, OverlayCopy]:
    copies: dict[str, OverlayCopy] = request.app.state.overlay_copies
    return copies


def _copy_named(request: Request, copy_id: str) -> OverlayCopy:
    copy = _running(request).get(copy_id)
    if copy is None:
        raise coded_http_error(404, "That copy has ended.", code="overlay_copy_ended")
    return copy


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
        return {
            "path": str(file.path),
            "kind": file.kind,
            "duration_sec": file.duration_sec,
            "has_sound": file.has_sound,
        }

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
    copy = OverlayCopy()
    if body.copy_id is not None:
        _running(request)[body.copy_id] = copy
    try:
        kept = answered(
            lambda: keep_overlay_file(
                ProjectWorkspace.open(project_path),
                resolve_input_path(body.file, project_path.parent, field_name="file"),
                body.kind,
                anywhere=is_loopback_peer(request),
                sound=body.sound,
                on_bytes=copy.on_bytes,
            )
        )
    except CancelledProgress as exc:
        raise coded_http_error(
            409, "Copying the file was cancelled.", code="overlay_copy_cancelled"
        ) from exc
    finally:
        if body.copy_id is not None:
            _running(request).pop(body.copy_id, None)
    return OverlayFileResponse.model_validate(kept)


@router.get("/api/video/overlays/files/{copy_id}", response_model=OverlayCopyResponse)
def video_overlays_copy(copy_id: str, request: Request) -> OverlayCopyResponse:
    """How far the copy is that its sender named *copy_id*."""
    require_video_enabled()
    return OverlayCopyResponse.model_validate(_copy_named(request, copy_id))


@router.delete("/api/video/overlays/files/{copy_id}", response_model=OverlayCopyResponse)
def video_overlays_copy_cancel(copy_id: str, request: Request) -> OverlayCopyResponse:
    """End the copy that its sender named *copy_id*, which leaves nothing in the project."""
    require_video_enabled()
    copy = _copy_named(request, copy_id)
    copy.cancelled = True
    return OverlayCopyResponse.model_validate(copy)
