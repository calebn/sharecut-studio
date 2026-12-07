from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import time
from collections.abc import Mapping
from typing import Any, Literal, cast

from anyio import CancelScope
from fastapi import APIRouter, Query, WebSocket
from starlette.concurrency import run_in_threadpool

from podcast_mcp.gui.middleware_host_binding import websocket_host_binding_denied
from podcast_mcp.gui.routes.deps import SOCKET_QUERY, host_credential, resolve_project
from podcast_mcp.gui.routes.guest_ws_common import GuestWsGuard, WsTaskSet
from podcast_mcp.gui.routes.session import apply_ws_client_message, apply_ws_viewer_state
from podcast_mcp.gui.routes.ws_quiescence import (
    WS_CLOSE_BUSY,
    WS_CLOSE_BUSY_REASON,
    WsQuiesceParticipant,
)
from podcast_mcp.models.project_format import (
    ProjectVersionNewerError,
    ProjectVersionUnsupportedError,
)
from podcast_mcp.services.app import (
    ProjectWorkspace,
    WorkspaceQuiescingError,
    assert_workspace_admitted,
)
from podcast_mcp.services.document import cross_process_lease
from podcast_mcp.services.document_sync import (
    DocumentSyncService,
    document_hub_key,
    host_document_event,
)
from podcast_mcp.services.record import (
    HOST_PARTICIPANT_ID,
    LeaseInUseError,
    RecordAuthzError,
    RecordRoomChangedError,
    RecordSessionService,
    RecordStateError,
    RoomFullError,
    connection_holds,
    filter_record_event_for_guest,
    record_hub_key,
    route_record_ws_message,
)
from podcast_mcp.services.session_sync import (
    AuthzDecision,
    SessionApiSnapshot,
    SessionSyncService,
    SyncCommand,
    TransportRole,
    authorize_client,
    get_hub,
    is_own_presence_echo,
)
from podcast_mcp.util.proxy_paths import is_relayed_request

router = APIRouter()
log = logging.getLogger(__name__)
HOST_WS_AUTHZ_RECHECK_S = 30.0
HOST_RECORD_ATTACH_POLL_S = 1.0
Plane = Literal["session", "document", "record"]


def _wire_event(event: Mapping[str, Any], plane: Plane) -> dict[str, Any]:
    frame = {**event, "plane": plane}
    command = event.get("command")
    author = event.get("author_client_id")
    if not author and isinstance(command, dict):
        author = command.get("client_id")
    if isinstance(author, str) and author:
        frame["client_id"] = author
    return frame


def _attach_failed_frame(exc: Exception) -> dict[str, Any]:
    return {"type": "Error", "code": "record_attach_failed", "detail": str(exc)}


def _record_echo_frame(
    client_id: str, echo: Mapping[str, Any], snapshot: Mapping[str, Any]
) -> dict[str, Any]:
    return {
        "type": "Echo",
        "client_id": client_id,
        "participant_id": echo.get("participant_id") or HOST_PARTICIPANT_ID,
        "snapshot": snapshot,
    }


