"""The host's page writes the host's own camera into the project as it records (#6042).

Each segment is opened, grown and finished here (``services/record/video_host_files.py``). The
session need not be the open room, because the end of a take may come after End room.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict

from fastapi import APIRouter, Query, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from podcast_mcp.gui.response_schemas_record_video import (
    CallHealthRequest,
    CallHealthResponse,
    HostVideoFinishRequest,
    HostVideoGrownResponse,
    HostVideoOpenedResponse,
    HostVideoOpenRequest,
    HostVideoStatusResponse,
)
from podcast_mcp.gui.routes.deps import (
    NO_STORE,
    coded_exception_error,
    coded_http_error,
    resolve_project,
)
from podcast_mcp.gui.routes.record_video_upload import wake_video_landing
from podcast_mcp.project.io import resolve_project_path
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.record import (
    HostVideoFiles,
    LinkHealth,
    RecordUploadError,
    call_governor,
    grow_host_video,
    host_video_status,
    open_host_video,
)
from podcast_mcp.util.coded_error import CodedKeyError, CodedPermissionError
from podcast_mcp.util.video_gate import video_enabled
from podcast_mcp.util.workspace_admission import operation

router = APIRouter()

_VIDEO = "/api/record/sessions/{session_id}/host-video"
_SEGMENT = f"{_VIDEO}/{{take_index}}/{{segment_index}}"
_STATUS = {
    "record_session_not_found": 404,
    "record_consent_required": 403,
    "video_disabled": 403,
    "take_discarded": 409,
    "video_gap": 409,
    "video_upload_gone": 409,
    "video_segment_too_large": 413,
    "video_store_error": 503,
    "disk_full": 507,
}


@contextmanager
def _boundary(response: Response) -> Iterator[None]:
    response.headers.update(NO_STORE)
    try:
        if not video_enabled():
            raise CodedPermissionError("video is disabled", code="video_disabled")
        yield
    except (CodedPermissionError, CodedKeyError, RecordUploadError) as exc:
        error = coded_exception_error(_STATUS.get(exc.code, 400), exc, code=exc.code)
        error.headers = {**(error.headers or {}), **NO_STORE}
        raise error from exc


@router.post("/api/record/call-health", response_model=CallHealthResponse)
def post_call_health(
    request: Request,
    response: Response,
    body: CallHealthRequest,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> CallHealthResponse:
    """The host page's live call, which guest video gives way to during a take (#6521)."""
    workspace = resolve_project_path(resolve_project(path, request)).parent
    with _boundary(response):
        call_governor(workspace).report(
            [LinkHealth(link.id, link.delay_ms, link.lost, link.concealed) for link in body.links]
        )
    return CallHealthResponse()


@router.get(_VIDEO, response_model=HostVideoStatusResponse)
def get_host_video(
    request: Request,
    response: Response,
    session_id: str,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> HostVideoStatusResponse:
    ws = ProjectWorkspace.open(resolve_project(path, request))
    with _boundary(response):
        return HostVideoStatusResponse(**asdict(host_video_status(ws, session_id)))


@router.post(_VIDEO, response_model=HostVideoOpenedResponse)
def post_host_video(
    request: Request,
    response: Response,
    session_id: str,
    body: HostVideoOpenRequest,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> HostVideoOpenedResponse:
    ws = ProjectWorkspace.open(resolve_project(path, request))
    with _boundary(response):
        index = open_host_video(
            ws,
            session_id,
            body.take_index,
            start_sec=body.start_session_sec,
            rung_id=body.rung_id,
        )
    return HostVideoOpenedResponse(segment_index=index)


@router.put(_SEGMENT, response_model=HostVideoGrownResponse)
async def put_host_video(
    request: Request,
    response: Response,
    session_id: str,
    take_index: int,
    segment_index: int,
    path: str = Query(..., description="Path to episode.sharecut"),
    offset: int = Query(..., ge=0),
) -> HostVideoGrownResponse:
    project_file = resolve_project_path(resolve_project(path, request))
    try:
        data = await request.body()
    except ClientDisconnect as exc:
        raise coded_http_error(
            400, "The fragment did not arrive whole.", code="invalid_record_request"
        ) from exc

    def append() -> int:
        return grow_host_video(
            project_file, session_id, take_index, segment_index, offset=offset, data=data
        )

    with _boundary(response):
        return HostVideoGrownResponse(size=await run_in_threadpool(append))


@router.post(f"{_SEGMENT}/finish", response_model=HostVideoGrownResponse)
def post_host_video_finish(
    request: Request,
    response: Response,
    session_id: str,
    take_index: int,
    segment_index: int,
    body: HostVideoFinishRequest,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> HostVideoGrownResponse:
    workspace = resolve_project_path(resolve_project(path, request)).parent
    with _boundary(response), operation(workspace):
        HostVideoFiles(workspace).finish(
            session_id,
            take_index,
            segment_index,
            byte_length=body.byte_length,
        )
    wake_video_landing(request)
    return HostVideoGrownResponse(size=body.byte_length)
