from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Generic, TypeVar

from starlette.websockets import WebSocketDisconnect

from podcast_mcp.util.body_limits import relay_ws_max_size

WS_SEND_TIMEOUT_S = 5.0
T = TypeVar("T")


def ws_close_details(code: object, reason: object) -> tuple[int, str]:
    valid = {1000, 1001, 1002, 1003, 1007, 1008, 1009, 1010, 1011, 1012, 1013, 1014}
    text = (
        str(reason or "").encode("utf-8", errors="replace")[:120].decode("utf-8", errors="ignore")
    )
    if isinstance(code, int) and (code in valid or 3000 <= code <= 4999):
        return code, text
    return 1000, text


class SerializedWsWriter(Generic[T]):
    """One connection's write owner. Closing cancels its blocked active write.

    By default a send's deadline includes waiting behind other writes, so one socket's backlog
    counts as a slow consumer. Both ends of the host tunnel pass ``deadline_includes_queue=False``:
    many streams share it, so only the write in progress is timed, and a busy link queues
    writes instead of closing every stream on it.
    """

    def __init__(
        self,
        write: Callable[[T], Awaitable[None]],
        close: Callable[[int, str], Awaitable[None]],
        *,
        timeout: float = WS_SEND_TIMEOUT_S,
        deadline_includes_queue: bool = True,
    ) -> None:
        self._write = write
        self._close = close
        self._timeout = timeout
        self._queue_timeout = timeout if deadline_includes_queue else None
        self._lock = asyncio.Lock()
        self._active: asyncio.Task[object] | None = None
        self._closed = False
        self._close_complete = asyncio.Event()

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    async def send(self, payload: T) -> None:
        try:
            async with asyncio.timeout(self._queue_timeout):
                async with self._lock:
                    if self._closed:
                        return
                    self._active = asyncio.current_task()
                    try:
                        async with asyncio.timeout(self._timeout):
                            await self._write(payload)
                    except WebSocketDisconnect:
                        if not self._closed:
                            self._closed = True
                            self._close_complete.set()
                    finally:
                        self._active = None
        except TimeoutError:
            await self.close(1013, "slow consumer")
            raise

    async def wait_closed(self) -> None:
        """Wait until the initiated close attempt completes, fails, or times out."""
        await self._close_complete.wait()

    async def close(self, code: int, reason: str) -> None:
        if self._closed:
            await self.wait_closed()
            return
        self._closed = True
        active = self._active
        if active is not None and active is not asyncio.current_task():
            active.cancel()
        try:
            async with asyncio.timeout(self._timeout):
                await self._close(*ws_close_details(code, reason))
        except TimeoutError:
            return
        finally:
            self._close_complete.set()


class WsFrameQueue(Generic[T]):
    """A single-consumer queue bounded by frame count and encoded bytes. A frame put with a
    ``key`` counts as that key's until it is taken, so a caller can bound one sender's share."""

    def __init__(
        self,
        frame_bytes: Callable[[T], int],
        *,
        maxsize: int = 256,
        max_bytes: int,
    ) -> None:
        self.maxsize = maxsize
        self.max_bytes = max_bytes
        self._frame_bytes = frame_bytes
        self._queue: asyncio.Queue[tuple[T, int, str] | None] = asyncio.Queue()
        self._held: Counter[str] = Counter()
        self._bytes = 0
        self._closed = False

    @property
    def queued_bytes(self) -> int:
        return self._bytes

    def qsize(self) -> int:
        return self._queue.qsize()

    def empty(self) -> bool:
        return self._queue.empty()

    def full(self) -> bool:
        return self.qsize() >= self.maxsize or self._bytes >= self.max_bytes

    def held_by(self, key: str) -> int:
        """How many queued frames were put with *key*."""
        return self._held[key]

    def _put(self, frame: T, size: int, key: str) -> None:
        self._queue.put_nowait((frame, size, key))
        self._bytes += size
        if key:
            self._held[key] += 1

    def put_nowait(self, frame: T | None, *, key: str = "") -> None:
        if frame is None:
            self.close()
            return
        size = self._frame_bytes(frame)
        if self._closed or self.qsize() >= self.maxsize or self._bytes + size > self.max_bytes:
            raise asyncio.QueueFull
        self._put(frame, size, key)

    async def put(self, frame: T | None) -> None:
        self.put_nowait(frame)

    def put_within(
        self, frame: T, *, maxsize: int, max_bytes: int, size: int | None = None, key: str = ""
    ) -> bool:
        """Queue *frame* only if the queue then stays within these bounds as well as its own.
        ``False`` leaves it out and changes nothing; so does a closed queue. *size* saves measuring
        a frame the caller already measured with the queue's own measure."""
        size = self._frame_bytes(frame) if size is None else size
        if (
            self._closed
            or self.qsize() >= min(maxsize, self.maxsize)
            or self._bytes + size > min(max_bytes, self.max_bytes)
        ):
            return False
        self._put(frame, size, key)
        return True

    def _take(self, item: tuple[T, int, str] | None) -> T | None:
        if item is None:
            return None
        frame, size, key = item
        self._bytes -= size
        if key:
            self._held[key] -= 1
            if not self._held[key]:
                del self._held[key]
        return frame

    async def get(self) -> T | None:
        if self._closed and self.empty():
            return None
        return self._take(await self._queue.get())

    def get_nowait(self) -> T | None:
        if self._closed and self.empty():
            return None
        return self._take(self._queue.get_nowait())

    def close(self, *, discard: bool = False) -> None:
        if discard:
            while not self._queue.empty():
                self._queue.get_nowait()
            self._bytes = 0
            self._held.clear()
        if not self._closed or discard:
            self._closed = True
            self._queue.put_nowait(None)


@dataclass
class TextWsStream:
    """Queued text frames and the terminal reason for a multiplexed stream."""

    queue: WsFrameQueue[str] = field(
        default_factory=lambda: WsFrameQueue(
            lambda frame: len(frame.encode("utf-8")), max_bytes=relay_ws_max_size()
        )
    )
    close_code: int = 1000
    close_reason: str = ""
    closed: asyncio.Event = field(default_factory=asyncio.Event)

    def close(self, code: int = 1000, reason: str = "", *, discard: bool = False) -> None:
        if self.close_code == 1000:
            self.close_code, self.close_reason = ws_close_details(code, reason)
        self.queue.close(discard=discard)
        self.closed.set()
