"""Direct-to-object-storage presign and commit routes for record uploads (#3710)."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastapi import APIRouter, Header, Request, Response
from fastapi.responses import JSONResponse

from podcast_mcp.gui.response_schemas_record import (
    RecordUploadCommitRequest,
    RecordUploadPartResponse,
    RecordUploadPresignRequest,
    RecordUploadPresignResponse,
)
from podcast_mcp.gui.routes.deps import coded_http_error
from podcast_mcp.gui.routes.guest_errors import guest_boundary
from podcast_mcp.gui.routes.record_upload_http import (
    RecordUploadPartMeta,
    authorize_guest_record_upload,
    complete_record_upload_part,
    record_upload_body_limit,
)
from podcast_mcp.gui.routes.share_common import (
    check_share_token,
    is_direct_loopback,
    rate_limit_share,
)
from podcast_mcp.services.collaboration import SHARE_KIND_RECORD, share_public_origin
from podcast_mcp.services.media import cached_guest_put_cors
from podcast_mcp.services.record import (
    DIRECT_UPLOAD_PRESIGN_TTL_S,
    RECORD_UPLOAD_MAX_PARTS,
    RecordUploadError,
    RecordUploadService,
    direct_upload_object_key,
    parse_input_device,
    parse_upload_kind,
    verify_direct_upload_key,
)
from podcast_mcp.util.body_limits import payload_too_large_response
from podcast_mcp.util.coded_error import guest_message_for_code
from podcast_mcp.util.object_store import (
    ObjectStoreClient,
    ObjectTooLargeError,
    resolve_object_store_client,
)

router = APIRouter()
log = logging.getLogger(__name__)


def _resolve_store_client() -> ObjectStoreClient | None:
    try:
        return resolve_object_store_client(None)
    except RuntimeError as exc:
        log.warning("object store client unavailable (%s)", type(exc).__name__)
        return None


@router.post(
    "/api/rec/{token}/upload/presign",
    response_model=RecordUploadPresignResponse,
    response_model_exclude_unset=True,
)
async def post_record_upload_presign(
    request: Request,
    response: Response,
    token: str,
    body: RecordUploadPresignRequest,
    x_record_participant: str = Header(..., alias="X-Record-Participant"),
    x_record_lease: str | None = Header(None, alias="X-Record-Lease"),
) -> RecordUploadPresignResponse | JSONResponse:
    response.headers["Cache-Control"] = "no-store"
    check_share_token(token, kind=SHARE_KIND_RECORD)
    rate_limit_share(token, "mutate")
    with guest_boundary(log, "record upload presign"):
        _ws, session_id, pid, _before_ingest = authorize_guest_record_upload(
            token=token,
            participant_id=x_record_participant,
            lease=x_record_lease,
            kind=body.kind,
            take_index=body.take_index,
        )
        parsed_kind = parse_upload_kind(body.kind)
        limit = record_upload_body_limit(parsed_kind)
        if body.byte_length < 1:
            raise RecordUploadError("invalid byte_length")
        if body.byte_length > limit:
            return payload_too_large_response(limit)
        if body.part_seq >= RECORD_UPLOAD_MAX_PARTS:
            raise RecordUploadError("part_seq exceeds max parts")
        object_key = direct_upload_object_key(
            session_id,
            parsed_kind,
            pid,
            body.take_index,
            body.segment_index,
            body.part_seq,
            body.sha256,
        )
        if is_direct_loopback(request):
            return RecordUploadPresignResponse(mode="relay")
        client = _resolve_store_client()
        if client is None:
            return RecordUploadPresignResponse(mode="relay")
        try:
            url = await asyncio.to_thread(
                client.presigned_put_url,
                object_key,
                expires_in=DIRECT_UPLOAD_PRESIGN_TTL_S,
                content_type="application/octet-stream",
                content_length=body.byte_length,
            )
        except Exception as exc:
            log.warning(
                "presigned PUT URL generation failed (%s); falling back to relay",
                type(exc).__name__,
            )
            return RecordUploadPresignResponse(mode="relay")
        origin = share_public_origin(str(request.base_url))
        cors_status = await asyncio.to_thread(cached_guest_put_cors, url, origin)
        if cors_status != "ok":
            return RecordUploadPresignResponse(mode="relay")
        expires_at_ms = int((time.time() + DIRECT_UPLOAD_PRESIGN_TTL_S) * 1000)
        return RecordUploadPresignResponse(
            mode="direct",
            url=url,
            headers={"Content-Type": "application/octet-stream"},
            object_key=object_key,
            expires_at_ms=expires_at_ms,
        )


@router.post(
    "/api/rec/{token}/upload/commit",
    response_model=RecordUploadPartResponse,
    response_model_exclude_unset=True,
)
async def post_record_upload_commit(
    token: str,
    body: RecordUploadCommitRequest,
    x_record_participant: str = Header(..., alias="X-Record-Participant"),
    x_record_lease: str | None = Header(None, alias="X-Record-Lease"),
) -> dict[str, Any] | JSONResponse:
    check_share_token(token, kind=SHARE_KIND_RECORD)
    rate_limit_share(token, "mutate")
    with guest_boundary(log, "record upload commit"):
        ws, session_id, pid, before_ingest = authorize_guest_record_upload(
            token=token,
            participant_id=x_record_participant,
            lease=x_record_lease,
            kind=body.kind,
            take_index=body.take_index,
        )
        parsed_kind = parse_upload_kind(body.kind)
        if not verify_direct_upload_key(
            body.object_key,
            session_id=session_id,
            kind=parsed_kind,
            participant_id=pid,
            take_index=body.take_index,
            segment_index=body.segment_index,
            part_seq=body.part_seq,
            sha256=body.sha256,
        ):
            raise RecordUploadError("invalid direct upload object key")
        client = _resolve_store_client()
        if client is None:
            raise coded_http_error(
                409,
                guest_message_for_code("direct_upload_unavailable"),
                code="direct_upload_unavailable",
            )
        staged_path = body.object_key
        limit = record_upload_body_limit(parsed_kind)
        size = await asyncio.to_thread(client.head_object_size, staged_path)
        if size is None:
            raise coded_http_error(
                404,
                guest_message_for_code("record_upload_object_missing"),
                code="record_upload_object_missing",
            )
        try:
            if size > limit:
                return payload_too_large_response(limit)
            try:
                data = await asyncio.to_thread(
                    client.download_bytes,
                    staged_path,
                    max_bytes=limit,
                )
            except ObjectTooLargeError:
                return payload_too_large_response(limit)
            except FileNotFoundError as exc:
                raise coded_http_error(
                    404,
                    guest_message_for_code("record_upload_object_missing"),
                    code="record_upload_object_missing",
                ) from exc
            before_ingest()
            return await complete_record_upload_part(
                RecordUploadService(ws.project),
                meta=RecordUploadPartMeta(
                    session_id=session_id,
                    participant_id=pid,
                    take_index=body.take_index,
                    segment_index=body.segment_index,
                    part_seq=body.part_seq,
                    sha256=body.sha256,
                    file_sha256=body.file_sha256,
                    final=body.final,
                    expected_parts=body.expected_parts,
                    join_offset_ms=body.join_offset_ms,
                    workspace=ws,
                    clip_scope=pid,
                    kind=parsed_kind,
                    clipping=body.clipping,
                    clipping_truncated=body.clipping_truncated,
                    input_device=parse_input_device(body.input_device),
                ),
                data=data,
            )
        finally:
            try:
                await asyncio.to_thread(client.delete_object, staged_path)
            except Exception as exc:
                log.warning(
                    "direct upload cleanup delete failed (%s)",
                    type(exc).__name__,
                )
