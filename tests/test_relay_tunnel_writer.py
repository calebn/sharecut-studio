"""The relay's end of the host tunnel: a busy link queues writes instead of closing the tunnel."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import WebSocketDisconnect

from podcast_mcp.util.relay_protocol.protocol import msg
from podcast_mcp.util.ws_delivery import TUNNEL_STALL_TIMEOUT_S, SerializedWsWriter
from podcast_relay.routes.tunnel import build_tunnel_router
from podcast_relay.state import PendingHttp, RelayState, TunnelSession
from podcast_relay.ws_protocol import TRANSPORT_EXTENSION

_CLOSED = object()


class _HostSocket:
    """The host's side of ``/tunnel``: frames to read, and a link that can hold a write."""

    client = None

    def __init__(self) -> None:
        self.incoming: asyncio.Queue[object] = asyncio.Queue()
        self.sent: list[dict[str, Any]] = []
        self.link_free = asyncio.Event()
        self.link_free.set()
        self.write_started = asyncio.Event()
        self.closed: list[tuple[int, str]] = []
        self.got: defaultdict[str, asyncio.Event] = defaultdict(asyncio.Event)

    async def accept(self) -> None:
        return None

    async def receive_json(self) -> Any:
        frame = await self.incoming.get()
        if frame is _CLOSED:
            raise WebSocketDisconnect(1000)
        return frame

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.write_started.set()
        await self.link_free.wait()
        self.sent.append(payload)
        self.got[str(payload.get("type"))].set()

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed.append((code, reason))


def _tunnel_endpoint(state: RelayState):
    (route,) = build_tunnel_router(state).routes
    return route.endpoint  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_the_relay_keeps_reading_host_responses_while_a_write_to_the_host_is_held() -> None:
    state = RelayState({"secret"})
    socket = _HostSocket()
    tunnel = asyncio.create_task(_tunnel_endpoint(state)(socket))
    socket.incoming.put_nowait({"type": "hello", "host_id": "busy", "host_token": "secret"})
    await asyncio.wait_for(socket.got["hello"].wait(), 1)
    session = state.tunnels["busy"]
    pending = PendingHttp()
    session.pending["done"] = pending

    # A large guest request holds the link; meanwhile the host pings and answers another request.
    socket.link_free.clear()
    socket.write_started.clear()
    dispatch = asyncio.create_task(session.send(msg("http", id="upload", body_b64="x" * 1024)))
    await asyncio.wait_for(socket.write_started.wait(), 1)
    socket.incoming.put_nowait({"type": "ping"})
    socket.incoming.put_nowait(
        {"type": "http_response", "id": "done", "status": 200, "headers": {}, "eof": True}
    )

    await asyncio.wait_for(pending.headers_ready.wait(), 1)
    assert pending.status == 200
    assert not dispatch.done()

    socket.link_free.set()
    await asyncio.wait_for(dispatch, 1)
    await asyncio.wait_for(socket.got["pong"].wait(), 1)
    assert [frame["type"] for frame in socket.sent] == ["hello", "http", "pong"]
    assert socket.closed == []

    socket.incoming.put_nowait(_CLOSED)
    await asyncio.wait_for(tunnel, 1)
    assert "busy" not in state.tunnels


@pytest.mark.asyncio
async def test_a_host_that_stops_reading_ends_the_tunnel_quietly_when_replies_back_up() -> None:
    state = RelayState({"secret"})
    socket = _HostSocket()
    tunnel = asyncio.create_task(_tunnel_endpoint(state)(socket))
    socket.incoming.put_nowait({"type": "hello", "host_id": "stuck", "host_token": "secret"})
    await asyncio.wait_for(socket.got["hello"].wait(), 1)
    session = state.tunnels["stuck"]
    socket.link_free.clear()

    for _ in range(session.to_host.maxsize + 2):
        socket.incoming.put_nowait({"type": "ping"})

    await asyncio.wait_for(tunnel, 1)
    assert (1013, "tunnel backlog full") in socket.closed
    assert "stuck" not in state.tunnels


def test_the_relay_judges_the_tunnel_by_what_it_still_has_to_send() -> None:
    socket = _HostSocket()
    unsent, abort = (lambda: 0), (lambda: None)
    socket.scope = {"extensions": {TRANSPORT_EXTENSION: (unsent, abort)}}  # type: ignore[attr-defined]
    with patch("podcast_relay.state.SerializedWsWriter", wraps=SerializedWsWriter) as built:
        TunnelSession(host_id="h", websocket=socket)

    assert built.call_args.kwargs == {
        "timeout": TUNNEL_STALL_TIMEOUT_S,
        "deadline_includes_queue": False,
        "progress": unsent,
        "abort": abort,
    }


@pytest.mark.asyncio
async def test_a_tunnel_the_writer_gives_up_on_is_unregistered_though_the_host_says_nothing() -> (
    None
):
    state = RelayState({"secret"})
    socket = _HostSocket()
    tunnel = asyncio.create_task(_tunnel_endpoint(state)(socket))
    socket.incoming.put_nowait({"type": "hello", "host_id": "wedged", "host_token": "secret"})
    await asyncio.wait_for(socket.got["hello"].wait(), 1)

    await state.tunnels["wedged"].writer.close(1013, "slow consumer")

    await asyncio.wait_for(tunnel, 1)
    assert state.tunnels == {}


@pytest.mark.asyncio
async def test_the_register_ack_reaches_the_host_before_any_guest_request() -> None:
    state = RelayState(set(), allow_open_tunnel=True)
    socket = _HostSocket()
    tunnel = asyncio.create_task(_tunnel_endpoint(state)(socket))
    socket.incoming.put_nowait({"type": "hello", "host_id": "h", "host_token": "x"})
    await asyncio.wait_for(socket.got["hello"].wait(), 1)
    # Let the pump drain once, so it is idle and waiting as on a live tunnel.
    socket.incoming.put_nowait({"type": "ping"})
    await asyncio.wait_for(socket.got["pong"].wait(), 1)
    update_shares = state.update_shares
    dispatched: list[asyncio.Task[None]] = []

    async def routed_then_requested(*args: Any, **kwargs: Any) -> None:
        await update_shares(*args, **kwargs)
        # A guest request that finds the share the moment it is routed.
        session = state.tunnel_for_token("tok")
        assert session is not None
        dispatched.append(asyncio.create_task(session.send(msg("http", id="g"))))

    state.update_shares = routed_then_requested  # type: ignore[method-assign]
    socket.incoming.put_nowait({"type": "register", "shares": [{"token": "tok"}]})
    await asyncio.wait_for(socket.got["http"].wait(), 1)
    await asyncio.wait_for(socket.got["register"].wait(), 1)

    assert [frame["type"] for frame in socket.sent] == ["hello", "pong", "register", "http"]
    socket.incoming.put_nowait(_CLOSED)
    await asyncio.wait_for(tunnel, 1)
    await asyncio.gather(*dispatched)
