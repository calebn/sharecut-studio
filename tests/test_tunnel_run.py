"""Coverage for TunnelClient.run and run_tunnel_sync (mocked websockets)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import ClassVar
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import websockets

from podcast_mcp.services.collaboration.tunnel import (
    RelayConfig,
    TunnelClient,
    run_tunnel_sync,
)
from podcast_mcp.util.ws_delivery import TextWsStream, WsFrameQueue


class _FakeWs:
    def __init__(self, incoming: list[dict]) -> None:
        self._incoming = list(incoming)
        self.sent: list[dict] = []

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def recv(self) -> str:
        if not self._incoming:
            raise asyncio.CancelledError()
        return json.dumps(self._incoming.pop(0))

    async def __aenter__(self) -> _FakeWs:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


@pytest.mark.asyncio
async def test_run_hello_register_http_ping_error():
    cfg = RelayConfig(host_token="tok", host_id="hid")
    client = TunnelClient(cfg, project_path=None)

    fake = _FakeWs(
        [
            {"type": "hello", "ok": True, "host_id": "hid"},
            {"type": "register", "ok": True, "share_count": 0},
            {
                "type": "http",
                "id": "r1",
                "method": "GET",
                "path": "r/",
                "query": "",
                "headers": {},
                "share_token": "s",
                "body_b64": "",
            },
            {"type": "ping"},
            {"type": "error", "detail": "boom"},
            {"type": "unknown"},
        ]
    )

    class _Resp:
        status_code = 200
        headers: ClassVar[dict[str, str]] = {"content-type": "text/plain"}

        async def aread(self) -> bytes:
            return b"ok"

        async def aiter_bytes(self, chunk_size: int = 65536):
            yield b"ok"

        async def aiter_raw(self, chunk_size: int = 65536):
            yield b"ok"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    mock_http = AsyncMock()
    mock_http.stream = MagicMock(return_value=_Resp())
    mock_http.__aenter__ = AsyncMock(return_value=mock_http)
    mock_http.__aexit__ = AsyncMock(return_value=None)

    with (
        patch("websockets.connect", return_value=fake),
        patch("httpx.AsyncClient", return_value=mock_http),
        pytest.raises(asyncio.CancelledError),
    ):
        await client.run(max_attempts=1)

    # The relay ends the session before the in-flight HTTP proxy can finish.
    # Cleanup cancels it rather than sending through the closed relay socket.
    types = [m["type"] for m in fake.sent]
    assert types[0] == "hello"
    assert types[1] == "register"
    assert "http_response" not in types
    assert "pong" in types


@pytest.mark.asyncio
async def test_dispatch_cancels_and_awaits_all_proxies_on_disconnect():
    cfg = RelayConfig(host_token="tok", host_id="hid")
    client = TunnelClient(cfg)
    started: set[str] = set()
    stopped: set[str] = set()
    http_started = asyncio.Event()
    ws_ready = asyncio.Event()

    async def http_proxy(_http, _raw, *, send):
        started.add("http")
        http_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.add("http")

    async def ws_proxy(_raw, _stream, *, send, streams):
        started.add("ws")
        streams["stream"] = TextWsStream(queue=WsFrameQueue(len, maxsize=1, max_bytes=100))
        streams["stream"].queue.put_nowait("old")
        nonlocal_streams.append(streams)
        ws_ready.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.add("ws")

    nonlocal_streams: list[dict[str, TextWsStream]] = []
    client._proxy_http = http_proxy  # type: ignore[method-assign]
    client._proxy_ws = ws_proxy  # type: ignore[method-assign]

    class DisconnectWs:
        def __init__(self):
            self.messages = iter(
                [
                    {"type": "http", "id": "request"},
                    {"type": "ws_open", "id": "stream"},
                    {"type": "ws_data", "id": "stream", "text": "queued"},
                ]
            )

        async def recv(self):
            try:
                result = next(self.messages)
            except StopIteration:
                raise ConnectionError("relay dropped") from None
            if result["type"] == "ws_open":
                await asyncio.wait_for(http_started.wait(), timeout=5)
            elif result["type"] == "ws_data":
                await asyncio.wait_for(ws_ready.wait(), timeout=5)
            return json.dumps(result)

    with pytest.raises(ConnectionError, match="relay dropped"):
        await client._serve_messages(DisconnectWs(), object(), AsyncMock())

    assert started == stopped == {"http", "ws"}
    assert len(nonlocal_streams) == 1
    assert nonlocal_streams[0] == {}


@pytest.mark.asyncio
async def test_relay_disconnect_awaits_nested_websocket_pumps():
    import websockets

    client = TunnelClient(RelayConfig(local_gui_url="http://127.0.0.1:8765"))
    up_started = asyncio.Event()
    down_started = asyncio.Event()
    stopped: set[str] = set()

    class LocalWs:
        def __aiter__(self):
            return self.frames()

        async def frames(self):
            up_started.set()
            try:
                await asyncio.Event().wait()
                yield "unreachable"
            finally:
                stopped.add("up")

        async def send(self, _text):
            down_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.add("down")

    class LocalContext:
        async def __aenter__(self):
            return LocalWs()

        async def __aexit__(self, *_args):
            assert stopped == {"up", "down"}

    class RelayWs:
        def __init__(self):
            self.calls = 0

        async def recv(self):
            self.calls += 1
            if self.calls == 1:
                return json.dumps(
                    {
                        "type": "ws_open",
                        "id": "stream",
                        "path": "api/review/daw/ws",
                        "share_token": "tok",
                    }
                )
            if self.calls == 2:
                await up_started.wait()
                return json.dumps({"type": "ws_data", "id": "stream", "text": "payload"})
            await down_started.wait()
            raise ConnectionError("relay dropped")

    with patch.object(websockets, "connect", return_value=LocalContext()):
        with pytest.raises(ConnectionError, match="relay dropped"):
            await client._serve_messages(RelayWs(), object(), AsyncMock())

    assert stopped == {"up", "down"}


@pytest.mark.asyncio
async def test_run_rejects_bad_hello():
    cfg = RelayConfig(host_token="tok")
    client = TunnelClient(cfg)
    fake = _FakeWs([{"type": "hello", "ok": False, "detail": "nope"}])
    with patch("websockets.connect", return_value=fake):
        with pytest.raises(RuntimeError, match="rejected"):
            await client.run(max_attempts=1)


@pytest.mark.asyncio
async def test_run_reconnects_after_disconnect():
    cfg = RelayConfig(host_token="tok", host_id="hid")
    client = TunnelClient(cfg, project_path=None)
    connects: list[_FakeWs] = []

    def _connect(*_a, **_k):
        n = len(connects)
        if n == 0:
            fake = _FakeWs(
                [
                    {"type": "hello", "ok": True, "host_id": "hid"},
                    {"type": "register", "ok": True, "share_count": 0},
                ]
            )

            async def _recv_fail() -> str:
                if fake._incoming:
                    return json.dumps(fake._incoming.pop(0))
                raise ConnectionError("relay dropped")

            fake.recv = _recv_fail  # type: ignore[method-assign]
            connects.append(fake)
            return fake
        fake = _FakeWs(
            [
                {"type": "hello", "ok": True, "host_id": "hid"},
                {"type": "register", "ok": True, "share_count": 0},
            ]
        )
        connects.append(fake)
        return fake

    with (
        patch("websockets.connect", side_effect=_connect),
        patch("httpx.AsyncClient") as mock_http_cls,
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        mock_http = AsyncMock()
        mock_http.__aenter__ = AsyncMock(return_value=mock_http)
        mock_http.__aexit__ = AsyncMock(return_value=None)
        mock_http_cls.return_value = mock_http
        with pytest.raises(asyncio.CancelledError):
            await client.run(max_attempts=2, initial_delay_sec=0.01)

    assert len(connects) == 2
    assert any(m["type"] == "hello" for m in connects[0].sent)
    assert any(m["type"] == "register" for m in connects[0].sent)
    assert any(m["type"] == "hello" for m in connects[1].sent)
    assert any(m["type"] == "register" for m in connects[1].sent)


@pytest.mark.asyncio
async def test_run_reconnects_after_clean_session_end():
    cfg = RelayConfig(host_token="tok", host_id="hid")
    client = TunnelClient(cfg)
    calls = {"n": 0}

    async def _once(_self: TunnelClient) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            return
        raise asyncio.CancelledError()

    with (
        patch.object(TunnelClient, "_run_once", _once),
        patch("asyncio.sleep", new_callable=AsyncMock),
        pytest.raises(asyncio.CancelledError),
    ):
        await client.run(max_attempts=2, initial_delay_sec=0.01)
    assert calls["n"] == 2


def test_notify_document_changed_oserror(tmp_path: Path):
    from podcast_mcp.services.document_sync.service import notify_document_changed

    missing = tmp_path / "nope.project.json"
    notify_document_changed(missing)  # best-effort; must not raise


def test_run_tunnel_sync_wires_config(tmp_path: Path):
    cfg_path = tmp_path / "relay.yaml"
    cfg_path.write_text("relay_url: ws://x/tunnel\nhost_token: t\n", encoding="utf-8")

    async def fake_run(self):
        return None

    with patch.object(TunnelClient, "run", fake_run):
        run_tunnel_sync(
            project_path=None,
            relay_url="wss://override.example/tunnel",
            host_token="ht",
            local_gui_url="http://127.0.0.1:9999",
            config_path=cfg_path,
        )


def test_build_shares_load_error(tmp_path: Path):
    bad = tmp_path / "missing.json"
    cfg = RelayConfig()
    client = TunnelClient(cfg, project_path=bad)
    assert client._build_shares() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("code,reason", [(1013, "guest backlog full"), (4403, "🙂" * 100)])
async def test_relay_close_details_reach_local_gui_socket(code, reason):
    import websockets

    client = TunnelClient(RelayConfig(local_gui_url="http://127.0.0.1:8765"))
    started = asyncio.Event()
    closed = asyncio.Event()
    local_closes: list[tuple[int, str]] = []
    sent: list[dict] = []

    class LocalWs:
        def __aiter__(self):
            return self.frames()

        async def frames(self):
            started.set()
            await asyncio.Event().wait()
            yield "unreachable"

        async def send(self, _text):
            raise AssertionError("close frame is not application data")

        async def close(self, *, code, reason):
            local_closes.append((code, reason))
            closed.set()

    class LocalContext:
        async def __aenter__(self):
            return LocalWs()

        async def __aexit__(self, *_args):
            return False

    class RelayWs:
        calls = 0

        async def recv(self):
            self.calls += 1
            if self.calls == 1:
                return json.dumps(
                    {
                        "type": "ws_open",
                        "id": "stream",
                        "path": "api/review/daw/ws",
                        "share_token": "tok",
                    }
                )
            if self.calls == 2:
                await started.wait()
                return json.dumps(
                    {"type": "ws_close", "id": "stream", "code": code, "reason": reason}
                )
            await closed.wait()
            raise ConnectionError("relay dropped")

    async def send(payload):
        sent.append(payload)

    with patch.object(websockets, "connect", return_value=LocalContext()):
        with pytest.raises(ConnectionError, match="relay dropped"):
            await asyncio.wait_for(client._serve_messages(RelayWs(), object(), send), 1)
    expected_reason = reason.encode("utf-8")[:120].decode("utf-8", errors="ignore")
    assert local_closes == [(code, expected_reason)]
    assert sent == [{"type": "ws_close", "id": "stream", "code": code, "reason": expected_reason}]


@pytest.mark.asyncio
async def test_a_guests_first_frame_read_before_its_bridge_runs_reaches_the_studio() -> None:
    """The relay sends ``ws_open`` and then the page's Join, so both can be read before the
    stream's task has run once."""
    client = TunnelClient(RelayConfig(local_gui_url="http://127.0.0.1:8765"))
    received: list[str] = []
    delivered = asyncio.Event()

    class LocalWs:
        def __aiter__(self):
            return self

        async def __anext__(self):
            await asyncio.Event().wait()

        async def send(self, text: str) -> None:
            received.append(text)
            delivered.set()

    class LocalContext:
        async def __aenter__(self):
            return LocalWs()

        async def __aexit__(self, *_args):
            return False

    class RelayWs:
        def __init__(self):
            self.pending = [
                {"type": "ws_open", "id": "stream", "path": "api/rec/ws", "share_token": "tok"},
                {"type": "ws_data", "id": "stream", "text": "join"},
            ]

        async def recv(self):
            # No await for a waiting frame, as a socket with both already buffered.
            if self.pending:
                return json.dumps(self.pending.pop(0))
            await asyncio.wait_for(delivered.wait(), 1)
            raise ConnectionError("relay dropped")

    with patch.object(websockets, "connect", return_value=LocalContext()):
        with pytest.raises((ConnectionError, TimeoutError)):
            await client._serve_messages(RelayWs(), object(), AsyncMock())

    assert received == ["join"]
