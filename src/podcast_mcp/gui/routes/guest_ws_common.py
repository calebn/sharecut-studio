"""Shared guest WebSocket admission, accept/reject and share-recheck helpers."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass
from typing import Any

from fastapi import WebSocket
from filelock import Timeout
from starlette.concurrency import run_in_threadpool

from podcast_mcp.gui.routes.guest_errors import guest_ws_error
from podcast_mcp.services.collaboration import lookup_share
from podcast_mcp.services.remote_mcp import get_host_limiters, host_rate_limit_enabled
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.rate_limit import ConcurrencyGate
from podcast_mcp.util.ws_delivery import SerializedWsWriter

log = logging.getLogger(__name__)

GUEST_MALFORMED_LIMIT = 20
GUEST_SHARE_RECHECK_S = 30.0
GUEST_SHARE_RECHECK_ON_FRAME_S = 5.0
GUEST_WS_INVALID_TOKEN_REASON = "invalid or revoked share token"
GUEST_WS_CONCURRENCY_REASON = "guest ws concurrency limit"
GUEST_WS_REVOKED_REASON = "share revoked or expired"
_REVIEW_WS_UNAVAILABLE_CODES = frozenset(
    {
        "frozen_review_view_unavailable",
        "paused_review_view_unavailable",
        "share_sidecar_corrupt",
    }
)


@dataclass(frozen=True)
class GuestWsClose:
    code: int
    reason: str


GuestWsValidation = bool | GuestWsClose


def review_ws_unavailable_close(exc: CodedValueError) -> GuestWsClose | None:
    """Map share-unavailability coded errors to their closing WebSocket frame."""
    if exc.code not in _REVIEW_WS_UNAVAILABLE_CODES:
        return None
    failure = guest_ws_error(exc, logger=log, operation="review availability")
    return GuestWsClose(failure.close_code, failure.close_reason)


async def guest_ws_reject(websocket: WebSocket, code: int, reason: str) -> None:
    """Accept then close so TestClient/ASGI clients do not hang on handshake."""
    await websocket.accept()
    await websocket.close(code=code, reason=reason[:120])


class GuestWsGuard:
    """Write lock, malformed counter, and periodic re-authorization (share guests and the owner ``/api/host/ws``)."""

    def __init__(
        self,
        websocket: WebSocket,
        still_valid: Callable[[], GuestWsValidation],
        *,
        interval: float = GUEST_SHARE_RECHECK_S,
        on_frame: float = GUEST_SHARE_RECHECK_ON_FRAME_S,
        malformed_limit: int = GUEST_MALFORMED_LIMIT,
        send_gate: Callable[[], bool] | None = None,
        revoked_reason: str = GUEST_WS_REVOKED_REASON,
        invalid_frame: Callable[[], Mapping[str, Any] | None] | None = None,
    ) -> None:
        self.websocket = websocket
        self._invalid_frame = invalid_frame
        self._parting: Mapping[str, Any] | None = None
        self._still_valid = still_valid
        self._send_gate = send_gate
        self._revoked_reason = revoked_reason
        self.interval = interval
        self.on_frame = on_frame
        self.malformed_limit = malformed_limit
        self.malformed = 0
        self.last_recheck = time.monotonic()
        self._validation_lock = asyncio.Lock()
        self._validation: GuestWsValidation = True
        self._writer = SerializedWsWriter(self._send_json, websocket.close)

    @property
    def closed(self) -> bool:
        return self._writer.closed

    @property
    def sending(self) -> bool:
        return self._writer.busy

    async def _send_json(self, payload: Mapping[str, Any]) -> None:
        if isinstance(self._validation, GuestWsClose):
            return
        if payload is not self._parting and self._send_gate and not self._send_gate():
            await self._say_why()
            await self.close(4403, "participant removed")
            return
        await self.websocket.send_json(payload)

    async def _say_why(self) -> None:
        """The one frame a socket the gate has shut may still get: why. Nothing of the room."""
        try:
            frame = await self._closing_frame()
            if frame is not None:
                await self.websocket.send_json(frame)
        except Exception:
            log.exception("closing frame failed")

    async def _closing_frame(self) -> Mapping[str, Any] | None:
        if self._invalid_frame is None:
            return None
        return await run_in_threadpool(self._invalid_frame)

    async def send_json(self, payload: Mapping[str, Any]) -> None:
        await self._writer.send(payload)

    async def close(self, code: int, reason: str) -> None:
        await self._writer.close(code, reason)

    async def close_invalid(self, reason: str) -> None:
        if isinstance(self._validation, GuestWsClose):
            await self.close(self._validation.code, self._validation.reason)
            return
        try:
            frame = await self._closing_frame()
            if frame is not None:
                self._parting = frame
                await self.send_json(frame)
        except Exception:
            log.exception("closing frame failed")
        await self.close(4403, reason)

    async def wait_closed(self) -> None:
        await self._writer.wait_closed()

    async def recheck_loop(self) -> None:
        while True:
            await asyncio.sleep(self.interval)
            try:
                valid = await self._validate(force=True)
            except sqlite3.Error:
                # Ending here would leave a silent guest on a link that ends later. A guest who
                # sends something is still turned away by the same error.
                log.warning("could not recheck a link; asking again", exc_info=True)
                continue
            if not valid:
                await self.close_invalid(self._revoked_reason)
                return

    async def _validate(self, *, force: bool = False) -> bool:
        async with self._validation_lock:
            if self._validation is True and (
                force or time.monotonic() - self.last_recheck >= self.on_frame
            ):
                try:
                    self._validation = await run_in_threadpool(self._still_valid)
                except Timeout:
                    return True  # The project was busy, which says nothing of the link: ask again.
                self.last_recheck = time.monotonic()
            return self._validation is True

    async def share_ok_on_frame(self) -> bool:
        return await self._validate()

    def note_malformed(self) -> bool:
        """Increment; return True when the connection should close."""
        self.malformed += 1
        return self.malformed > self.malformed_limit


async def guest_ws_share_row(
    websocket: WebSocket, token: str, *, kind: str
) -> Mapping[str, Any] | None:
    """Resolve the share row, or reject ``4403`` and return ``None``.

    Unknown, revoked, expired and wrong-kind tokens all raise ``KeyError`` in
    ``lookup_share``, so every guest socket rejects them identically here.
    """
    try:
        return await run_in_threadpool(lookup_share, token, kind=kind)
    except KeyError:
        await guest_ws_reject(websocket, 4403, GUEST_WS_INVALID_TOKEN_REASON)
        return None


class WsTaskSet:
    """Background tasks for one GUI WebSocket: ``spawn`` pumps, ``stop`` on teardown.

    Shared by the guest sockets (via ``GuestWsConnection``) and the owner
    ``/api/host/ws`` routes.
    """

    def __init__(self, log_label: str) -> None:
        self._log_label = log_label
        self._tasks: list[asyncio.Task[None]] = []

    def spawn(self, coro: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(coro)
        self._tasks.append(task)
        return task

    async def stop(self) -> None:
        """Cancel and await every spawned task; log (never raise) task failures.

        Every task is awaited to completion first. If the coroutine calling
        ``stop`` is cancelled *while* ``stop`` runs (server shutdown, outer
        cancel), that cancel is re-raised afterwards instead of being swallowed.
        A cancel already delivered before ``stop`` was entered (``stop`` running
        in a ``finally`` that is unwinding it) is left alone: ``stop`` returns
        normally so the caller's original in-flight ``CancelledError`` keeps
        propagating with its identity and message intact. Cancel-scope-based
        runtimes (anyio, used by Starlette's TestClient) only recognize their
        own ``CancelledError`` instance, never a substitute.
        """
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        current = asyncio.current_task()
        entry_cancelling = current.cancelling() if current is not None else 0

        def _cancelled_during_stop() -> bool:
            return current is not None and current.cancelling() > entry_cancelling

        outer_cancel: asyncio.CancelledError | None = None
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError as exc:
                # The child's own cancel (caused by task.cancel() above) is
                # expected; keep only a cancel aimed at *this* coroutine.
                if _cancelled_during_stop():
                    outer_cancel = exc
            except Exception:
                log.exception("%s pump exit", self._log_label)
        if _cancelled_during_stop():
            # A cancel requested during stop() may still be undelivered; catch
            # it here so the real instance is re-raised, not the child's.
            try:
                await asyncio.sleep(0)
            except asyncio.CancelledError as exc:
                outer_cancel = exc
        if outer_cancel is not None:
            raise outer_cancel


class GuestWsConnection:
    """One admitted guest socket: its concurrency slot, guard, and background tasks.

    Lifecycle: ``admit_guest_ws`` -> ``start`` (accept + guard + recheck loop) ->
    ``spawn`` pumps -> ``stop_tasks`` -> endpoint cleanup -> ``release``.
    """

    def __init__(
        self,
        websocket: WebSocket,
        token: str,
        *,
        share_id: str,
        gate: ConcurrencyGate | None,
        log_label: str,
    ) -> None:
        self.websocket = websocket
        self.token = token
        self._gate = gate
        self._tasks = WsTaskSet(f"{log_label} share={share_id}")

    async def start(
        self,
        still_valid: Callable[[], GuestWsValidation],
        *,
        send_gate: Callable[[], bool] | None = None,
        invalid_frame: Callable[[], Mapping[str, Any] | None] | None = None,
    ) -> GuestWsGuard:
        """Accept, build the ``GuestWsGuard`` and start its periodic recheck."""
        await self.websocket.accept()
        guard = GuestWsGuard(
            self.websocket,
            still_valid,
            interval=GUEST_SHARE_RECHECK_S,
            on_frame=GUEST_SHARE_RECHECK_ON_FRAME_S,
            send_gate=send_gate,
            invalid_frame=invalid_frame,
        )
        self.spawn(guard.recheck_loop())
        return guard

    def spawn(self, coro: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        return self._tasks.spawn(coro)

    async def stop_tasks(self) -> None:
        """Cancel and await every spawned task (see ``WsTaskSet.stop``)."""
        await self._tasks.stop()

    def release(self) -> None:
        """Return the concurrency slot (idempotent)."""
        gate, self._gate = self._gate, None
        if gate is not None:
            gate.exit(self.token)


async def admit_guest_ws(
    websocket: WebSocket, token: str, *, share_id: str, log_label: str, record: bool = False
) -> GuestWsConnection | None:
    """Take the link's slot, or reject ``4429`` and return ``None``: ``PODCAST_GUEST_WS_CONCURRENT``,
    or for a ``record`` link ``PODCAST_GUEST_WS_RECORD_CONCURRENT``."""
    gate: ConcurrencyGate | None = None
    if host_rate_limit_enabled():
        limiters = get_host_limiters()
        wanted = limiters.guest_ws_record_concurrent if record else limiters.guest_ws_concurrent
        if not wanted.try_enter(token).allowed:
            await guest_ws_reject(websocket, 4429, GUEST_WS_CONCURRENCY_REASON)
            return None
        gate = wanted
    return GuestWsConnection(websocket, token, share_id=share_id, gate=gate, log_label=log_label)
