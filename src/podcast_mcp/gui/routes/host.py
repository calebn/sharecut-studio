from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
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
from podcast_mcp.services.collaboration import (
    get_host_invite_key_broker,
    workspace_broker_key,
)
from podcast_mcp.services.document import cross_process_lease
from podcast_mcp.services.document_sync import (
    DocumentSyncService,
    document_hub_key,
    host_document_event,
)
from podcast_mcp.services.record import (
    HOST_PARTICIPANT_ID,
    HostRecordAttachment,
    HostRecordPorts,
    filter_record_event_for_guest,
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
HostServices = tuple[ProjectWorkspace, SessionSyncService, DocumentSyncService]


def _wire_event(event: Mapping[str, Any], plane: Plane) -> dict[str, Any]:
    frame = {**event, "plane": plane}
    command = event.get("command")
    author = event.get("author_client_id")
    if not author and isinstance(command, dict):
        author = command.get("client_id")
    if isinstance(author, str) and author:
        frame["client_id"] = author
    return frame


def _open_host_services(project_path: Path) -> HostServices:
    assert_workspace_admitted(project_path.parent)
    document = DocumentSyncService.open(project_path)
    workspace = document.ws
    assert_workspace_admitted(workspace.project.workspace_path())
    return workspace, SessionSyncService(workspace.project), document


def _outbound_event(
    event: Mapping[str, Any], plane: Plane, client_id: str
) -> Mapping[str, Any] | None:
    if plane == "record":
        return filter_record_event_for_guest(event, participant_id=HOST_PARTICIPANT_ID, role="host")
    if plane == "document":
        return host_document_event(event)
    return None if is_own_presence_echo(event, client_id) else event


async def _send_event(guard: GuestWsGuard, event: Mapping[str, Any], plane: Plane) -> None:
    await guard.send_json(_wire_event(event, plane))


async def _pump_events(
    guard: GuestWsGuard, client_id: str, queue: asyncio.Queue[dict[str, Any]], plane: Plane
) -> None:
    try:
        while True:
            outbound = _outbound_event(await queue.get(), plane, client_id)
            if outbound is not None:
                await _send_event(guard, outbound, plane)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("%s pump failed client_id=%s", plane, client_id)
        with contextlib.suppress(Exception):
            await guard.close(1011, f"{plane} pump failed")
        raise


def _decode_frame(raw: Mapping[str, Any]) -> dict[str, Any]:
    message = json.loads(raw.get("text") or raw.get("bytes") or b"")
    if not isinstance(message, dict):
        raise ValueError("expected an object")
    return message


class _HostSocket:
    def __init__(
        self,
        websocket: WebSocket,
        guard: GuestWsGuard,
        participant: WsQuiesceParticipant,
        services: HostServices,
        *,
        client_id: str,
        role: str,
        label: str | None,
        connection_id: str,
    ) -> None:
        workspace, self.session, self.document = services
        self.websocket = websocket
        self.guard = guard
        self.participant = participant
        self.client_id = client_id
        self.role = role
        self.label = label
        self.seq = 1
        self.presence_generation: int | None = None
        self.tasks = WsTaskSet(f"host ws client_id={client_id}")
        self.attachment = HostRecordAttachment(
            workspace.project,
            client_id=client_id,
            label=label,
            connection_id=connection_id,
            ports=HostRecordPorts(
                participant=participant,
                tasks=WsTaskSet(f"host record ws client_id={client_id}"),
                send=partial(_send_event, guard, plane="record"),
                is_closed=lambda: guard.closed,
                pump=partial(_pump_events, guard, client_id, plane="record"),
            ),
            poll_interval=HOST_RECORD_ATTACH_POLL_S,
        )

    def _admitted(self) -> bool:
        return not self.participant.is_draining and self.participant.is_admitting()

    async def run(
        self,
        session_queue: asyncio.Queue[dict[str, Any]],
        document_queue: asyncio.Queue[dict[str, Any]],
    ) -> None:
        self.tasks.spawn(self.guard.recheck_loop())
        if self._admitted():
            await self._send_hello()
            self.tasks.spawn(_pump_events(self.guard, self.client_id, session_queue, "session"))
            self.tasks.spawn(_pump_events(self.guard, self.client_id, document_queue, "document"))
            await self.attachment.attach()
            self.tasks.spawn(self.attachment.watch())
        await self._read_frames()

    def _join_session(self) -> SessionApiSnapshot:
        self.presence_generation = self.session.claim_client(self.client_id)
        self.session.submit(
            SyncCommand(
                type="PresenceHeartbeat",
                payload={"label": self.label, "playhead_sec": None},
                client_id=self.client_id,
                role=cast(TransportRole, self.role),
                client_seq=self.seq,
            )
        )
        return self.session.snapshot()

    async def _send_hello(self) -> None:
        session_snapshot = await self.participant.run_in_threadpool(self._join_session)
        self.seq += 1
        await _send_event(self.guard, {"type": "Snapshot", "snapshot": session_snapshot}, "session")
        document_snapshot = await self.participant.run_in_threadpool(
            self.document.document_snapshot, projection="shell"
        )
        await _send_event(
            self.guard, {"type": "Snapshot", "snapshot": document_snapshot}, "document"
        )

    async def _read_frames(self) -> None:
        while not self.guard.closed and self._admitted():
            raw = await self.participant.receive(self.websocket.receive)
            if raw is None or raw["type"] == "websocket.disconnect":
                return
            if not self._admitted():
                return
            if not await self.guard.share_ok_on_frame():
                await self.guard.close(4403, "authorization revoked")
                return
            try:
                message = _decode_frame(raw)
            except (ValueError, UnicodeError):
                if self.guard.note_malformed():
                    await self.guard.close(4400, "too many malformed frames")
                    return
                continue
            if message.get("plane") == "document":
                continue
            await self.attachment.attach()
            if not self._admitted():
                return
            await self._handle_message(message)

    async def _handle_message(self, message: dict[str, Any]) -> None:
        if message.get("type") == "InviteKeysResponse":
            get_host_invite_key_broker().fulfill_request(
                workspace_broker_key(self.document.ws.path),
                request_id=str(message.get("request_id") or ""),
                session_id=str(message.get("session_id") or ""),
                host_fingerprint=str(message.get("host_fingerprint") or ""),
                link_secret=str(message.get("link_secret") or ""),
            )
        elif message.get("type") == "Record":
            self.seq = await self.attachment.handle_message(message, self.seq)
        elif message.get("type") == "ViewerState":
            echo = await self.participant.run_in_threadpool(
                apply_ws_viewer_state,
                self.session,
                message.get("snapshot"),
                client_id=self.client_id,
                role=self.role,
                label=self.label,
            )
            await _send_event(self.guard, echo, "session")
        else:
            await self._apply_session_message(message)

    async def _apply_session_message(self, message: dict[str, Any]) -> None:
        try:
            echo, self.seq = await self.participant.run_in_threadpool(
                apply_ws_client_message,
                self.session,
                message,
                client_id=self.client_id,
                role=self.role,
                label=self.label,
                seq=self.seq,
            )
        except (KeyError, TypeError, ValueError) as exc:
            log.warning("host ws session message rejected", exc_info=exc)
            await _send_event(
                self.guard,
                {
                    "type": "Error",
                    "code": "invalid_message",
                    "detail": "Session update wasn't recognized. Refresh and try again.",
                },
                "session",
            )
            return
        if echo is not None:
            await _send_event(self.guard, echo, "session")

    async def stop(self) -> None:
        """Close for drain, stop the pumps, leave the record room, then drop presence.

        Each step runs even when an earlier one raises.
        """
        try:
            try:
                await self.participant.close_for_drain(self.guard)
            finally:
                await self.tasks.stop()
                await self.participant.wait_in_flight()
        finally:
            try:
                await self.attachment.detach()
            finally:
                if self.presence_generation is not None and self.participant.can_cleanup_presence():
                    await run_in_threadpool(
                        self.session.remove_client,
                        self.client_id,
                        generation=self.presence_generation,
                    )


async def _serve_host_socket(
    websocket: WebSocket,
    participant: WsQuiesceParticipant,
    services: HostServices,
    authorize: Callable[[], AuthzDecision],
    *,
    client_id: str,
    role: str,
    label: str | None,
    connection_id: str,
) -> None:
    workspace = services[0]
    subscriptions = contextlib.ExitStack()
    guard: GuestWsGuard | None = None
    try:
        await websocket.accept()
        guard = GuestWsGuard(
            websocket,
            lambda: authorize().allowed,
            interval=HOST_WS_AUTHZ_RECHECK_S,
            revoked_reason="authorization revoked",
        )
        # Subscribed before the hello, so events published during it follow it.
        hub = get_hub()
        loop = asyncio.get_running_loop()
        session_key = str(workspace.project.workspace_path())
        document_key = document_hub_key(workspace.project)
        session_queue = hub.subscribe(session_key, loop)
        subscriptions.callback(hub.unsubscribe, session_key, session_queue)
        document_queue = hub.subscribe(document_key, loop, audience="host")
        subscriptions.callback(hub.unsubscribe, document_key, document_queue)
        broker = get_host_invite_key_broker()
        broker_key = workspace_broker_key(workspace.path)
        ws_host = (websocket.headers.get("host") or "").strip()
        ws_scheme = "https" if getattr(websocket.app.state, "listen_tls", False) else "http"
        ws_origin = f"{ws_scheme}://{ws_host}" if ws_host else None
        broker_reg_id = broker.register_host_socket(
            broker_key, loop, guard.send_json, origin=ws_origin
        )
        subscriptions.callback(broker.unregister_host_socket, broker_key, broker_reg_id)
        host_socket = _HostSocket(
            websocket,
            guard,
            participant,
            services,
            client_id=client_id,
            role=role,
            label=label,
            connection_id=connection_id,
        )
        async with cross_process_lease(workspace):
            try:
                await host_socket.run(session_queue, document_queue)
            except WorkspaceQuiescingError:
                pass
            finally:
                with CancelScope(shield=True):
                    subscriptions.close()
                    await host_socket.stop()
    finally:
        with CancelScope(shield=True):
            subscriptions.close()
            await participant.close_for_drain(guard)
            await participant.wait_in_flight()
        participant.mark_drained()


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
    try:
        services = await run_in_threadpool(_open_host_services, project_path)
    except WorkspaceQuiescingError:
        await websocket.close(code=WS_CLOSE_BUSY, reason=WS_CLOSE_BUSY_REASON)
        return
    except (ProjectVersionNewerError, ProjectVersionUnsupportedError) as exc:
        await websocket.close(code=4400, reason=exc.code)
        return

    connection_id = f"host:{client_id}:{secrets.token_hex(8)}"
    participant = WsQuiesceParticipant(
        participant_id=f"host-ws:{connection_id}",
        loop=asyncio.get_running_loop(),
        threadpool_runner=lambda fn, *a, **kw: run_in_threadpool(fn, *a, **kw),
    )
    try:
        participant.register(services[0].project.workspace_path())
    except WorkspaceQuiescingError:
        await websocket.close(code=WS_CLOSE_BUSY, reason=WS_CLOSE_BUSY_REASON)
        return
    await _serve_host_socket(
        websocket,
        participant,
        services,
        authorize,
        client_id=client_id,
        role=role,
        label=label,
        connection_id=connection_id,
    )
