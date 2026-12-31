"""Guest websocket bridge: review DAW and recording sockets relayed over the host tunnel."""

from __future__ import annotations

import asyncio
import contextlib
import re
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from podcast_mcp.util.rate_limit import Spend, allow_all
from podcast_mcp.util.relay_protocol.protocol import RECORD_LEFT_CLOSE_CODE, msg, new_id
from podcast_mcp.util.ws_delivery import SerializedWsWriter
from podcast_mcp.util.ws_delivery import TextWsStream as GuestWsStream
from podcast_mcp.util.ws_limits import (
    GUEST_FRAME_MAX_BYTES,
    RECORD_GUEST_FRAME_MAX_BYTES,
    RECORD_SIGNAL_FRAME_MAX_BYTES,
)
from podcast_relay.limits import (
    get_relay_limiters,
    is_presence_ws_text,
    relay_rate_limit_enabled,
)
from podcast_relay.recording import can_record
from podcast_relay.state import (
    RelayState,
    TunnelSession,
    close_relay_guest_stream,
    queued_bytes,
)

# Anything but printable ASCII. A browser's JSON never holds a raw control character, and SDP is
# ASCII, so a large record frame with one is no browser's (each would take six bytes queued).
_NOT_PRINTABLE = re.compile(r"[^\x20-\x7e]")
GUEST_STALL_TIMEOUT_S = 60.0
READ_AHEAD_FRAMES = 64
READ_AHEAD_CHARS = 64 * 1024


class _GuestInbox:
    def __init__(self, websocket: WebSocket) -> None:
        self.gone = asyncio.Event()
        self.left = False
        self._frames: asyncio.Queue[str | Exception] = asyncio.Queue()
        self._chars = 0
        self._room = asyncio.Event()
        self._reading = asyncio.create_task(self._read(websocket))

    async def _read(self, websocket: WebSocket) -> None:
        while True:
            while self._frames.qsize() >= READ_AHEAD_FRAMES or self._chars >= READ_AHEAD_CHARS:
                self._room.clear()
                await self._room.wait()
            try:
                text = await websocket.receive_text()
            except Exception as exc:
                if isinstance(exc, WebSocketDisconnect):
                    self.left = exc.code == RECORD_LEFT_CLOSE_CODE
                self._frames.put_nowait(exc)
                self.gone.set()
                return
            self._chars += len(text)
            self._frames.put_nowait(text)

    async def receive_text(self) -> str:
        item = await self._frames.get()
        if isinstance(item, Exception):
            raise item
        self._chars -= len(item)
        self._room.set()
        return item

    def stop(self) -> None:
        self._reading.cancel()