@router.websocket("/api/host/ws")
async def host_ws(
    websocket: WebSocket,
    path: str = Query(...),
    client_id: str = Query(...),
    document_client_id: str = Query(...),
    role: str = Query("viewer"),
    label: str | None = Query(None),
) -> None:
    denied = websocket_host_binding_denied(websocket)
    if denied is not None:
        await websocket.close(code=4403, reason=denied[:120])
        return
    peer = websocket.client.host if websocket.client else None
    relayed = is_relayed_request(websocket.headers)

    def authorize() -> AuthzDecision:
        credential = host_credential(websocket, SOCKET_QUERY)
        for identity in (client_id, document_client_id):
            decision = authorize_client(
                client_id=identity,
                role=role,
                peer_host=peer,
                token=credential.token,
                session=credential.session,
                display_name=label,
                relayed=relayed,
            )
            if not decision.allowed:
                return decision
        return decision

    decision = authorize()
    if not decision.allowed:
        await websocket.close(code=4403, reason=decision.reason[:120])
        return
    project_path = resolve_project(path, websocket)
    ws_dir = project_path.parent

    def open_services() -> tuple[ProjectWorkspace, SessionSyncService, DocumentSyncService]:
        assert_workspace_admitted(ws_dir)
        document = DocumentSyncService.open(project_path)
        workspace = document.ws
        assert_workspace_admitted(workspace.project.workspace_path())
        return workspace, SessionSyncService(workspace.project), document

    try:
        workspace, opened_session, opened_document = await run_in_threadpool(open_services)
    except WorkspaceQuiescingError:
        await websocket.close(code=WS_CLOSE_BUSY, reason=WS_CLOSE_BUSY_REASON)
        return
    except (ProjectVersionNewerError, ProjectVersionUnsupportedError) as exc:
        await websocket.close(code=4400, reason=exc.code)
        return

    session: SessionSyncService | None = opened_session
    document: DocumentSyncService | None = opened_document
    loop = asyncio.get_running_loop()
    connection_id = f"host:{client_id}:{secrets.token_hex(8)}"
    ws_path = workspace.project.workspace_path()
    participant = WsQuiesceParticipant(
        participant_id=f"host-ws:{connection_id}",
        loop=loop,
        threadpool_runner=lambda fn, *a, **kw: run_in_threadpool(fn, *a, **kw),
    )
    try:
        participant.register(ws_path)
    except WorkspaceQuiescingError:
        session = None
        document = None
        await websocket.close(code=WS_CLOSE_BUSY, reason=WS_CLOSE_BUSY_REASON)
        return

    subscriptions = contextlib.ExitStack()
    guard: GuestWsGuard | None = None
    record: RecordSessionService | None = None
    try:
        await websocket.accept()
        guard = GuestWsGuard(
            websocket,
            lambda: authorize().allowed,
            interval=HOST_WS_AUTHZ_RECHECK_S,
            revoked_reason="authorization revoked",
        )
        hub = get_hub()
        session_key = str(ws_path)
        document_key = document_hub_key(workspace.project)
        session_queue = hub.subscribe(session_key, loop)
        subscriptions.callback(hub.unsubscribe, session_key, session_queue)
        document_queue = hub.subscribe(document_key, loop, audience="host")
        subscriptions.callback(hub.unsubscribe, document_key, document_queue)
        tasks = WsTaskSet(f"host ws client_id={client_id}")
        record_tasks = WsTaskSet(f"host record ws client_id={client_id}")
        record_queue: asyncio.Queue[dict[str, Any]] | None = None
        attached_sid: str | None = None
        failed_sid: str | None = None
        fail_until = 0.0
        no_room_sent = False
        watch_failure_sent = False
        attach_lock = asyncio.Lock()
        seq = 1
        presence_generation: int | None = None

        async def send(event: Mapping[str, Any], plane: Plane) -> None:
            assert guard is not None
            await guard.send_json(_wire_event(event, plane))

        async def pump(queue: asyncio.Queue[dict[str, Any]], plane: Plane) -> None:
            assert guard is not None
            try:
                while True:
                    event = await queue.get()
                    if plane == "session" and is_own_presence_echo(event, client_id):
                        continue
                    if plane == "record":
                        filtered = filter_record_event_for_guest(
                            event, participant_id=HOST_PARTICIPANT_ID, role="host"
                        )
                        if filtered is not None:
                            await send(filtered, plane)
                        continue
                    await send(host_document_event(event) if plane == "document" else event, plane)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("%s pump failed client_id=%s", plane, client_id)
                with contextlib.suppress(Exception):
                    await guard.close(1011, f"{plane} pump failed")
                raise

        async def detach_record() -> None:
            nonlocal record, record_queue, attached_sid
            with CancelScope(shield=True):
                old = record
                try:
                    if record_queue is not None:
                        hub.unsubscribe(record_hub_key(workspace.project), record_queue)
                        record_queue = None
                    await record_tasks.stop()
                finally:
                    try:
                        if old is not None:
                            with contextlib.suppress(WorkspaceQuiescingError):
                                await run_in_threadpool(
                                    old.disconnect, HOST_PARTICIPANT_ID, connection_id=connection_id
                                )
                    finally:
                        record = None
                        attached_sid = None

        def claim_lost() -> bool:
            return (
                record is not None
                and attached_sid is not None
                and not connection_holds(
                    record_hub_key(workspace.project), HOST_PARTICIPANT_ID, connection_id
                )
            )

        async def attach_record() -> None:
            async with attach_lock:
                await attach_record_locked()

        async def attach_record_locked() -> None:
            nonlocal record, record_queue, attached_sid, failed_sid, fail_until, no_room_sent
            if participant.is_draining or not participant.is_admitting():
                return
            try:
                session_id = await participant.run_in_threadpool(
                    RecordSessionService.started_session_id, workspace.project, attached_sid
                )
            except WorkspaceQuiescingError:
                return
            if (
                record is not None
                and attached_sid == session_id
                and session_id
                and not claim_lost()
            ):
                return
            if record is not None:
                await detach_record()
            if not session_id:
                if not no_room_sent:
                    no_room_sent = True
                    await send({"type": "Snapshot", "snapshot": None}, "record")
                return
            if (
                time.monotonic() < fail_until
                or participant.is_draining
                or not participant.is_admitting()
            ):
                return
            try:
                pending_record = await participant.run_in_threadpool(
                    RecordSessionService, workspace.project, session_id=session_id
                )
            except WorkspaceQuiescingError:
                return
            record_queue = hub.subscribe(record_hub_key(workspace.project), loop)
            try:
                echo, snapshot = await participant.run_in_threadpool(
                    pending_record.join,
                    role="host",
                    display_name=label or "Host",
                    client_id=f"record-join:{client_id}",
                    connection_id=connection_id,
                )
                record = pending_record
                attached_sid = session_id
                failed_sid = None
                await send(_record_echo_frame(client_id, echo, snapshot), "record")
                await send({"type": "Snapshot", "snapshot": snapshot}, "record")
                record_tasks.spawn(pump(record_queue, "record"))
            except (RecordRoomChangedError, WorkspaceQuiescingError):
                await detach_record()
            except (
                RecordStateError,
                RecordAuthzError,
                RoomFullError,
                LeaseInUseError,
                ValueError,
                OSError,
            ) as exc:
                await detach_record()
                failed_sid = session_id
                fail_until = time.monotonic() + 1.0
                await send(_attach_failed_frame(exc), "record")

        async def watch_record_session() -> None:
            nonlocal failed_sid, watch_failure_sent
            assert guard is not None
            # A room minted after this socket opened is joined without waiting for
            # the next client frame, so guests see the host in the roster at once.
            while not guard.closed and not participant.is_draining and participant.is_admitting():
                if await participant.sleep_or_drain(HOST_RECORD_ATTACH_POLL_S):
                    return
                sid: str | None = None
                try:
                    sid = await participant.run_in_threadpool(
                        RecordSessionService.started_session_id, workspace.project, attached_sid
                    )
                    if (sid != attached_sid or claim_lost()) and (not sid or sid != failed_sid):
                        await attach_record()
                    watch_failure_sent = False
                except asyncio.CancelledError:
                    raise
                except WorkspaceQuiescingError:
                    return
                except Exception as exc:
                    log.exception("record session watch failed client_id=%s", client_id)
                    if sid:
                        failed_sid = sid
                        async with attach_lock:
                            await detach_record()
                    if not watch_failure_sent:
                        watch_failure_sent = True
                        await send(_attach_failed_frame(exc), "record")

        def join_session() -> SessionApiSnapshot:
            nonlocal presence_generation
            assert session is not None
            presence_generation = session.claim_client(client_id)
            session.submit(
                SyncCommand(
                    type="PresenceHeartbeat",
                    payload={"label": label, "playhead_sec": None},
                    client_id=client_id,
                    role=cast(TransportRole, role),
                    client_seq=seq,
                )
            )
            return session.snapshot()

        async with cross_process_lease(workspace):
            try:
                assert session is not None and document is not None
                tasks.spawn(guard.recheck_loop())
                if not participant.is_draining and participant.is_admitting():
                    initial_session = await participant.run_in_threadpool(join_session)
                    seq += 1
                    await send({"type": "Snapshot", "snapshot": initial_session}, "session")
                    initial_document = await participant.run_in_threadpool(
                        document.document_snapshot, projection="shell"
                    )
                    await send({"type": "Snapshot", "snapshot": initial_document}, "document")
                    tasks.spawn(pump(session_queue, "session"))
                    tasks.spawn(pump(document_queue, "document"))
                    await attach_record()
                    tasks.spawn(watch_record_session())
                while (
                    not guard.closed and not participant.is_draining and participant.is_admitting()
                ):
                    raw = await participant.receive(websocket.receive)
                    if raw is None or raw["type"] == "websocket.disconnect":
                        break
                    if participant.is_draining or not participant.is_admitting():
                        break
                    if not await guard.share_ok_on_frame():
                        await guard.close(4403, "authorization revoked")
                        break
                    try:
                        message = json.loads(raw.get("text") or raw.get("bytes") or b"")
                        if not isinstance(message, dict):
                            raise ValueError("expected an object")
                    except (ValueError, UnicodeError):
                        if guard.note_malformed():
                            await guard.close(4400, "too many malformed frames")
                            break
                        continue
                    if message.get("plane") == "document":
                        continue
                    await attach_record()
                    if participant.is_draining or not participant.is_admitting():
                        break
                    if message.get("type") == "Record":
                        if record is None:
                            continue
                        try:
                            echo, seq = await participant.run_in_threadpool(
                                route_record_ws_message,
                                record,
                                message,
                                client_id=client_id,
                                role="host",
                                participant_id=HOST_PARTICIPANT_ID,
                                seq=seq,
                                connection_id=connection_id,
                            )
                            await send({**echo, "client_id": client_id}, "record")
                        except WorkspaceQuiescingError:
                            break
                        except RecordAuthzError as exc:
                            await send(
                                {"type": "Error", "code": "forbidden", "detail": str(exc)}, "record"
                            )
                        except (RecordStateError, RoomFullError, ValueError) as exc:
                            await send(
                                {"type": "Error", "code": "invalid_state", "detail": str(exc)},
                                "record",
                            )
                        continue
                    if message.get("type") == "ViewerState":
                        try:
                            echo = await participant.run_in_threadpool(
                                apply_ws_viewer_state,
                                session,
                                message.get("snapshot"),
                                client_id=client_id,
                                role=role,
                                label=label,
                            )
                        except WorkspaceQuiescingError:
                            break
                        await send(echo, "session")
                        continue
                    try:
                        session_echo, seq = await participant.run_in_threadpool(
                            apply_ws_client_message,
                            session,
                            message,
                            client_id=client_id,
                            role=role,
                            label=label,
                            seq=seq,
                        )
                    except WorkspaceQuiescingError:
                        break
                    except (KeyError, TypeError, ValueError) as exc:
                        await send(
                            {"type": "Error", "code": "invalid_message", "detail": str(exc)[:500]},
                            "session",
                        )
                        continue
                    if session_echo is not None:
                        await send(session_echo, "session")
            except WorkspaceQuiescingError:
                pass
            finally:
                with CancelScope(shield=True):
                    subscriptions.close()
                    try:
                        try:
                            await participant.close_for_drain(guard)
                        finally:
                            await tasks.stop()
                            await participant.wait_in_flight()
                    finally:
                        try:
                            await detach_record()
                        finally:
                            if (
                                presence_generation is not None
                                and session is not None
                                and participant.can_cleanup_presence()
                            ):
                                await run_in_threadpool(
                                    session.remove_client, client_id, generation=presence_generation
                                )
    finally:
        with CancelScope(shield=True):
            subscriptions.close()
            await participant.close_for_drain(guard)
            await participant.wait_in_flight()
        session = None
        document = None
        record = None
        participant.mark_drained()
