from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import WebSocketDisconnect

from podcast_mcp.util.ws_delivery import SerializedWsWriter
from podcast_relay.backlog import HostBacklog
from podcast_relay.routes import guest_ws
from podcast_relay.state import TunnelSession


def _frame(stream: str, text: str = "x", kind: str = "ws_data") -> dict[str, Any]:
    return {"type": kind, "id": stream, "text": text}


def _backlog(**limits: int) -> HostBacklog:
    bounds = {
        "guest_bytes": 400,
        "link_bytes": 200,
        "reserved_bytes": 50,
        "guest_frames": 100,
        "link_frames": 100,
        "reserved_frames": 2,
        "stream_frames": 50,
    }
    return HostBacklog(lambda frame: len(frame["text"]), **(bounds | limits))


async def _start() -> None:
    started = asyncio.get_running_loop().create_future()
    asyncio.get_running_loop().call_soon(started.set_result, None)
    await started


@pytest.mark.asyncio
async def test_a_write_that_keeps_draining_outlives_the_stall_limit() -> None:
    drained = asyncio.Event()
    left = [1000]
    closed: list[tuple[int, str]] = []

    def backlog() -> int:
        left[0] -= 1
        if left[0] == 980:
            drained.set()
        return left[0]

    async def write(_payload: str) -> None:
        await drained.wait()

    async def close(code: int, reason: str) -> None:
        closed.append((code, reason))

    writer = SerializedWsWriter(
        write, close, timeout=0.04, deadline_includes_queue=False, progress=backlog
    )
    await asyncio.wait_for(writer.send("big"), 5)
    assert closed == [] and not writer.closed


@pytest.mark.asyncio
async def test_a_write_that_drains_nothing_is_dropped_and_a_wedged_close_aborts() -> None:
    aborted = asyncio.Event()

    async def write(_payload: str) -> None:
        await asyncio.Event().wait()

    async def close(_code: int, _reason: str) -> None:
        await asyncio.Event().wait()

    writer = SerializedWsWriter(
        write,
        close,
        timeout=0.04,
        deadline_includes_queue=False,
        progress=lambda: 1000,
        abort=aborted.set,
    )
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(writer.send("stuck"), 5)
    assert writer.closed and aborted.is_set()


@pytest.mark.asyncio
async def test_a_link_over_its_share_waits_and_another_link_still_opens() -> None:
    queue = _backlog()
    assert queue.try_put(_frame("a1", "a" * 200), link="a")
    waiting = asyncio.create_task(queue.put_when_room(_frame("a2", "a" * 100), link="a"))
    await _start()
    assert not waiting.done()
    assert queue.try_put(_frame("b1", "b" * 200), link="b")
    assert queue.try_put(_frame("c1", "c" * 50), link="c")
    assert queue.queued_bytes == 450

    assert queue.get_nowait()["id"] == "a1"
    assert await asyncio.wait_for(waiting, 1)


@pytest.mark.asyncio
async def test_links_take_turns_and_each_stream_keeps_its_order() -> None:
    queue = _backlog()
    for n in range(3):
        assert queue.try_put(_frame("a", str(n)), link="a")
    assert queue.try_put(_frame("b", "0"), link="b")
    queue.put_close(_frame("a", "", "ws_close"), link="a")
    queue.put_control({"type": "pong", "text": ""})

    got = [queue.get_nowait() for _ in range(6)]
    assert next(frame["type"] for frame in got) == "pong"
    assert [(f["id"], f["text"]) for f in got[1:]] == [
        ("a", "0"),
        ("b", "0"),
        ("a", "1"),
        ("a", "2"),
        ("a", ""),
    ]


@pytest.mark.asyncio
async def test_a_small_frame_does_not_pass_one_already_waiting_on_its_link() -> None:
    queue = _backlog(reserved_bytes=0, reserved_frames=0)
    assert queue.try_put(_frame("a1", "a" * 150), link="a")
    big = asyncio.create_task(queue.put_when_room(_frame("a2", "a" * 100), link="a"))
    await _start()
    assert not queue.try_put(_frame("a3", "a"), link="a")
    queue.get_nowait()
    assert await asyncio.wait_for(big, 1)
    assert queue.get_nowait()["id"] == "a2"


@pytest.mark.asyncio
async def test_one_socket_holds_no_more_frames_than_a_shipped_host_takes() -> None:
    queue = _backlog(stream_frames=2)
    assert queue.try_put(_frame("s", "1"), link="a")
    assert queue.try_put(_frame("s", "2"), link="a")
    assert not queue.try_put(_frame("s", "3"), link="a")
    assert queue.try_put(_frame("t", "1"), link="a")


@pytest.mark.asyncio
async def test_close_frames_always_fit_and_closing_releases_waiters() -> None:
    queue = _backlog(guest_frames=1, link_frames=1, reserved_frames=0, reserved_bytes=0)
    assert queue.try_put(_frame("a1"), link="a")
    for n in range(300):
        queue.put_close(_frame(f"gone{n}", "", "ws_close"), link="a")
    waiting = asyncio.create_task(queue.put_when_room(_frame("a2"), link="a"))
    await _start()
    queue.close(discard=True)
    assert await asyncio.wait_for(waiting, 1) is False
    assert queue.queued_bytes == 0 and await queue.get() is None