async def _admit(
    session: TunnelSession,
    frame: dict[str, Any],
    size: int,
    link: str,
    stream: GuestWsStream,
    inbox: _GuestInbox,
) -> bool:
    if session.enqueue_guest_frame(frame, size, link):
        return True
    room = asyncio.create_task(session.guest_frame_room(frame, size, link))
    closed = asyncio.create_task(stream.closed.wait())
    gone = asyncio.create_task(inbox.gone.wait())
    try:
        await asyncio.wait(
            {room, closed, gone},
            timeout=GUEST_STALL_TIMEOUT_S,
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        room.cancel()
        closed.cancel()
        gone.cancel()
        await asyncio.gather(room, closed, gone, return_exceptions=True)
    return not room.cancelled() and room.result()


async def bridge_guest_ws(
    state: RelayState,
    websocket: WebSocket,
    token: str,
    *,
    path: str,
    required_cap: str,
    max_frame_bytes: int = GUEST_FRAME_MAX_BYTES,
    printable_over: int | None = None,
    record: bool = False,
) -> None:
    """Bridge a guest WS through the host tunnel (text frames only).

    The query string rides in ``ws_open`` as it does in ``http`` frames, so the host sees the
    guest's ``client_id`` and ``name``. A frame over ``printable_over`` bytes must be printable
    ASCII. A ``record`` socket has the record link's own socket gate and message bucket, and
    each of its frames also spends its queued bytes from the link's ``ws_record_bytes`` budget.
    """

    async def _reject(code: int, reason: str) -> None:
        await websocket.accept()
        await websocket.close(code=code, reason=reason[:120])

    session = state.tunnel_for_token(token)
    if session is None:
        await _reject(1013, "host offline")
        return
    caps = session.capabilities.get(token) or []
    if caps and required_cap not in caps:
        await _reject(4403, f"share does not allow {required_cap}")
        return

    meter = session.meter
    past_caps = record and can_record(caps)
    if meter is not None and can_record(caps) and not record:
        await _reject(4403, "share is for recording only")
        return
    if meter is not None and meter.exhausted() and not past_caps:
        await state.notify_limit(session)
        await _reject(1013, "sharing paused")
        return

    gate = None
    if relay_rate_limit_enabled():
        lim = get_relay_limiters()
        wanted = lim.ws_record_concurrent if record else lim.ws_concurrent
        if not wanted.try_enter(token).allowed:
            await _reject(4429, "guest ws concurrency limit")
            return
        gate = wanted

    await websocket.accept()
    if record:
        state.recording_sockets.add(id(websocket))
    stream_id = new_id()
    opened = msg(
        "ws_open",
        id=stream_id,
        path=path,
        query=str(websocket.url.query or ""),
        share_token=token,
    )
    stream = GuestWsStream()
    session.ws_streams[stream_id] = stream
    session.ws_stream_tokens[stream_id] = token
    inbox = _GuestInbox(websocket)
    if not await _admit(session, opened, queued_bytes(opened), token, stream, inbox):
        inbox.stop()
        if not stream.closed.is_set() and not inbox.gone.is_set():
            close_relay_guest_stream(
                stream,
                "relay.guest_backlog_full",
                1013,
                "tunnel busy",
                share_token=token,
                stream_id=stream_id,
                discard=True,
            )
        session.ws_streams.pop(stream_id, None)
        session.ws_stream_tokens.pop(stream_id, None)
        if gate is not None:
            gate.exit(token)
        with contextlib.suppress(Exception):
            await websocket.close(code=stream.close_code, reason=stream.close_reason)
        return

    async def close_guest(code: int, reason: str) -> None:
        await websocket.close(code=code, reason=reason)

    guest_writer = SerializedWsWriter(websocket.send_text, close_guest)
    try:
        loop = asyncio.get_running_loop()
        last_traffic = loop.time()

        async def _pump_to_guest() -> None:
            nonlocal last_traffic
            try:
                while True:
                    text = await stream.queue.get()
                    if text is None:
                        break
                    last_traffic = loop.time()
                    if meter is not None:
                        size = len(text.encode("utf-8"))
                        meter.charge(size)
                        await meter.pace(size)
                    await guest_writer.send(text)
            except TimeoutError:
                close_relay_guest_stream(
                    stream,
                    "relay.pump_to_guest_slow_consumer",
                    1013,
                    "slow consumer",
                    share_token=token,
                    stream_id=stream_id,
                    discard=True,
                )

        pump = asyncio.create_task(_pump_to_guest())
        recv = asyncio.create_task(inbox.receive_text())

        async def close_stream() -> None:
            await stream.closed.wait()
            if stream.close_code == 1000:
                await pump
            await guest_writer.close(stream.close_code, stream.close_reason)

        closing = asyncio.create_task(close_stream())
        try:
            idle = meter.idle_sec if meter is not None and meter.idle_sec > 0 else None
            while True:
                done, _pending = await asyncio.wait(
                    {pump, recv, closing},
                    return_when=asyncio.FIRST_COMPLETED,
                    timeout=None if idle is None else max(0.0, last_traffic + idle - loop.time()),
                )
                if not done:
                    if loop.time() - last_traffic >= (idle or 0.0):
                        await guest_writer.close(1001, "idle")
                        break
                    continue
                if pump in done or closing in done:
                    break
                if recv in done:
                    try:
                        text = recv.result()
                    except WebSocketDisconnect:
                        break
                    except Exception:
                        break
                    frame_bytes = len(text.encode("utf-8"))
                    if frame_bytes > max_frame_bytes:
                        await guest_writer.close(4400, "frame too large")
                        break
                    if (
                        printable_over is not None
                        and frame_bytes > printable_over
                        and _NOT_PRINTABLE.search(text)
                    ):
                        await guest_writer.close(4400, "malformed frame")
                        break
                    last_traffic = loop.time()
                    if meter is not None:
                        meter.charge(frame_bytes)
                        if meter.exhausted():
                            await state.notify_limit(session)
                            if not past_caps:
                                await guest_writer.close(1013, "sharing paused")
                                break
                    data = msg("ws_data", id=stream_id, text=text)
                    size = queued_bytes(data)
                    if relay_rate_limit_enabled():
                        lim = get_relay_limiters()
                        if record:
                            spends = [
                                Spend(lim.ws_record_msg, token),
                                Spend(lim.ws_record_bytes, token, size),
                            ]
                        else:
                            presence = is_presence_ws_text(text)
                            spends = [Spend(lim.ws_presence if presence else lim.ws_msg, token)]
                        if not allow_all(spends).allowed:
                            recv = asyncio.create_task(inbox.receive_text())
                            continue
                    if not await _admit(session, data, size, token, stream, inbox):
                        if stream.closed.is_set():
                            await asyncio.wait({closing})
                            break
                        if inbox.gone.is_set():
                            break
                        # Only this guest goes: the rest of the backlog keeps the tunnel open.
                        close_relay_guest_stream(
                            stream,
                            "relay.guest_backlog_full",
                            1013,
                            "tunnel busy",
                            share_token=token,
                            stream_id=stream_id,
                            discard=True,
                        )
                        break
                    recv = asyncio.create_task(inbox.receive_text())
        finally:
            if not pump.done():
                pump.cancel()
            if not recv.done():
                recv.cancel()
            inbox.stop()
            if not closing.done():
                closing.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await pump
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await recv
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await closing
    finally:
        session.ws_streams.pop(stream_id, None)
        session.ws_stream_tokens.pop(stream_id, None)
        # The relay's own close outranks the guest's Leave.
        left = record and inbox.left and stream.close_code == 1000
        host_code = RECORD_LEFT_CLOSE_CODE if left else stream.close_code
        with contextlib.suppress(Exception):
            await session.enqueue_to_host(
                msg("ws_close", id=stream_id, code=host_code, reason=stream.close_reason),
                link=token,
            )
        with contextlib.suppress(Exception):
            await guest_writer.close(stream.close_code, stream.close_reason)
        if gate is not None:
            gate.exit(token)


def build_guest_ws_router(state: RelayState) -> APIRouter:
    router = APIRouter()

    @router.websocket("/api/review/{token}/daw/ws")
    async def guest_daw_ws(websocket: WebSocket, token: str) -> None:
        await bridge_guest_ws(
            state, websocket, token, path="api/review/daw/ws", required_cap="view"
        )

    @router.websocket("/api/rec/{token}/ws")
    async def record_guest_ws(websocket: WebSocket, token: str) -> None:
        # The largest record frame (a media server `Live` description); the host holds each
        # command to its own limit, every command but Live and Signal to the plain guest one.
        try:
            await bridge_guest_ws(
                state,
                websocket,
                token,
                path="api/rec/ws",
                required_cap="monitor",
                max_frame_bytes=RECORD_GUEST_FRAME_MAX_BYTES,
                printable_over=RECORD_SIGNAL_FRAME_MAX_BYTES,
                record=True,
            )
        finally:
            state.recording_sockets.discard(id(websocket))

    return router
