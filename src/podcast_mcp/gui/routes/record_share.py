"""Public record-share routes — token-scoped, no review mix or host paths."""

from __future__ import annotations

import asyncio
import logging
import secrets
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request, Response, WebSocket
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from podcast_mcp.gui.response_schemas_ops import FeaturesManifestResponse
from podcast_mcp.gui.response_schemas_record import (
    RecordBootstrapResponse,
    RecordIceServersResponse,
    RecordUploadPartResponse,
    RecordUploadRevokedResponse,
    RecordUploadStatusResponse,
)
from podcast_mcp.gui.routes.guest_errors import guest_boundary, guest_ws_error
from podcast_mcp.gui.routes.guest_ws_common import (
    admit_guest_ws,
    guest_ws_reject,
    guest_ws_share_row,
)
from podcast_mcp.gui.routes.record_upload_http import (
    RecordExclusionResponse,
    RecordUploadQuery,
    UploadKindParam,
    authorize_guest_record_upload,
    ingest_record_upload_request,
    status_arrival,
)
from podcast_mcp.gui.routes.record_upload_http import (
    guest_upload_ctx as _guest_upload_ctx,
)
from podcast_mcp.gui.routes.record_upload_http import (
    require_guest_lease as _require_guest_lease,
)
from podcast_mcp.gui.routes.record_upload_http import (
    require_guest_or_removed_sender as _require_guest_or_removed_sender,
)
from podcast_mcp.gui.routes.record_upload_http import (
    require_recovery_participant as _require_recovery_participant,
)
from podcast_mcp.gui.routes.record_ws_guest import (
    GuestRecordSocket,
    RecordAdmission,
    RecordSocketPorts,
)
from podcast_mcp.gui.routes.share_common import (
    check_share_token,
    rate_limit_record_link,
    rate_limit_record_person,
    rate_limit_share,
    share_features_manifest,
)
from podcast_mcp.gui.routes.ws_quiescence import (
    WS_CLOSE_BUSY,
    WS_CLOSE_BUSY_REASON,
    WsQuiesceParticipant,
)
from podcast_mcp.services.app import (
    WorkspaceQuiescingError,
    assert_workspace_admitted,
)
from podcast_mcp.services.collaboration import (
    CAP_JOIN,
    CAP_MONITOR,
    CAP_RECOVER,
    SHARE_KIND_RECORD,
    RecordBootstrapPayload,
    RecordIceServersBundle,
    has_capability,
    lookup_share,
    open_share_workspace,
    record_bootstrap,
    record_ice_servers_for_share,
    share_id_of,
)
from podcast_mcp.services.record import (
    UPLOAD_KIND_ROOM_TONE,
    GuestRecordAttachment,
    RecordExclusionRequest,
    RecordRole,
    RecordSessionService,
    RecordUploadService,
    exclude_segment,
    parse_upload_kind,
)
from podcast_mcp.services.session_sync import get_hub
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError

router = APIRouter()
log = logging.getLogger(__name__)

RECORD_KEEPALIVE_S = 3.0


@router.get(
    "/api/rec/{token}/bootstrap",
    response_model=RecordBootstrapResponse,
    response_model_exclude_unset=True,
)
def get_record_bootstrap(token: str, response: Response) -> RecordBootstrapPayload:
    row = check_share_token(token, kind=SHARE_KIND_RECORD)
    rate_limit_share(token, "read")
    response.headers["Cache-Control"] = "no-store"
    with guest_boundary(log, "record bootstrap"):
        return record_bootstrap(row)


@router.get(
    "/api/rec/{token}/ice-servers",
    response_model=RecordIceServersResponse,
    response_model_exclude_unset=True,
)
def get_record_ice_servers(token: str, response: Response) -> RecordIceServersBundle:
    row = check_share_token(token, kind=SHARE_KIND_RECORD)
    rate_limit_share(token, "read")
    response.headers["Cache-Control"] = "no-store"
    with guest_boundary(log, "record ice servers"):
        return record_ice_servers_for_share(row)


@router.get("/api/rec/{token}/features", response_model=FeaturesManifestResponse)
def get_record_features(token: str, request: Request) -> dict[str, Any]:
    check_share_token(token, kind=SHARE_KIND_RECORD)
    rate_limit_share(token, "read")
    with guest_boundary(log, "record features"):
        return share_features_manifest(request)


def _record_still_valid(token: str) -> bool:
    try:
        row = lookup_share(token, kind=SHARE_KIND_RECORD)
    except (KeyError, FileNotFoundError):
        return False
    return has_capability(row.get("capabilities"), CAP_MONITOR)


