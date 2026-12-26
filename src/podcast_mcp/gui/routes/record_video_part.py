"""The host's page puts a part of a guest's video into its own Studio (#6041).

The page got the part from the guest's page over a data channel. The guest's ticket says which
part of which upload it is, so this route takes no ids of its own.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, Header, Query, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from podcast_mcp.gui.response_schemas_record_video import VideoPartStoredResponse
from podcast_mcp.gui.routes.bundle_files import declared_length
from podcast_mcp.gui.routes.deps import (
    NO_STORE,
    coded_exception_error,
    coded_http_error,
    resolve_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.record import PeerPartWrite, RecordUploadError, open_peer_part
from podcast_mcp.util.body_limits import RECORD_VIDEO_PART_PATH

router = APIRouter()

_STATUS = {
    "video_ticket_invalid": 400,
    "take_discarded": 409,
    "video_upload_gone": 409,
    "disk_full": 507,
    "video_store_error": 503,
}


@contextmanager
def _part_boundary() -> Iterator[None]:
    try:
        yield
    except RecordUploadError as exc:
        status = _STATUS.get(exc.code, 400)
        error = coded_exception_error(status, exc, code=exc.code)
        retry = {"Retry-After": "15"} if status == 503 else {}
        error.headers = {**(error.headers or {}), **NO_STORE, **retry}
        raise error from exc
    except ClientDisconnect as exc:
        # The page left the part, as when its guest did: nobody reads this answer.
        raise coded_http_error(
            400, "The part did not arrive whole.", code="video_ticket_invalid", headers=NO_STORE
        ) from exc


@router.put(RECORD_VIDEO_PART_PATH, response_model=VideoPartStoredResponse)
async def put_record_video_part(
    request: Request,
    response: Response,
    path: str = Query(..., description="Path to episode.sharecut"),
    x_record_video_ticket: str = Header("", alias="X-Record-Video-Ticket"),
) -> VideoPartStoredResponse:
    response.headers.update(NO_STORE)
    project_path = resolve_project(path, request)

    def begin() -> PeerPartWrite:
        return open_peer_part(
            ProjectWorkspace.open(project_path),
            x_record_video_ticket,
            body_bytes=declared_length(request),
        )

    with _part_boundary(), await run_in_threadpool(begin) as part:
        async for chunk in request.stream():
            await run_in_threadpool(part.write, chunk)
        await run_in_threadpool(part.finish)
    return VideoPartStoredResponse(stored=True)
