"""Bounded relay-to-host queue.

One tunnel carries every link on a host, so each link gets a portion of the bytes and frames and a
small reserve that lets a new link open when the rest is used. The reserve and close frames are
taken even then, so the totals are not hard ceilings.
"""

from __future__ import annotations

import asyncio
from collections import Counter, deque
from collections.abc import Callable
from typing import Any

Frame = dict[str, Any]
Waiter = tuple[Frame, int, "asyncio.Future[bool]"]


class HostBacklog:
    def __init__(
        self,
        frame_bytes: Callable[[Frame], int],
        *,
        guest_bytes: int,
        link_bytes: int,
        reserved_bytes: int,
        guest_frames: int = 4096,
        link_frames: int = 1024,
        reserved_frames: int = 32,
        stream_frames: int = 128,
        control_frames: int = 256,
    ) -> None:
        self._frame_bytes = frame_bytes
        self.guest_bytes = guest_bytes
        self.link_bytes = link_bytes
        self.reserved_bytes = reserved_bytes
        self.guest_frames = guest_frames
        self.link_frames = link_frames
        self.reserved_frames = reserved_frames
        self.stream_frames = stream_frames
        self.maxsize = control_frames
        self._control: deque[tuple[Frame, int]] = deque()
        self._control_bytes = 0
        self._lanes: dict[str, deque[tuple[Frame, int, str]]] = {}
        self._turns: deque[str] = deque()
        self._held: Counter[str] = Counter()
        self._held_bytes: Counter[str] = Counter()
        self._streams: Counter[str] = Counter()
        self._guest_count = 0
        self._guest_total = 0
        self._waiting: dict[str, deque[Waiter]] = {}
        self._ready = asyncio.Event()
        self._closed = False

    @property
    def queued_bytes(self) -> int:
        return self._control_bytes + self._guest_total

    def qsize(self) -> int:
        return len(self._control) + self._guest_count

    def empty(self) -> bool:
        return not self.qsize()

    def put_control(self, frame: Frame) -> None:
        size = self._frame_bytes(frame)
        if (
            self._closed
            or len(self._control) >= self.maxsize
            or self._control_bytes + size > self.guest_bytes
        ):
            raise asyncio.QueueFull
        self._control.append((frame, size))
        self._control_bytes += size
        self._ready.set()

    def put_close(self, frame: Frame, *, link: str) -> None:
        if not self._closed:
            self._push(link, frame, self._frame_bytes(frame), "")

    def try_put(self, frame: Frame, *, link: str, size: int | None = None) -> bool:
        size = self._frame_bytes(frame) if size is None else size
        if self._closed or link in self._waiting or not self._fits(frame, size, link):
            return False
        self._push(link, frame, size, str(frame.get("id") or ""))
        return True

    async def put_when_room(self, frame: Frame, *, link: str, size: int | None = None) -> bool:
        size = self._frame_bytes(frame) if size is None else size
        if self.try_put(frame, link=link, size=size):
            return True
        if self._closed:
            return False
        waiter: Waiter = (frame, size, asyncio.get_running_loop().create_future())
        self._waiting.setdefault(link, deque()).append(waiter)
        try:
            return await waiter[2]
        except asyncio.CancelledError:
            if waiter[2].cancelled():
                raise
            return waiter[2].result()
        finally:
            line = self._waiting.get(link)
            if line is not None and waiter in line:
                line.remove(waiter)
                if not line:
                    del self._waiting[link]
                self._admit_waiting()

    async def get(self) -> Frame | None:
        while self.empty():
            if self._closed:
                return None
            self._ready.clear()
            await self._ready.wait()
        return self._take()

    def get_nowait(self) -> Frame | None:
        if not self.empty():
            return self._take()
        if self._closed:
            return None
        raise asyncio.QueueEmpty

    def close(self, *, discard: bool = False) -> None:
        self._closed = True
        if discard:
            self._control.clear()
            self._lanes.clear()
            self._turns.clear()
            self._held.clear()
            self._held_bytes.clear()
            self._streams.clear()
            self._control_bytes = self._guest_count = self._guest_total = 0
        for line in self._waiting.values():
            for _frame, _size, future in line:
                if not future.done():
                    future.set_result(False)
        self._waiting.clear()
        self._ready.set()

    def _fits(self, frame: Frame, size: int, link: str) -> bool:
        if self._streams[str(frame.get("id") or "")] >= self.stream_frames:
            return False
        held, held_bytes = self._held[link], self._held_bytes[link]
        if held < self.reserved_frames and held_bytes + size <= self.reserved_bytes:
            return True
        if not held and self._guest_total + size <= self.guest_bytes:
            return True
        return (
            held < self.link_frames
            and held_bytes + size <= self.link_bytes
            and self._guest_count < self.guest_frames
            and self._guest_total + size <= self.guest_bytes - self.reserved_bytes
        )

    def _push(self, link: str, frame: Frame, size: int, stream: str) -> None:
        lane = self._lanes.get(link)
        if lane is None:
            lane = self._lanes[link] = deque()
            self._turns.append(link)
        lane.append((frame, size, stream))
        self._held[link] += 1
        self._held_bytes[link] += size
        self._guest_count += 1
        self._guest_total += size
        if stream:
            self._streams[stream] += 1
        self._ready.set()

    def _take(self) -> Frame:
        if self._control:
            frame, size = self._control.popleft()
            self._control_bytes -= size
            return frame
        link = self._turns.popleft()
        lane = self._lanes[link]
        frame, size, stream = lane.popleft()
        if lane:
            self._turns.append(link)
        else:
            del self._lanes[link]
        self._held[link] -= 1
        self._held_bytes[link] -= size
        self._guest_count -= 1
        self._guest_total -= size
        if not self._held[link]:
            del self._held[link], self._held_bytes[link]
        if stream:
            self._streams[stream] -= 1
            if not self._streams[stream]:
                del self._streams[stream]
        self._admit_waiting()
        return frame

    def _admit_waiting(self) -> None:
        admitted = True
        while admitted:
            admitted = False
            for link in list(self._waiting):
                line = self._waiting[link]
                frame, size, future = line[0]
                if future.done() or not self._fits(frame, size, link):
                    continue
                line.popleft()
                del self._waiting[link]
                if line:
                    self._waiting[link] = line
                self._push(link, frame, size, str(frame.get("id") or ""))
                future.set_result(True)
                admitted = True
