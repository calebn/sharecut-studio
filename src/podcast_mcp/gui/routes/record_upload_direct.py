"""Direct-to-object-storage presign and commit routes for record uploads (#3710)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Header, Request, Response
from fastapi.responses import JSONResponse

from podcast_mcp.config.runtime import RuntimeConfigError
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
    finalize_record_upload_part_ack,
    record_upload_body_limit,
)
from podcast_mcp.gui.routes.share_common import (
    check_share_token,
    is_direct_loopback,
    rate_limit_record_link,
    rate_limit_record_person,
)
from podcast_mcp.models import record_artifacts_dir
from podcast_mcp.services.collaboration import SHARE_KIND_RECORD, share_public_origin
from podcast_mcp.services.media import (
    DownloadBusy,
    DownloadHashMismatch,
    DownloadObjectChanged,
    DownloadObjectRejected,
    DownloadPaused,
    DownloadRangeFailed,
    DownloadResult,
    ExpectedObject,
    cached_guest_put_cors,
    download_object_to_file,
)
from podcast_mcp.services.record import (
    DIRECT_UPLOAD_PRESIGN_TTL_S,
    RECORD_UPLOAD_MAX_PARTS,
    UPLOAD_KIND_ROOM_TONE,
    RecordUploadError,
    RecordUploadService,
    StreamedPartSpec,
    direct_upload_object_key,
    ingest_part_from_file,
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
    except (RuntimeError, RuntimeConfigError) as exc:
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
    rate_limit_record_link(token, "mutate")
    with guest_boundary(log, "record upload presign"):
        ws, session_id, pid, removal_cut = authorize_guest_record_upload(
            token=token,
            participant_id=x_record_participant,
            lease=x_record_lease,
            kind=body.kind,
            take_index=body.take_index,
        )
        rate_limit_record_person(token, pid, "mutate")
        parsed_kind = parse_upload_kind(body.kind)
        limit = record_upload_body_limit(parsed_kind)
        if body.byte_length < 1:
            raise RecordUploadError("invalid byte_length")
        if body.byte_length > limit:
            return payload_too_large_response(limit)
        if body.part_seq >= RECORD_UPLOAD_MAX_PARTS:
            raise RecordUploadError("part_seq exceeds max parts")
        if parsed_kind != UPLOAD_KIND_ROOM_TONE:
            RecordUploadService(ws.project).refuse_discarded(session_id, body.take_index)
        object_key = direct_upload_object_key(
            session_id,
            parsed_kind,
            pid,
            body.take_index,
            body.segment_index,
            body.part_seq,
            body.sha256,
        )
        only_relay_checks_cut = removal_cut() is not None
        if only_relay_checks_cut or is_direct_loopback(request):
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


def _delete_staged_quiet(client: ObjectStoreClient, object_key: str) -> None:
    try:
        client.delete_object(object_key)
    except Exception as exc:
        log.warning("direct upload cleanup delete failed (%s)", type(exc).__name__)


def _refuse_discarded(
    uploader: RecordUploadService,
    session_id: str,
    take_index: int,
    client: ObjectStoreClient,
    staged_path: str,
) -> None:
    try:
        uploader.refuse_discarded(session_id, take_index)
    except RecordUploadError:
        _delete_staged_quiet(client, staged_path)
        raise


def _cleanup_staging_files(staged_dest: Path) -> None:
    for candidate in (
        staged_dest,
        staged_dest.with_name(staged_dest.name + ".partial"),
        staged_dest.with_name(staged_dest.name + ".partial.lock"),
    ):
        with contextlib.suppress(OSError):
            candidate.unlink(missing_ok=True)


def _commit_streamed_part(
    *,
    client: ObjectStoreClient,
    staged_path: str,
    dest: Path,
    head_size: int,
    limit: int,
    uploader: RecordUploadService,
    spec: StreamedPartSpec,
    before_ingest: Callable[[], None],
) -> dict[str, Any]:
    acks: list[dict[str, Any]] = []

    def ack(result: DownloadResult) -> None:
        before_ingest()
        part_ack = ingest_part_from_file(
            uploader,
            spec,
            part_path=result.path,
            byte_length=result.size,
            consume_staged=True,
            digest_verified=True,
        )
        acks.append(dict(part_ack))

    try:
        download_object_to_file(
            client,
            staged_path,
            dest,
            expected=ExpectedObject(head_size, spec.digest, limit),
            ack=ack,
        )
        return acks[0]
    finally:
        _cleanup_staging_files(dest)


def _missing_object_error(exc: BaseException | None = None) -> Exception:
    err = coded_http_error(
        404,
        guest_message_for_code("record_upload_object_missing"),
        code="record_upload_object_missing",
    )
    if exc is not None:
        err.__cause__ = exc
    return err


async def _stream_and_commit(
    *,
    client: ObjectStoreClient,
    staged_path: str,
    dest: Path,
    head_size: int,
    limit: int,
    uploader: RecordUploadService,
    spec: StreamedPartSpec,
    before_ingest: Callable[[], None],
) -> dict[str, Any] | JSONResponse:
    try:
        return await asyncio.to_thread(
            _commit_streamed_part,
            client=client,
            staged_path=staged_path,
            dest=dest,
            head_size=head_size,
            limit=limit,
            uploader=uploader,
            spec=spec,
            before_ingest=before_ingest,
        )
    except DownloadPaused as exc:
        raise coded_http_error(507, guest_message_for_code("disk_full"), code="disk_full") from exc
    except DownloadHashMismatch as exc:
        raise RecordUploadError("sha256 mismatch") from exc
    except ObjectTooLargeError:
        await asyncio.to_thread(_delete_staged_quiet, client, staged_path)
        return payload_too_large_response(limit)
    except DownloadObjectRejected as exc:
        text = str(exc)
        if "no longer" in text:
            raise _missing_object_error(exc) from exc
        if "larger than" in text:
            await asyncio.to_thread(_delete_staged_quiet, client, staged_path)
            return payload_too_large_response(limit)
        raise coded_http_error(
            409,
            guest_message_for_code("record_upload_object_changed"),
            code="record_upload_object_changed",
        ) from exc
    except FileNotFoundError as exc:
        raise _missing_object_error(exc) from exc
    except DownloadObjectChanged as exc:
        raise coded_http_error(
            409,
            guest_message_for_code("record_upload_object_changed"),
            code="record_upload_object_changed",
        ) from exc
    except DownloadBusy as exc:
        raise coded_http_error(409, guest_message_for_code(exc.code), code=exc.code) from exc
    except DownloadRangeFailed as exc:
        raise coded_http_error(502, guest_message_for_code(exc.code), code=exc.code) from exc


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
    rate_limit_record_link(token, "mutate")
    with guest_boundary(log, "record upload commit"):
        ws, session_id, pid, before_ingest = authorize_guest_record_upload(
            token=token,
            participant_id=x_record_participant,
            lease=x_record_lease,
            kind=body.kind,
            take_index=body.take_index,
        )
        rate_limit_record_person(token, pid, "mutate")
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

        uploader = RecordUploadService(ws.project)

        def refuse_unwanted() -> None:
            if parsed_kind != UPLOAD_KIND_ROOM_TONE:
                _refuse_discarded(uploader, session_id, body.take_index, client, staged_path)
            if before_ingest() is not None:
                _delete_staged_quiet(client, staged_path)
                raise coded_http_error(
                    409,
                    guest_message_for_code("direct_upload_unavailable"),
                    code="direct_upload_unavailable",
                )

        await asyncio.to_thread(refuse_unwanted)
        limit = record_upload_body_limit(parsed_kind)
        head = await asyncio.to_thread(client.head_object, staged_path)
        if head is None:
            raise _missing_object_error()
        if head.size > limit:
            await asyncio.to_thread(_delete_staged_quiet, client, staged_path)
            return payload_too_large_response(limit)
        if not head.size and not body.final:
            raise RecordUploadError("empty part")

        input_device = parse_input_device(body.input_device)
        dest = (
            record_artifacts_dir(ws.project.workspace_dir)
            / "direct_staging"
            / f"{uuid.uuid4().hex}.stage"
        )
        spec = StreamedPartSpec(
            session_id=session_id,
            take_index=body.take_index,
            participant_id=pid,
            segment_index=body.segment_index,
            part_seq=body.part_seq,
            digest=body.sha256,
            file_sha256=body.file_sha256,
            final=body.final,
            expected_parts=body.expected_parts,
            join_offset_ms=body.join_offset_ms,
            kind=parsed_kind,
            clipping=body.clipping,
            clipping_truncated=body.clipping_truncated,
            input_device=input_device,
        )
        outcome = await _stream_and_commit(
            client=client,
            staged_path=staged_path,
            dest=dest,
            head_size=head.size,
            limit=limit,
            uploader=uploader,
            spec=spec,
            before_ingest=refuse_unwanted,
        )
        if isinstance(outcome, JSONResponse):
            return outcome

        return await finalize_record_upload_part_ack(
            uploader,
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
                input_device=input_device,
            ),
            ack=outcome,
        )