def _parse_record_role(raw: object) -> RecordRole | None:
    text = str(raw or "guest")
    if text == "guest":
        return "guest"
    if text == "producer":
        return "producer"
    return None


async def _admit_record_socket(websocket: WebSocket, token: str) -> RecordAdmission | None:
    """Admit the guest, or reject the socket with its close code and return ``None``."""
    try:
        row = await guest_ws_share_row(websocket, token, kind=SHARE_KIND_RECORD)
        if row is None:
            return None
        if not has_capability(row.get("capabilities"), CAP_MONITOR):
            await guest_ws_reject(websocket, 4403, "monitor capability required")
            return None
        role = _parse_record_role(row.get("role"))
        if role is None:
            await guest_ws_reject(websocket, 4403, "invalid record role")
            return None
        session_id = str(row.get("session_id") or "")
        if not session_id:
            await guest_ws_reject(websocket, 4403, "record room missing")
            return None
        ws_raw = row.get("project_workspace")
        if ws_raw:
            assert_workspace_admitted(str(ws_raw))
        _row, ws_proj = await run_in_threadpool(open_share_workspace, token, kind=SHARE_KIND_RECORD)
        share_id = share_id_of(row)
        conn = await admit_guest_ws(
            websocket, token, share_id=share_id, log_label="record ws", record=True
        )
        if conn is None:
            return None
    except Exception as exc:
        failure = guest_ws_error(exc, logger=log, operation="record admission")
        await guest_ws_reject(websocket, failure.close_code, failure.close_reason)
        return None
    return RecordAdmission(row, ws_proj, share_id, role, session_id, conn)


@router.websocket("/api/rec/{token}/ws")
async def record_ws(
    websocket: WebSocket,
    token: str,
    client_id: str | None = Query(None),
    name: str | None = Query(None),
    observe: str | None = Query(None),
) -> None:
    admission = await _admit_record_socket(websocket, token)
    if admission is None:
        return
    ws_proj, share_id = admission.ws_proj, admission.share_id
    hub = get_hub()
    ws_path = ws_proj.project.workspace_path()
    connection_id = secrets.token_hex(8)
    attachment = GuestRecordAttachment(
        ws_proj.project,
        session_id=admission.session_id,
        share_id=share_id,
        role=admission.role,
        client_id=client_id or f"rec-{connection_id}",
        connection_id=connection_id,
        name=name,
        capabilities=list(admission.row.get("capabilities") or []),
        watching=observe == "1" and admission.role == "producer",
    )
    send_lock = asyncio.Lock()
    participant = WsQuiesceParticipant(
        participant_id=f"record-ws:{share_id}:{connection_id}",
        loop=asyncio.get_running_loop(),
        pre_drain_check=attachment.refuse_move_while_open,
        threadpool_runner=lambda fn, *a, **kw: run_in_threadpool(fn, *a, **kw),
    )
    try:
        participant.register(ws_path)
    except WorkspaceQuiescingError:
        admission.conn.release()
        await guest_ws_reject(websocket, WS_CLOSE_BUSY, WS_CLOSE_BUSY_REASON)
        return
    ports = RecordSocketPorts(
        session_service=RecordSessionService,
        share_valid=lambda: _record_still_valid(token),
        hub=hub,
        send_lock=send_lock,
        keepalive_s=RECORD_KEEPALIVE_S,
        log=log,
    )
    await GuestRecordSocket(
        websocket,
        participant,
        admission,
        attachment,
        token=token,
        connection_id=connection_id,
        ports=ports,
    ).serve()