@pytest.mark.asyncio
async def test_a_cancelled_wait_leaves_no_frame_and_frees_its_turn() -> None:
    queue = _backlog(reserved_bytes=0, reserved_frames=0)
    assert queue.try_put(_frame("a1", "a" * 150), link="a")
    big = asyncio.create_task(queue.put_when_room(_frame("a2", "a" * 100), link="a"))
    small = asyncio.create_task(queue.put_when_room(_frame("a3", "a" * 10), link="a"))
    await _start()
    big.cancel()
    assert await asyncio.wait_for(small, 1)
    assert [queue.get_nowait()["id"] for _ in range(queue.qsize())] == ["a1", "a3"]


@pytest.mark.asyncio
async def test_a_wait_cancelled_after_its_frame_was_queued_reports_it_queued() -> None:
    queue = _backlog(reserved_bytes=0, reserved_frames=0)
    assert queue.try_put(_frame("a1", "a" * 150), link="a")
    waiting = asyncio.create_task(queue.put_when_room(_frame("a2", "a" * 100), link="a"))
    await _start()
    queue.get_nowait()
    waiting.cancel()
    assert await waiting is True
    assert queue.get_nowait()["id"] == "a2"


class _GuestSocket:
    def __init__(self) -> None:
        self.url = SimpleNamespace(query="")
        self.inbox: asyncio.Queue[str | None] = asyncio.Queue()
        self.writable = asyncio.Event()
        self.sent: list[str] = []
        self.closed: tuple[int, str] | None = None

    async def accept(self) -> None:
        pass

    async def receive_text(self) -> str:
        text = await self.inbox.get()
        if text is None:
            raise WebSocketDisconnect(1001)
        return text

    async def send_text(self, text: str) -> None:
        await self.writable.wait()
        self.sent.append(text)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed = (code, reason)


async def _until(done: Callable[[], object]) -> None:
    async with asyncio.timeout(5):
        while not done():
            await _start()


def _bridge(monkeypatch: pytest.MonkeyPatch) -> tuple[TunnelSession, _GuestSocket, asyncio.Task]:
    monkeypatch.setattr(guest_ws, "relay_rate_limit_enabled", lambda: False)
    session = TunnelSession(host_id="h", websocket=cast(Any, SimpleNamespace(scope={})))
    session.to_host.stream_frames = 1
    state = cast(Any, SimpleNamespace(tunnel_for_token=lambda _token: session))
    socket = _GuestSocket()
    bridge = guest_ws.bridge_guest_ws(
        state, cast(Any, socket), "tok", path="p", required_cap="view"
    )
    return session, socket, asyncio.create_task(bridge)


@pytest.mark.asyncio
async def test_a_host_close_while_a_guest_frame_waits_still_delivers_the_hosts_frames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session, socket, bridge = _bridge(monkeypatch)
    await _until(lambda: session.ws_streams)
    stream = next(iter(session.ws_streams.values()))
    for n in range(3):
        stream.queue.put_nowait(f"host-{n}")
    socket.inbox.put_nowait("waits")
    await _until(lambda: session.to_host._waiting)
    stream.close(1000, "done")
    await _until(lambda: not session.to_host._waiting)
    for _ in range(50):
        await _start()
    socket.writable.set()
    await asyncio.wait_for(bridge, 5)
    assert socket.sent == ["host-0", "host-1", "host-2"]
    assert socket.closed == (1000, "done")


@pytest.mark.asyncio
@pytest.mark.parametrize("behind", [0, 3])
async def test_a_paused_guest_that_leaves_drops_its_waiting_frame(
    monkeypatch: pytest.MonkeyPatch, behind: int
) -> None:
    session, socket, bridge = _bridge(monkeypatch)
    await _until(lambda: session.ws_streams)
    socket.inbox.put_nowait("waits")
    await _until(lambda: session.to_host._waiting)
    for _ in range(behind):
        socket.inbox.put_nowait("behind")
    socket.inbox.put_nowait(None)
    await asyncio.wait_for(bridge, 5)
    assert not session.to_host._waiting and not session.ws_streams
    frames = [session.to_host.get_nowait() for _ in range(session.to_host.qsize())]
    assert [f["type"] for f in frames if f] == ["ws_open", "ws_close"]


@pytest.mark.asyncio
async def test_a_guest_that_leaves_before_it_could_open_is_not_called_tunnel_busy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(HostBacklog, "_fits", lambda *_args: False)
    session, socket, bridge = _bridge(monkeypatch)
    await _until(lambda: session.to_host._waiting)
    socket.inbox.put_nowait(None)
    await asyncio.wait_for(bridge, 5)
    assert not session.to_host._waiting and not session.ws_streams
    assert socket.closed is None or socket.closed[1] != "tunnel busy"


@pytest.mark.asyncio
async def test_a_paused_guest_is_only_read_a_little_ahead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session, socket, bridge = _bridge(monkeypatch)
    await _until(lambda: session.ws_streams)
    for _ in range(500):
        socket.inbox.put_nowait("x")
    await _until(lambda: session.to_host._waiting)
    for _ in range(500):
        await _start()
    assert socket.inbox.qsize() >= 400
    bridge.cancel()
    await asyncio.gather(bridge, return_exceptions=True)
