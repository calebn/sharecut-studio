from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from anyio import CancelScope
from starlette.concurrency import run_in_threadpool
from typing_extensions import TypedDict

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import WorkspaceQuiescingError
from podcast_mcp.services.record import (
    HOST_PARTICIPANT_ID,
    LeaseInUseError,
    RecordAuthzError,
    RecordRoomChangedError,
    RecordSessionService,
    RecordStateError,
    RoomFullError,
    connection_holds,
    record_hub_key,
    route_record_ws_message,
)
from podcast_mcp.services.session_sync import get_hub

log = logging.getLogger(__name__)


class HostRecordParticipant(Protocol):
    @property
    def is_draining(self) -> bool: ...

    def is_admitting(self) -> bool: ...

    async def run_in_threadpool(
        self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any
    ) -> Any: ...

    async def sleep_or_drain(self, seconds: float) -> bool: ...


class HostRecordTasks(Protocol):
    def spawn(self, coro: Coroutine[Any, Any, None]) -> object: ...

    async def stop(self) -> None: ...


@dataclass(frozen=True)
class HostRecordPorts:
    participant: HostRecordParticipant
    tasks: HostRecordTasks
    send: Callable[[Mapping[str, Any]], Awaitable[None]]
    is_closed: Callable[[], bool]
    pump: Callable[[asyncio.Queue[dict[str, Any]]], Coroutine[Any, Any, None]]


class AttachFailedFrame(TypedDict):
    type: Literal["Error"]
    code: Literal["record_attach_failed"]
    detail: str


class RecordEchoFrame(TypedDict):
    type: Literal["Echo"]
    client_id: str
    participant_id: str
    snapshot: Mapping[str, Any]


def _attach_failed_frame(exc: Exception) -> AttachFailedFrame:
    return {"type": "Error", "code": "record_attach_failed", "detail": str(exc)}


def _record_echo_frame(
    client_id: str, echo: Mapping[str, Any], snapshot: Mapping[str, Any]
) -> RecordEchoFrame:
    return {
        "type": "Echo",
        "client_id": client_id,
        "participant_id": echo.get("participant_id") or HOST_PARTICIPANT_ID,
        "snapshot": snapshot,
    }


class HostRecordAttachment:
    def __init__(
        self,
        project: EpisodeProject,
        *,
        client_id: str,
        label: str | None,
        connection_id: str,
        ports: HostRecordPorts,
        poll_interval: float,
    ) -> None:
        self._project = project
        self._client_id = client_id
        self._label = label
        self._connection_id = connection_id
        self._ports = ports
        self._poll_interval = poll_interval
        self._hub = get_hub()
        self._loop = asyncio.get_running_loop()
        self._record: RecordSessionService | None = None
        self._queue: asyncio.Queue[dict[str, Any]] | None = None
        self._attached_sid: str | None = None
        self._failed_sid: str | None = None
        self._fail_until = 0.0
        self._no_room_sent = False
        self._watch_failure_sent = False
        self._lock = asyncio.Lock()

    def _can_run(self) -> bool:
        participant = self._ports.participant
        return not participant.is_draining and participant.is_admitting()

    async def detach(self) -> None:
        with CancelScope(shield=True):
            old = self._record
            try:
                if self._queue is not None:
                    self._hub.unsubscribe(record_hub_key(self._project), self._queue)
                    self._queue = None
                await self._ports.tasks.stop()
            finally:
                try:
                    if old is not None:
                        with contextlib.suppress(WorkspaceQuiescingError):
                            await run_in_threadpool(
                                old.disconnect,
                                HOST_PARTICIPANT_ID,
                                connection_id=self._connection_id,
                            )
                finally:
                    self._record = None
                    self._attached_sid = None

    def _claim_lost(self) -> bool:
        return (
            self._record is not None
            and self._attached_sid is not None
            and not connection_holds(
                record_hub_key(self._project), HOST_PARTICIPANT_ID, self._connection_id
            )
        )

    async def attach(self) -> None:
        async with self._lock:
            participant = self._ports.participant
            if not self._can_run():
                return
            try:
                session_id = await participant.run_in_threadpool(
                    RecordSessionService.started_session_id, self._project, self._attached_sid
                )
            except WorkspaceQuiescingError:
                return
            if (
                self._record is not None
                and self._attached_sid == session_id
                and session_id
                and not self._claim_lost()
            ):
                return
            if self._record is not None:
                await self.detach()
            if not session_id:
                if not self._no_room_sent:
                    self._no_room_sent = True
                    await self._ports.send({"type": "Snapshot", "snapshot": None})
                return
            if time.monotonic() < self._fail_until or not self._can_run():
                return
            try:
                pending = await participant.run_in_threadpool(
                    RecordSessionService, self._project, session_id=session_id
                )
            except WorkspaceQuiescingError:
                return
            self._queue = self._hub.subscribe(record_hub_key(self._project), self._loop)
            try:
                echo, snapshot = await participant.run_in_threadpool(
                    pending.join,
                    role="host",
                    display_name=self._label or "Host",
                    client_id=f"record-join:{self._client_id}",
                    connection_id=self._connection_id,
                )
                self._record = pending
                self._attached_sid = session_id
                self._failed_sid = None
                await self._ports.send(_record_echo_frame(self._client_id, echo, snapshot))
                await self._ports.send({"type": "Snapshot", "snapshot": snapshot})
                self._ports.tasks.spawn(self._ports.pump(self._queue))
            except (RecordRoomChangedError, WorkspaceQuiescingError):
                await self.detach()
            except (
                RecordStateError,
                RecordAuthzError,
                RoomFullError,
                LeaseInUseError,
                ValueError,
                OSError,
            ) as exc:
                await self.detach()
                self._failed_sid = session_id
                self._fail_until = time.monotonic() + 1.0
                await self._ports.send(_attach_failed_frame(exc))

    async def watch(self) -> None:
        participant = self._ports.participant
        while not self._ports.is_closed() and self._can_run():
            if await participant.sleep_or_drain(self._poll_interval):
                return
            sid: str | None = None
            try:
                sid = await participant.run_in_threadpool(
                    RecordSessionService.started_session_id, self._project, self._attached_sid
                )
                if (sid != self._attached_sid or self._claim_lost()) and (
                    not sid or sid != self._failed_sid
                ):
                    await self.attach()
                self._watch_failure_sent = False
            except asyncio.CancelledError:
                raise
            except WorkspaceQuiescingError:
                return
            except Exception as exc:
                log.exception("record session watch failed client_id=%s", self._client_id)
                if sid:
                    self._failed_sid = sid
                    async with self._lock:
                        await self.detach()
                if not self._watch_failure_sent:
                    self._watch_failure_sent = True
                    await self._ports.send(_attach_failed_frame(exc))

    async def handle_message(self, message: dict[str, Any], seq: int) -> int:
        record = self._record
        if record is None:
            return seq
        try:
            echo, next_seq = await self._ports.participant.run_in_threadpool(
                route_record_ws_message,
                record,
                message,
                client_id=self._client_id,
                role="host",
                participant_id=HOST_PARTICIPANT_ID,
                seq=seq,
                connection_id=self._connection_id,
            )
            await self._ports.send({**echo, "client_id": self._client_id})
        except RecordAuthzError as exc:
            await self._ports.send({"type": "Error", "code": "forbidden", "detail": str(exc)})
            return seq
        except (RecordStateError, RoomFullError, ValueError) as exc:
            await self._ports.send({"type": "Error", "code": "invalid_state", "detail": str(exc)})
            return seq
        return next_seq
