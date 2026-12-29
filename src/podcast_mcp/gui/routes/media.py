"""Host media upload into episode ``raw/`` (bytes only; mutations via document commands)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from filelock import Timeout
from starlette.concurrency import run_in_threadpool

from podcast_mcp.gui.response_schemas_host import (
    MediaUploadCancelResponse,
    MediaUploadResponse,
)
from podcast_mcp.gui.routes.deps import (
    coded_exception_error,
    coded_http_error,
    resolve_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    UploadChunkDone,
    UploadChunkPending,
    UploadChunkStaged,
    cancel_staged_batch,
    gui_media_chunk_max_bytes,
    gui_media_max_bytes,
    reserved_raw_paths,
    write_upload_chunk,
)
from podcast_mcp.util.body_limits import BodyTooLarge, payload_too_large_response, read_body_capped
from podcast_mcp.util.coded_error import GuardRefusal, guest_message_for_code
from podcast_mcp.util.workspace_admission import operation, project_ref
from podcast_mcp.util.write_failure import ProjectWriteFailedError

#: A file sent in one request is read into memory, unlike one sent in chunks.
_WHOLE_BODY_MAX = 512 * 1024 * 1024

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post("/api/media/upload", response_model=MediaUploadResponse)
async def upload_media(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
    filename: str = Query(..., description="Original filename (extension required)"),
    upload_id: str | None = Query(None),
    chunk_index: int = Query(0, ge=0),
    total_chunks: int = Query(1, ge=1),
    stage_only: bool = Query(False),
    batch_id: str | None = Query(None),
) -> UploadChunkDone | UploadChunkStaged | UploadChunkPending | JSONResponse:
    project_path = resolve_project(path, request)
    limit = gui_media_chunk_max_bytes()
    if total_chunks == 1:
        limit = min(gui_media_max_bytes(), _WHOLE_BODY_MAX)
    try:
        data = await read_body_capped(request, limit)
    except BodyTooLarge as exc:
        return payload_too_large_response(exc.limit)

    def _write_upload() -> UploadChunkDone | UploadChunkStaged | UploadChunkPending:
        ws = ProjectWorkspace.open(project_path)
        with operation(project_ref(ws.project)):
            try:
                return write_upload_chunk(
                    ws.project.workspace_path(),
                    filename=filename,
                    data=data,
                    upload_id=upload_id,
                    chunk_index=chunk_index,
                    total_chunks=total_chunks,
                    reserved=reserved_raw_paths(ws.project),
                    stage_only=stage_only,
                    batch_id=batch_id,
                )
            except ValueError as exc:
                raise coded_exception_error(400, exc, code="media_upload_invalid") from exc
            except (Timeout, GuardRefusal):
                raise
            except ProjectWriteFailedError as exc:
                raise coded_exception_error(exc.status, exc, code=exc.code) from exc
            except Exception as exc:
                logger.warning("media upload failed", exc_info=exc)
                raise coded_http_error(
                    400, guest_message_for_code("invalid_audio"), code="invalid_audio"
                ) from exc

    return await run_in_threadpool(_write_upload)


@router.delete("/api/media/upload/{batch_id}", response_model=MediaUploadCancelResponse)
def cancel_media_upload(
    batch_id: str,
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> MediaUploadCancelResponse:
    project_path = resolve_project(path, request)
    ws = ProjectWorkspace.open(project_path)
    with operation(project_ref(ws.project)):
        try:
            cancelled = cancel_staged_batch(ws.project.workspace_path(), batch_id)
        except ValueError as exc:
            raise coded_exception_error(400, exc, code="invalid_batch_id") from exc
        except (Timeout, GuardRefusal):
            raise
    return MediaUploadCancelResponse(cancelled=cancelled, batch_id=batch_id)
