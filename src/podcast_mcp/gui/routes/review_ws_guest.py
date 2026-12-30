"""One admitted guest's ``daw_ws``: subscriptions, presence seat, pumps and frame loop.

``review_share`` admits, registers and serves the socket, and passes in what it owns as
``GuestSocketPorts``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from podcast_mcp.gui.routes.guest_ws_common import (
    GUEST_MALFORMED_LIMIT,
    GUEST_WS_REVOKED_REASON,
    GuestWsConnection,
    GuestWsGuard,
)
from podcast_mcp.gui.routes.review_ws_pause import GuestDocPumpDeps, spawn_guest_doc_pump
from podcast_mcp.gui.routes.ws_quiescence import WsQuiesceParticipant
from podcast_mcp.services.app import FanoutHub, ProjectWorkspace, WorkspaceQuiescingError
from podcast_mcp.services.collaboration import (
    ShareFrozenState,
    frozen_guest_document_state,
    sanitize_guest_document_event,
)
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.session_sync import (
    GuestSeat,
    SessionSyncService,
    SyncCommand,
    guest_display_name,
    guest_seat,
    is_own_presence_echo,
)


@dataclass(frozen=True)
class GuestAdmission:
    """An admitted guest link: its row, project, identity and concurrency slot."""

    row: Mapping[str, Any]
    ws_proj: ProjectWorkspace
    share_id: str
    viewer: str
    conn: GuestWsConnection


@dataclass(frozen=True)
class GuestSocketPorts:
    """What the route module owns and the socket calls."""

    session_service: type[SessionSyncService]
    handle_frame: Callable[..., Any]
    session_frame: Callable[..., Mapping[str, Any]]
    pump_progress: Callable[..., Coroutine[Any, Any, None]]
    log: logging.Logger


class GuestResources:
    """A guest socket's hub subscriptions and pumps. ``release`` is safe to repeat."""

    def __init__(self, conn: GuestWsConnection, participant: WsQuiesceParticipant) -> None:
        self._conn = conn
        self._participant = participant
        self._unsubscribes: list[Callable[[], None]] = []
        self._tasks_stopped = False

    def subscribe(
        self, hub: FanoutHub, key: str, loop: asyncio.AbstractEventLoop
    ) -> asyncio.Queue[dict[str, Any]]:
        queue = hub.subscribe(key, loop)
        self._unsubscribes.append(partial(hub.unsubscribe, key, queue))
        return queue

    def unsubscribe(self) -> None:
        while self._unsubscribes:
            self._unsubscribes.pop(0)()

    async def release(self, guard: GuestWsGuard | None) -> None:
        """Unsubscribe, close for drain, stop the pumps once, and wait out worker calls."""
        self.unsubscribe()
        await self._participant.close_for_drain(guard)
        if not self._tasks_stopped:
            try:
                await self._conn.stop_tasks()
            finally:
                self._tasks_stopped = True
        await self._participant.wait_in_flight()


@dataclass(frozen=True)
class GuestQueues:
    session: asyncio.Queue[dict[str, Any]]
    document: asyncio.Queue[dict[str, Any]]
    progress: asyncio.Queue[dict[str, Any]]