@router.get(
    "/api/rec/{token}/upload",
    response_model=RecordUploadStatusResponse,
    response_model_exclude_unset=True,
)
def get_record_upload_status(
    token: str,
    response: Response,
    arrival: Annotated[int, Depends(status_arrival)],
    x_record_participant: str = Header(..., alias="X-Record-Participant"),
    x_record_lease: str | None = Header(None, alias="X-Record-Lease"),
) -> dict[str, Any]:
    row = check_share_token(token, kind=SHARE_KIND_RECORD)
    rate_limit_record_link(token, "read")
    with guest_boundary(log, "record upload"):
        uploader, session, session_id, share_id, ws = _guest_upload_ctx(token)
        caps = row.get("capabilities") if isinstance(row, dict) else None
        is_recovery = bool(
            caps is not None
            and has_capability(caps, CAP_RECOVER)
            and not has_capability(caps, CAP_JOIN)
        )
        if is_recovery:
            bound = row.get("participant_id") if isinstance(row, dict) else None
            pid = _require_recovery_participant(
                ws, session_id, None if bound is None else str(bound), x_record_participant
            )
            send = None
        else:
            pid, send = _require_guest_or_removed_sender(
                session, share_id, x_record_participant, x_record_lease
            )
        rate_limit_record_person(token, pid, "read")
        response.headers["Cache-Control"] = "no-store"
        # A recovery link may point at an older room. Never give it a new room's clock.
        stamp = None if is_recovery or send is not None else session.upload_clock_ns(arrival)
        status = dict(uploader.status(session_id=session_id, participant_id=pid))
        if stamp is not None:
            status["server_time_ns"] = stamp
        if send is not None:
            status["removed_send"] = {
                "expires_wall_ms": send.expires_wall_ms,
                "takes": [
                    {
                        "take_index": index,
                        "limit_ms": cut.end_ms,
                        "total_ms": cut.total_ms,
                        "cut_running": cut.cut_running,
                        "timing": send.timing[index],
                        "pauses": [pause._asdict() for pause in send.pauses[index]],
                    }
                    for index, cut in sorted(send.limits.items())
                ],
                "discarded_takes": sorted(send.discarded),
            }
        return status


@router.post(
    "/api/rec/{token}/upload",
    response_model=RecordUploadPartResponse,
    response_model_exclude_unset=True,
)
async def post_record_upload(
    request: Request,
    token: str,
    upload: Annotated[RecordUploadQuery, Depends()],
    x_record_participant: str = Header(..., alias="X-Record-Participant"),
    x_record_lease: str | None = Header(None, alias="X-Record-Lease"),
) -> dict[str, Any] | JSONResponse:
    check_share_token(token, kind=SHARE_KIND_RECORD)
    rate_limit_record_link(token, "mutate")
    with guest_boundary(log, "record upload"):
        ws, session_id, pid, before_ingest = authorize_guest_record_upload(
            token=token,
            participant_id=x_record_participant,
            lease=x_record_lease,
            kind=upload.kind,
            take_index=upload.take_index,
        )
        rate_limit_record_person(token, pid, "mutate")
        return await ingest_record_upload_request(
            request,
            RecordUploadService(ws.project),
            meta=upload.to_part_meta(
                session_id=session_id,
                participant_id=pid,
                workspace=ws,
                clip_scope=pid,
            ),
            before_ingest=before_ingest,
        )


@router.post("/api/rec/{token}/upload/exclude", response_model=RecordExclusionResponse)
def post_record_exclusion(
    token: str,
    body: RecordExclusionRequest,
    x_record_participant: str = Header(..., alias="X-Record-Participant"),
    x_record_lease: str | None = Header(None, alias="X-Record-Lease"),
) -> RecordExclusionResponse:
    check_share_token(token, kind=SHARE_KIND_RECORD)
    rate_limit_record_link(token, "mutate")
    with guest_boundary(log, "record exclusion"):
        ws, session_id, pid, recheck = authorize_guest_record_upload(
            token=token,
            participant_id=x_record_participant,
            lease=x_record_lease,
            kind="keeper",
            take_index=body.take_index,
        )
        rate_limit_record_person(token, pid, "mutate")
        exclude_segment(ws.project, session_id, pid, body, recheck=recheck)
        return RecordExclusionResponse(excluded=True)


@router.delete("/api/rec/{token}/upload", response_model=RecordUploadRevokedResponse)
def delete_record_upload(
    token: str,
    kind: UploadKindParam = None,
    x_record_participant: str = Header(..., alias="X-Record-Participant"),
    x_record_lease: str = Header(..., alias="X-Record-Lease"),
) -> dict[str, Any]:
    row = check_share_token(token, kind=SHARE_KIND_RECORD)
    rate_limit_record_link(token, "mutate")
    with guest_boundary(log, "record upload"):
        if isinstance(row, dict) and not has_capability(row.get("capabilities"), CAP_JOIN):
            raise CodedPermissionError("join capability required", code="record_join_required")
        uploader, session, session_id, share_id, _ws = _guest_upload_ctx(token)
        pid = _require_guest_lease(session, share_id, x_record_participant, x_record_lease)
        rate_limit_record_person(token, pid, "mutate")
        parsed = parse_upload_kind(kind)
        if parsed != UPLOAD_KIND_ROOM_TONE:
            raise CodedValueError("only room_tone can be revoked", code="record_upload_refused")
        uploader.revoke_room_tone(session_id, pid)
        return {"revoked": True, "kind": UPLOAD_KIND_ROOM_TONE}
