"""Event-loop-safe WebSocket quiescence participant for workspace relocation (#5246).

Bridges the synchronous worker-thread ``QuiesceParticipant`` contract
(``request_drain`` / ``wait_drained``) to a running ``asyncio`` event loop without
blocking the event loop on itself or cancelling an in-flight SQLite transaction.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any, ParamSpec, TypeVar

from starlette.concurrency import run_in_threadpool as _starlette_run_in_threadpool

from podcast_mcp.gui.routes.guest_ws_common import GuestWsGuard
from podcast_mcp.services.app import (
    ParticipantRegistration,
    WorkspaceGeneration,
    WorkspaceQuiescingError,
    get_quiescence_coordinator,
    is_workspace_admitting,
)

WS_CLOSE_RELOCATING = 1001
WS_CLOSE_RELOCATING_REASON = "workspace relocating"
WS_CLOSE_BUSY = 1013
WS_CLOSE_BUSY_REASON = "workspace busy"

_P = ParamSpec("_P")
_T = TypeVar("_T")


class WsQuiesceParticipant:
    """Async WebSocket participant in ``WorkspaceQuiescenceCoordinator``."""

    def __init__(
        self,
        *,
        participant_id: str,
        loop: asyncio.AbstractEventLoop,
        pre_drain_check: Callable[[], None] | None = None,
    ) -> None:
        self._participant_id = participant_id
        self._loop = loop
        self._pre_drain_check = pre_drain_check
        self._draining = threading.Event()
        self._drained = threading.Event()
        self._drain_async = asyncio.Event()
        self._in_flight_futures: set[asyncio.Future[Any]] = set()
        self._token: WorkspaceGeneration | None = None
        self._registration: ParticipantRegistration | None = None

    @property
    def participant_id(self) -> str:
        return self._participant_id

    @property
    def token(self) -> WorkspaceGeneration | None:
        return self._token

    @property
    def is_draining(self) -> bool:
        return self._draining.is_set()

    def register(self, workspace: Path | str) -> ParticipantRegistration:
        """Register this socket on ``workspace`` (raises ``WorkspaceQuiescingError`` if busy)."""
        reg = get_quiescence_coordinator().register_participant(workspace, self)
        self._registration = reg
        self._token = reg.token
        return reg

    def is_admitting(self) -> bool:
        """True while this socket's generation is still active and not draining."""
        if self._draining.is_set():
            return False
        token = self._token
        if token is None:
            return True
        return is_workspace_admitting(token.workspace, generation=token.generation)

    def assert_admitted(self) -> None:
        """Raise ``WorkspaceQuiescingError`` if draining or retired."""
        if self.is_admitting():
            return
        token = self._token
        raise WorkspaceQuiescingError(
            workspace=None if token is None else token.workspace,
            generation=None if token is None else token.generation,
        )

    def can_cleanup_presence(self) -> bool:
        """True only when a normal disconnect may delete this socket's presence row."""
        return not self._draining.is_set() and self.is_admitting()

    def check_drain_allowed(self, workspace: Path) -> None:
        """Optional pre-drain refusal hook run before admission flips to ``DRAINING``."""
        del workspace
        if self._pre_drain_check is not None:
            self._pre_drain_check()

    def _assert_not_on_own_loop(self) -> None:
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self._loop:
            raise RuntimeError(
                f"Cannot drain WebSocket participant {self._participant_id!r} from its own event loop thread"
            )

    def request_drain(self, token: WorkspaceGeneration, deadline: float) -> None:
        del token, deadline
        self._assert_not_on_own_loop()
        if self._pre_drain_check is not None:
            self._pre_drain_check()
        self._draining.set()
        try:
            self._loop.call_soon_threadsafe(self._on_drain_on_loop)
        except RuntimeError:
            self._drained.set()

    def _on_drain_on_loop(self) -> None:
        self._drain_async.set()

    def wait_drained(self, token: WorkspaceGeneration, deadline: float) -> bool:
        del token
        self._assert_not_on_own_loop()
        remaining = max(0.0, deadline - time.monotonic())
        return self._drained.wait(timeout=remaining)

    def mark_drained(self) -> None:
        """Unregister and release any waiting ``wait_drained`` caller (idempotent)."""
        reg, self._registration = self._registration, None
        if reg is not None:
            reg.unregister()
        self._drained.set()

    async def receive(self, receive_fn: Callable[[], Coroutine[Any, Any, _T]]) -> _T | None:
        """Await one WebSocket receive, returning ``None`` immediately if drain is signalled."""
        if self._draining.is_set() or self._drain_async.is_set() or not self.is_admitting():
            return None
        recv_task: asyncio.Task[_T] = asyncio.create_task(receive_fn())
        drain_task: asyncio.Task[bool] = asyncio.create_task(self._drain_async.wait())
        try:
            done, _pending = await asyncio.wait(
                {recv_task, drain_task}, return_when=asyncio.FIRST_COMPLETED
            )
        except BaseException:
            for task in (recv_task, drain_task):
                task.cancel()
            with contextlib.suppress(BaseException):
                await asyncio.gather(recv_task, drain_task, return_exceptions=True)
            raise
        if drain_task in done or self._draining.is_set():
            if not recv_task.done():
                recv_task.cancel()
            with contextlib.suppress(BaseException):
                await recv_task
            if not drain_task.done():
                drain_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await drain_task
            return None
        drain_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await drain_task
        return recv_task.result()

    async def sleep_or_drain(self, seconds: float) -> bool:
        """Sleep up to ``seconds``; return ``True`` immediately if drain is signalled."""
        if self._draining.is_set() or self._drain_async.is_set() or not self.is_admitting():
            return True
        try:
            await asyncio.wait_for(self._drain_async.wait(), timeout=seconds)
        except TimeoutError:
            return self._draining.is_set() or not self.is_admitting()
        return True

    def _consume_abandoned_future(self, done_fut: asyncio.Future[Any]) -> None:
        self._in_flight_futures.discard(done_fut)
        if not done_fut.cancelled():
            done_fut.exception()

    async def run_in_threadpool(
        self, func: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs
    ) -> _T:
        """Dispatch ``func`` off-loop while fenced by generation and tracked for drain."""
        self.assert_admitted()
        fut: asyncio.Future[_T] = asyncio.ensure_future(
            _starlette_run_in_threadpool(func, *args, **kwargs)
        )
        self._in_flight_futures.add(fut)
        try:
            return await asyncio.shield(fut)
        finally:
            if fut.done():
                self._in_flight_futures.discard(fut)
            else:
                fut.add_done_callback(self._consume_abandoned_future)

    async def wait_in_flight(self) -> None:
        """Wait until every tracked off-loop worker call has returned cleanly."""
        while self._in_flight_futures:
            pending = list(self._in_flight_futures)
            await asyncio.gather(*pending, return_exceptions=True)

    async def close_for_drain(self, guard: GuestWsGuard | None) -> None:
        """Close the socket with ``1001`` if draining, and wait for any pending close frame."""
        if guard is None:
            return
        if self._draining.is_set() and not guard.closed:
            with contextlib.suppress(Exception):
                await guard.close(WS_CLOSE_RELOCATING, WS_CLOSE_RELOCATING_REASON)
        if guard.closed:
            with contextlib.suppress(Exception):
                await guard.wait_closed()