class GuestSocket:
    """One guest's presence seat on an accepted socket: hello, pumps, inbound frames."""

    session_svc: SessionSyncService
    doc_svc: DocumentSyncService
    seat: GuestSeat

    def __init__(
        self,
        websocket: WebSocket,
        guard: GuestWsGuard,
        participant: WsQuiesceParticipant,
        admission: GuestAdmission,
        *,
        token: str,
        ports: GuestSocketPorts,
    ) -> None:
        self.websocket = websocket
        self.guard = guard
        self.participant = participant
        self.admission = admission
        self.token = token
        self.ports = ports
        self.frozen_state = ShareFrozenState(admission.row, admission.ws_proj)
        self.seq = 1
        self.presence_generation: int | None = None

    def _admitted(self) -> bool:
        return not self.participant.is_draining and self.participant.is_admitting()

    async def run(self, queues: GuestQueues, client_id: str, name: str | None) -> None:
        if not self._admitted():
            return
        await self._join(client_id, name)
        await self._send_hello()
        self._spawn_pumps(queues)
        await self._read_frames()

    async def _join(self, client_id: str, name: str | None) -> None:
        run = self.participant.run_in_threadpool
        self.session_svc = await run(self.ports.session_service, self.admission.ws_proj.project)
        self.doc_svc = await run(DocumentSyncService, self.admission.ws_proj)
        self.seat = guest_seat(self.admission.row, client_id, guest_display_name(name))
        self.presence_generation = await run(self.session_svc.claim_client, self.seat.client_id)
        await run(
            self.session_svc.submit,
            SyncCommand(
                type="PresenceHeartbeat",
                payload={
                    "label": self.seat.label,
                    "playhead_sec": None,
                    "meta": {"display_name": self.seat.label},
                },
                client_id=self.seat.client_id,
                role="viewer",
                client_seq=self.seq,
                access=self.seat.access,
            ),
        )
        self.seq += 1

    async def _send_hello(self) -> None:
        run = self.participant.run_in_threadpool
        await self.guard.send_json(
            self.ports.session_frame(
                {"type": "Snapshot", "snapshot": await run(self.session_svc.snapshot)},
                seat=self.seat,
                frozen=await run(self.frozen_state.is_frozen),
            )
        )
        document = await run(
            frozen_guest_document_state,
            self.admission.row,
            self.admission.ws_proj,
            self.doc_svc,
            "shell",
        )
        await self.guard.send_json(
            sanitize_guest_document_event(
                {"type": "Snapshot", "plane": "document", **document},
                capabilities=self.admission.row.get("capabilities"),
                viewer=self.admission.viewer,
                private_comments=await run(self.frozen_state.private_comment_ids),
            )
        )

    def _spawn_pumps(self, queues: GuestQueues) -> None:
        conn = self.admission.conn
        share_id = self.admission.share_id
        conn.spawn(self._pump_session(queues.session))
        spawn_guest_doc_pump(
            conn,
            queues.document,
            deps=GuestDocPumpDeps(
                self.token,
                share_id,
                self.seat,
                self.admission.viewer,
                self.admission.ws_proj,
                self.session_svc,
                self.doc_svc,
                self.frozen_state,
                self.participant.run_in_threadpool,
                self.guard.send_json,
                self.ports.session_frame,
                self.admission.row.get("capabilities"),
            ),
            close_ws=self.guard.close,
            ws_quiescing_exc=WorkspaceQuiescingError,
            logger=self.ports.log,
        )
        conn.spawn(self.ports.pump_progress(share_id, self.guard, queues.progress))

    async def _pump_session(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        try:
            while True:
                event = await queue.get()
                if is_own_presence_echo(event, self.seat.client_id):
                    continue
                frozen = await self.participant.run_in_threadpool(self.frozen_state.is_frozen)
                await self.guard.send_json(
                    self.ports.session_frame(event, seat=self.seat, frozen=frozen)
                )
        except (asyncio.CancelledError, WorkspaceQuiescingError):
            return
        except Exception:
            self.ports.log.exception("guest session pump failed share=%s", self.admission.share_id)
            with contextlib.suppress(Exception):
                await self.guard.close(1011, "presence pump failed")
            raise

    async def _read_frames(self) -> None:
        while not self.guard.closed and self._admitted():
            try:
                text = await self.participant.receive(self.websocket.receive_text)
            except WebSocketDisconnect:
                return
            if text is None or not self._admitted():
                return
            if not await self.guard.share_ok_on_frame():
                await self.guard.close_invalid(GUEST_WS_REVOKED_REASON)
                return
            close_reason = await self._handle_frame(text)
            if close_reason:
                await self.guard.close(4400, close_reason)
                return

    async def _handle_frame(self, text: str) -> str | None:
        """Apply one inbound frame; return why the socket should close, if it should."""
        result = await self.participant.run_in_threadpool(
            self.ports.handle_frame,
            text,
            session_svc=self.session_svc,
            seat=self.seat,
            seq=self.seq,
            token=self.token,
            share_id=self.admission.share_id,
            websocket=self.websocket,
            malformed=self.guard.malformed,
            is_frozen=self.frozen_state.is_frozen,
        )
        self.seq, self.guard.malformed = result.seq, result.malformed
        if result.reply is not None:
            # Sent directly, not via the hub queue: order vs hub frames is not
            # guaranteed; clients drop a full Presence older than their roster
            # version (presenceFrames.ts).
            await self.guard.send_json(result.reply)
        if self.guard.malformed > GUEST_MALFORMED_LIMIT:
            return "too many malformed frames"
        return result.close_reason

    async def remove_presence(self) -> None:
        """Drop the claimed presence row, unless the workspace is draining."""
        if self.presence_generation is not None and self.participant.can_cleanup_presence():
            await run_in_threadpool(
                self.session_svc.remove_client,
                self.seat.client_id,
                generation=self.presence_generation,
            )
