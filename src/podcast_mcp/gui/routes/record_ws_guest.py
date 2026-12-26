"""One admitted guest's record socket: accept, pumps, receive loop and teardown.

``record_share`` admits and registers the socket, and passes in what it owns as
``RecordSocketPorts``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any

from anyio import CancelScope
from fastapi import WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from podcast_mcp.gui.routes.guest_errors import guest_ws_error
from podcast_mcp.gui.routes.guest_ws_common import (
    GuestWsConnection,
    GuestWsGuard,
    guest_ws_reject,
)
from podcast_mcp.gui.routes.ws_quiescence import WsQuiesceParticipant
from podcast_mcp.services.app import FanoutHub, ProjectWorkspace, WorkspaceQuiescingError
from podcast_mcp.services.record import (
    GuestRecordAttachment,
    GuestRecordTurns,
    RecordRole,
    RecordSessionService,
    closed_invite_frame,
    record_hub_key,
)

#: A guest page closes with this code when the person chose Leave: no reconnect hold.
RECORD_LEFT_CLOSE_CODE = 4100
_KEEPALIVE_FRAME = {"plane": "record", "type": "Keepalive"}


@dataclass(frozen=True)
class RecordAdmission:
    """An admitted record link: its row, room, role and concurrency slot."""

    row: Mapping[str, Any]
    ws_proj: ProjectWorkspace
    share_id: str
    role: RecordRole
    session_id: str
    conn: GuestWsConnection


@dataclass(frozen=True)
class RecordSocketPorts:
    """What the route module owns and the socket calls."""

    session_service: Callable[..., RecordSessionService]
    share_valid: Callable[[], bool]
    hub: FanoutHub
    send_lock: asyncio.Lock
    keepalive_s: float
    log: logging.Logger


class GuestRecordSocket:
    """Runs a registered socket until it ends, then frees its subscription, seat and slot."""

    def __init__(
        self,
        websocket: WebSocket,
        participant: WsQuiesceParticipant,
        admission: RecordAdmission,
        attachment: GuestRecordAttachment,
        *,
        token: str,
        connection_id: str,
        ports: RecordSocketPorts,
    ) -> None:
        self.websocket = websocket
        self.participant = participant
        self.admission = admission
        self.attachment = attachment
        self.token = token
        self.connection_id = connection_id
        self.ports = ports
        self.guard: GuestWsGuard | None = None
        self.left = False
        self._hub_key = record_hub_key(admission.ws_proj.project)
        self._queue: asyncio.Queue[dict[str, Any]] | None = None

    async def serve(self) -> None:
        try:
            await self._run()
        except (WebSocketDisconnect, WorkspaceQuiescingError):
            pass
        except Exception as exc:
            await self._close_failed(exc)
        finally:
            await self._release()

    async def _run(self) -> None:
        self.attachment.record = await self.participant.run_in_threadpool(
            self.ports.session_service,
            self.admission.ws_proj.project,
            session_id=self.admission.session_id,
        )
        guard = self.guard = await self.admission.conn.start(
            lambda: self.attachment.connection_valid(self.ports.share_valid),
            send_gate=self.attachment.participant_runtime_valid,
            invalid_frame=partial(closed_invite_frame, self.attachment, self.ports.share_valid),
        )
        # No cross-process lease (#695): only this GUI process writes record state (WebRTC
        # signaling); `podcast record land` writes the session journal, which the session
        # and daw sockets' watcher already follows.
        queue = self._queue = self.ports.hub.subscribe(self._hub_key, asyncio.get_running_loop())
        turns = GuestRecordTurns(
            self.attachment,
            guard,
            run=self.participant.run_in_threadpool,
            send_lock=self.ports.send_lock,
            token=self.token,
            connection_id=self.connection_id,
            classify=partial(guest_ws_error, logger=self.ports.log, operation="record command"),
        )
        if self.attachment.watching and not await turns.watch():
            return
        self.admission.conn.spawn(self._pump(turns, guard, queue))
        self.admission.conn.spawn(self._keepalive(guard))
        await self._read_frames(turns, guard)

    async def _pump(
        self,
        turns: GuestRecordTurns,
        guard: GuestWsGuard,
        queue: asyncio.Queue[dict[str, Any]],
    ) -> None:
        try:
            while await turns.relay(await queue.get()):
                pass
        except (asyncio.CancelledError, WorkspaceQuiescingError):
            return
        except Exception:
            self.ports.log.exception("record pump failed share=%s", self.admission.share_id)
            with contextlib.suppress(Exception):
                await guard.close(1011, "record pump failed")
            raise

    async def _keepalive(self, guard: GuestWsGuard) -> None:
        while not guard.closed:
            await asyncio.sleep(self.ports.keepalive_s)
            async with self.ports.send_lock:
                if not guard.sending:
                    await guard.send_json(_KEEPALIVE_FRAME)

    async def _read_frames(self, turns: GuestRecordTurns, guard: GuestWsGuard) -> None:
        participant = self.participant
        while not guard.closed and not participant.is_draining and participant.is_admitting():
            try:
                text = await participant.receive(self.websocket.receive_text)
            except WebSocketDisconnect as exc:
                self.left = exc.code == RECORD_LEFT_CLOSE_CODE
                return
            except RuntimeError:
                if guard.closed or participant.is_draining:
                    return
                raise
            if (
                text is None
                or guard.closed
                or participant.is_draining
                or not participant.is_admitting()
            ):
                return
            if not await turns.receive(text):
                return

    async def _close_failed(self, exc: Exception) -> None:
        failure = guest_ws_error(exc, logger=self.ports.log, operation="record socket")
        with contextlib.suppress(Exception):
            if self.websocket.application_state == WebSocketState.CONNECTING:
                await guest_ws_reject(self.websocket, failure.close_code, failure.close_reason)
            elif self.guard is not None:
                await self.guard.close(failure.close_code, failure.close_reason)
            else:
                await self.websocket.close(code=failure.close_code, reason=failure.close_reason)

    async def _release(self) -> None:
        conn = self.admission.conn
        with CancelScope(shield=True):
            try:
                if self._queue is not None:
                    self.ports.hub.unsubscribe(self._hub_key, self._queue)
                await self.participant.close_for_drain(self.guard)
                await conn.stop_tasks()
                await self.participant.wait_in_flight()
            finally:
                try:
                    await self.attachment.release(left=self.left)
                finally:
                    conn.release()
                    self.participant.mark_drained()
