"""Public record-share routes — token-scoped, no review mix or host paths."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
from typing import Any

from anyio import CancelScope
from fastapi import APIRouter, Header, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocketState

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
    GuestWsGuard,
    admit_guest_ws,
    guest_ws_reject,
    guest_ws_share_row,
)
from podcast_mcp.gui.routes.record_upload_http import (
    ClippingParam,
    ClippingTruncatedParam,
    RecordUploadPartMeta,
    UploadKindParam,
    authorize_guest_record_upload,
    ingest_record_upload_request,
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
from podcast_mcp.gui.routes.share_common import (
    check_share_token,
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
    IceServersBundle,
    RecordBootstrapPayload,
    has_capability,
    lookup_share,
    open_share_workspace,
    record_bootstrap,
    record_ice_servers_for_share,
    share_id_of,
)
from podcast_mcp.services.record import (
    CLIENT_VISIBLE_AUTHZ_CODES,
    UPLOAD_KIND_ROOM_TONE,
    GuestRecordAttachment,
    LeaseInUseError,
    RecordAuthzError,
    RecordRole,
    RecordSessionService,
    RecordUploadService,
    RoomFullError,
    live_request_id,
    parse_upload_kind,
    record_hub_key,
)
from podcast_mcp.services.remote_mcp import get_host_limiters, host_rate_limit_enabled
from podcast_mcp.services.session_sync import get_hub
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError
from podcast_mcp.util.rate_limit import Spend, allow_all
from podcast_mcp.util.ws_limits import (
    GUEST_FRAME_MAX_BYTES,
    RECORD_GUEST_FRAME_MAX_BYTES,
    RECORD_LIVE_FRAME_MAX_BYTES,
    RECORD_SIGNAL_FRAME_MAX_BYTES,
)

router = APIRouter()
log = logging.getLogger(__name__)

_INVITE_CLOSED_FRAME = {"plane": "record", "type": "Error", "code": "invite_closed"}
_REMOVED_FRAME = {"plane": "record", "type": "Error", "code": "participant_removed"}
_KEEPALIVE_FRAME = {"plane": "record", "type": "Keepalive"}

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
def get_record_ice_servers(token: str, response: Response) -> IceServersBundle:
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


#: A guest page closes with this code when the person chose Leave: no reconnect hold.
RECORD_LEFT_CLOSE_CODE = 4100
#: Commands that carry a WebRTC description, with their own frame limit; every other guest
#: frame keeps the plain guest limit. A media server description carries every track the
#: person sends and receives, so ``Live`` takes the most.
_FRAME_MAX_BYTES: dict[str, int] = {
    "Signal": RECORD_SIGNAL_FRAME_MAX_BYTES,
    "Live": RECORD_LIVE_FRAME_MAX_BYTES,
}
#: Those commands also share the signaling rate limit.
_SDP_COMMANDS = frozenset(_FRAME_MAX_BYTES)


def _parse_record_role(raw: object) -> RecordRole | None:
    text = str(raw or "guest")
    if text == "guest":
        return "guest"
    if text == "producer":
        return "producer"
    return None


def _guest_frame(text: str, *, joined: bool = True) -> tuple[Any, int]:
    """The parsed frame and its size in UTF-8 bytes. ``ValueError`` when it is malformed or over
    the limit for its kind: only a joined socket's ``Record`` frame's ``Signal`` or ``Live`` may
    pass the plain guest limit. Before Join every frame is refused unparsed past that limit, as
    nothing but a Join is taken then."""
    most = RECORD_GUEST_FRAME_MAX_BYTES if joined else GUEST_FRAME_MAX_BYTES
    if len(text) > most:  # every character is at least a byte
        raise ValueError("frame too large")
    size = len(text) if text.isascii() else len(text.encode("utf-8"))
    if size > most:
        raise ValueError("frame too large")
    try:
        msg = json.loads(text)
    except RecursionError as exc:
        raise ValueError("frame nested too deeply") from exc
    limit = GUEST_FRAME_MAX_BYTES
    if isinstance(msg, dict) and msg.get("type") == "Record":
        command_type = msg.get("command_type")
        if isinstance(command_type, str):
            limit = _FRAME_MAX_BYTES.get(command_type, GUEST_FRAME_MAX_BYTES)
    if size > limit:
        raise ValueError("frame too large")
    return msg, size


def _refusal(code: str, msg: object, **detail: object) -> dict[str, Any]:
    """An ``Error`` frame. A ``Live`` request's also names the command and its ``request_id``,
    so the browser fails that request at once instead of waiting out its timeout."""
    frame: dict[str, Any] = {"plane": "record", "type": "Error", "code": code, **detail}
    if isinstance(msg, dict) and msg.get("command_type") == "Live":
        request_id = live_request_id(msg.get("payload"))
        if request_id is not None:
            frame.update(command_type="Live", request_id=request_id)
    return frame


def _rate_spends(
    command_type: str, token: str, conn_key: str, person: str | None, frame_bytes: int
) -> list[Spend]:
    """Every bucket a guest command needs, all spent or none: its connection's and its link's
    message buckets, and for a ``Live`` frame its person's byte budget, shared by all their
    sockets. A socket that has not joined spends no byte budget: its frame is refused unrun.
    (Every record socket holds ``monitor``, which live media needs.)"""
    lim = get_host_limiters()
    if command_type not in _SDP_COMMANDS:
        return [Spend(lim.guest_ws_record, conn_key), Spend(lim.guest_ws_record_token, token)]
    spends = [
        Spend(lim.guest_ws_record_signal, conn_key),
        Spend(lim.guest_ws_record_signal_token, token),
    ]
    if command_type == "Live" and person is not None:
        spends.append(Spend(lim.guest_ws_record_live_bytes, f"{token}:{person}", frame_bytes))
    return spends


async def _keepalive(guard: GuestWsGuard, send_lock: asyncio.Lock) -> None:
    while not guard.closed:
        await asyncio.sleep(RECORD_KEEPALIVE_S)
        async with send_lock:
            if not guard.sending:
                await guard.send_json(_KEEPALIVE_FRAME)


@router.websocket("/api/rec/{token}/ws")
async def record_ws(
    websocket: WebSocket,
    token: str,
    client_id: str | None = Query(None),
    name: str | None = Query(None),
    observe: str | None = Query(None),
) -> None:
    try:
        row = await guest_ws_share_row(websocket, token, kind=SHARE_KIND_RECORD)
        if row is None:
            return
        if not has_capability(row.get("capabilities"), CAP_MONITOR):
            await guest_ws_reject(websocket, 4403, "monitor capability required")
            return
        role = _parse_record_role(row.get("role"))
        if role is None:
            await guest_ws_reject(websocket, 4403, "invalid record role")
            return
        session_id = str(row.get("session_id") or "")
        if not session_id:
            await guest_ws_reject(websocket, 4403, "record room missing")
            return
        ws_raw = row.get("project_workspace")
        if ws_raw:
            assert_workspace_admitted(str(ws_raw))
        _row, ws_proj = await run_in_threadpool(open_share_workspace, token, kind=SHARE_KIND_RECORD)
        share_id = share_id_of(row)
        conn = await admit_guest_ws(websocket, token, share_id=share_id, log_label="record ws")
        if conn is None:
            return
    except Exception as exc:
        failure = guest_ws_error(exc, logger=log, operation="record admission")
        await guest_ws_reject(websocket, failure.close_code, failure.close_reason)
        return

    caps = list(row.get("capabilities") or [])
    hub = get_hub()
    ws_path = ws_proj.project.workspace_path()
    hub_key = record_hub_key(ws_proj.project)
    connection_id = secrets.token_hex(8)
    attachment = GuestRecordAttachment(
        ws_proj.project,
        session_id=session_id,
        share_id=share_id,
        role=role,
        client_id=client_id or f"rec-{connection_id}",
        connection_id=connection_id,
        name=name,
        capabilities=caps,
        watching=observe == "1" and role == "producer",
    )
    left = False
    send_lock = asyncio.Lock()
    q = None
    guard = None
    loop = asyncio.get_running_loop()

    participant = WsQuiesceParticipant(
        participant_id=f"record-ws:{share_id}:{connection_id}",
        loop=loop,
        pre_drain_check=attachment.refuse_move_while_open,
        threadpool_runner=lambda fn, *a, **kw: run_in_threadpool(fn, *a, **kw),
    )
    try:
        participant.register(ws_path)
    except WorkspaceQuiescingError:
        conn.release()
        await guest_ws_reject(websocket, WS_CLOSE_BUSY, WS_CLOSE_BUSY_REASON)
        return

    def _connection_valid() -> bool:
        return attachment.connection_valid(lambda: _record_still_valid(token))

    def _closing_frame() -> dict[str, Any] | None:
        if attachment.was_removed():
            return dict(_REMOVED_FRAME)
        refused = attachment.refused_by_closed_invite(lambda: _record_still_valid(token))
        return dict(_INVITE_CLOSED_FRAME) if refused else None

    try:
        attachment.record = await participant.run_in_threadpool(
            RecordSessionService, ws_proj.project, session_id=session_id
        )
        guard = await conn.start(
            _connection_valid,
            send_gate=attachment.participant_runtime_valid,
            invalid_frame=_closing_frame,
        )
        # No cross-process lease (#695): only this GUI process writes record state (WebRTC
        # signaling); `podcast record land` writes the session journal, which the session
        # and daw sockets' watcher already follows.
        q = hub.subscribe(hub_key, loop)
        if attachment.watching:
            refused = await attachment.watch(participant.run_in_threadpool)
            if refused is not None:
                if refused == "room_ended":
                    await guard.close(4403, "record room ended")
                elif refused == "invite_closed":
                    await guard.send_json(dict(_INVITE_CLOSED_FRAME))
                    await guard.close(4403, "invite closed")
                else:
                    await guard.close(4429, "too many looking in")
                return

        async def _pump() -> None:
            assert q is not None and guard is not None
            try:
                while True:
                    event = await q.get()
                    # One hold of the send lock covers every check and the send. A Join holds
                    # it from start to answer, so once it is ours `attachment.joined` is settled.
                    async with send_lock:
                        if await attachment.look_invite_closed(participant.run_in_threadpool):
                            # The invite closed: a look gets what a Join gets, and never a
                            # frame that shows the room after the closure.
                            await guard.send_json(dict(_INVITE_CLOSED_FRAME))
                            await guard.close(4403, "invite closed")
                            return
                        if (
                            not await guard.share_ok_on_frame()
                            or not attachment.participant_runtime_valid()
                        ):
                            await guard.close_invalid("participant removed or share revoked")
                            return
                        if attachment.from_other_room(event):
                            # A remint swaps the room under an open socket: never relay the
                            # new one.
                            await guard.close(4403, "record room ended")
                            return
                        view = attachment.view_of(event)
                        if view is None:
                            continue
                        await guard.send_json(view)
                    if guard.closed:
                        return
            except (asyncio.CancelledError, WorkspaceQuiescingError):
                return
            except Exception:
                log.exception("record pump failed share=%s", share_id)
                with contextlib.suppress(Exception):
                    await guard.close(1011, "record pump failed")
                raise

        conn.spawn(_pump())
        conn.spawn(_keepalive(guard, send_lock))

        while not guard.closed and not participant.is_draining and participant.is_admitting():
            try:
                text = await participant.receive(websocket.receive_text)
            except WebSocketDisconnect as exc:
                left = exc.code == RECORD_LEFT_CLOSE_CODE
                break
            except RuntimeError:
                if guard.closed or participant.is_draining:
                    break
                raise
            if (
                text is None
                or guard.closed
                or participant.is_draining
                or not participant.is_admitting()
            ):
                break
            if not await guard.share_ok_on_frame() or not attachment.participant_runtime_valid():
                await guard.close_invalid("participant removed or share revoked")
                break
            try:
                msg, frame_bytes = _guest_frame(text, joined=attachment.joined)
            except ValueError:
                if guard.note_malformed():
                    await guard.close(4400, "too many malformed frames")
                    break
                continue
            if not isinstance(msg, dict) or msg.get("type") != "Record":
                await guard.send_json({"plane": "record", "type": "Error", "code": "join_first"})
                continue
            command_type = str(msg.get("command_type") or "")
            raw_payload = msg.get("payload")
            payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
            if (
                host_rate_limit_enabled()
                and command_type not in ("Heartbeat", "HeadphonesAck")
                and not allow_all(
                    _rate_spends(
                        command_type,
                        token,
                        f"{token}:{connection_id}",
                        attachment.participant_id,
                        frame_bytes,
                    )
                ).allowed
            ):
                await guard.send_json(_refusal("rate_limited", msg))
                continue
            try:
                try:
                    client_seq = int(msg.get("client_seq") or 1)
                except (ValueError, TypeError, OverflowError) as exc:
                    raise CodedValueError(
                        "invalid client sequence", code="invalid_record_request"
                    ) from exc
                if not attachment.joined:
                    if command_type != "Join":
                        await guard.send_json(_refusal("join_first", msg))
                        continue
                    # The pump filters by who this socket is, so it waits out the Join:
                    # nothing else goes out between the Join and the Snapshot that follows.
                    async with send_lock:
                        try:
                            echo, snap = await attachment.join(
                                participant.run_in_threadpool, payload, client_seq
                            )
                        except WorkspaceQuiescingError:
                            break
                        except Exception:
                            if await attachment.look_dropped():
                                # A refused Join could not put the count back: never leave
                                # an uncounted looker.
                                await guard.close(4403, "record room ended")
                            raise
                        snap_out = attachment.seat(echo, snap)
                        await guard.send_json(
                            {
                                "plane": "record",
                                "type": "Echo",
                                **echo,
                            }
                        )
                        await guard.send_json(
                            {
                                "plane": "record",
                                "type": "Snapshot",
                                "snapshot": snap_out,
                            }
                        )
                    continue
                await guard.send_json(
                    await attachment.command(participant.run_in_threadpool, msg, client_seq)
                )
            except WorkspaceQuiescingError:
                break
            except LeaseInUseError:
                await guard.send_json(_refusal("lease_in_use", msg))
            except RecordAuthzError as exc:
                code = str(exc)
                if code not in CLIENT_VISIBLE_AUTHZ_CODES:
                    code = "forbidden"
                await guard.send_json(_refusal(code, msg))
                if code == "invite_closed":
                    # 4403 is the only close code every shipped client treats as
                    # terminal; any other code makes an older bundle reconnect in a loop.
                    await guard.close(4403, "invite closed")
                    break
            except RoomFullError:
                await guard.send_json(_refusal("room_full", msg))
            except Exception as exc:
                failure = guest_ws_error(exc, logger=log, operation="record command")
                if failure.close_code == 1011:
                    await guard.close(1011, failure.close_reason)
                    break
                await guard.send_json(
                    _refusal("invalid_state", msg, detail=failure.detail, error_code=failure.code)
                )
    except (WebSocketDisconnect, WorkspaceQuiescingError):
        pass
    except Exception as exc:
        failure = guest_ws_error(exc, logger=log, operation="record socket")
        with contextlib.suppress(Exception):
            if websocket.application_state == WebSocketState.CONNECTING:
                await guest_ws_reject(websocket, failure.close_code, failure.close_reason)
            elif guard is not None:
                await guard.close(failure.close_code, failure.close_reason)
            else:
                await websocket.close(code=failure.close_code, reason=failure.close_reason)
    finally:
        with CancelScope(shield=True):
            try:
                if q is not None:
                    hub.unsubscribe(hub_key, q)
                await participant.close_for_drain(guard)
                await conn.stop_tasks()
                await participant.wait_in_flight()
            finally:
                try:
                    await attachment.release(left=left)
                finally:
                    conn.release()
                    participant.mark_drained()


@router.get(
    "/api/rec/{token}/upload",
    response_model=RecordUploadStatusResponse,
    response_model_exclude_unset=True,
)
def get_record_upload_status(
    token: str,
    x_record_participant: str = Header(..., alias="X-Record-Participant"),
    x_record_lease: str | None = Header(None, alias="X-Record-Lease"),
) -> dict[str, Any]:
    row = check_share_token(token, kind=SHARE_KIND_RECORD)
    rate_limit_share(token, "read")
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
        status = dict(uploader.status(session_id=session_id, participant_id=pid))
        if send is not None:
            status["removed_send"] = {
                "expires_wall_ms": send.expires_wall_ms,
                "takes": [
                    {
                        "take_index": index,
                        "limit_ms": cut.end_ms,
                        "total_ms": cut.total_ms,
                        "cut_running": cut.cut_running,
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
    take_index: int = Query(...),
    segment_index: int = Query(...),
    part_seq: int = Query(...),
    sha256: str = Query(""),
    file_sha256: str | None = Query(None),
    final: bool = Query(False),
    expected_parts: int | None = Query(None, ge=1),
    join_offset_ms: int | None = Query(None),
    clipping: ClippingParam = None,
    clipping_truncated: ClippingTruncatedParam = False,
    kind: UploadKindParam = None,
    x_record_participant: str = Header(..., alias="X-Record-Participant"),
    x_record_lease: str | None = Header(None, alias="X-Record-Lease"),
) -> dict[str, Any] | JSONResponse:
    check_share_token(token, kind=SHARE_KIND_RECORD)
    rate_limit_share(token, "mutate")
    with guest_boundary(log, "record upload"):
        ws, session_id, pid, before_ingest = authorize_guest_record_upload(
            token=token,
            participant_id=x_record_participant,
            lease=x_record_lease,
            kind=kind,
            take_index=take_index,
        )
        return await ingest_record_upload_request(
            request,
            RecordUploadService(ws.project),
            meta=RecordUploadPartMeta(
                session_id=session_id,
                participant_id=pid,
                take_index=take_index,
                segment_index=segment_index,
                part_seq=part_seq,
                sha256=sha256,
                file_sha256=file_sha256,
                final=final,
                expected_parts=expected_parts,
                join_offset_ms=join_offset_ms,
                clipping=clipping,
                clipping_truncated=clipping_truncated,
                workspace=ws,
                clip_scope=pid,
                kind=kind,
            ),
            before_ingest=before_ingest,
        )


@router.delete("/api/rec/{token}/upload", response_model=RecordUploadRevokedResponse)
def delete_record_upload(
    token: str,
    kind: UploadKindParam = None,
    x_record_participant: str = Header(..., alias="X-Record-Participant"),
    x_record_lease: str = Header(..., alias="X-Record-Lease"),
) -> dict[str, Any]:
    row = check_share_token(token, kind=SHARE_KIND_RECORD)
    rate_limit_share(token, "mutate")
    with guest_boundary(log, "record upload"):
        if isinstance(row, dict) and not has_capability(row.get("capabilities"), CAP_JOIN):
            raise CodedPermissionError("join capability required", code="record_join_required")
        uploader, session, session_id, share_id, _ws = _guest_upload_ctx(token)
        pid = _require_guest_lease(session, share_id, x_record_participant, x_record_lease)
        parsed = parse_upload_kind(kind)
        if parsed != UPLOAD_KIND_ROOM_TONE:
            raise CodedValueError("only room_tone can be revoked", code="record_upload_refused")
        uploader.revoke_room_tone(session_id, pid)
        return {"revoked": True, "kind": UPLOAD_KIND_ROOM_TONE}
