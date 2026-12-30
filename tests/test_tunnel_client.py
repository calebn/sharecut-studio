"""Unit tests for TunnelClient - path mapping, config loading, share building."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from tests.polling import until
from tests.record_links import make_project, mint_record_link

from podcast_mcp.services.collaboration.tunnel import (
    RelayConfig,
    TunnelClient,
    _map_local_path,
    _rewrite_share_html,
)
from podcast_mcp.util.proxy_paths import UnsafeProxyPath
from podcast_mcp.util.ws_delivery import TextWsStream

# ---------------------------------------------------------------------------
# _map_local_path
# ---------------------------------------------------------------------------


def test_map_review_root():
    assert _map_local_path("r/", "abc") == "/r/abc"


def test_map_review_assets_to_gui_mount():
    assert _map_local_path("r/assets/foo.js", "abc") == "/assets/foo.js"


def test_map_review_favicon():
    assert _map_local_path("r/favicon.svg", "abc") == "/favicon.svg"


def test_map_review_subpath():
    assert _map_local_path("r/comments", "abc") == "/r/abc/comments"


def test_rewrite_share_html_prefixes_assets():
    html = b'<head></head><script src="/assets/app.js"></script><link href="/favicon.svg">'
    out = _rewrite_share_html(html, "tok").decode()
    assert 'src="/r/tok/assets/app.js"' in out
    assert 'href="/r/tok/favicon.svg"' in out
    assert '<base href="/r/tok/" />' in out


def test_rewrite_share_html_prefixes_relative_vite_assets():
    html = b'<head><script type="module" src="./assets/index.js"></script></head>'
    out = _rewrite_share_html(html, "tok").decode()
    assert '<base href="/r/tok/" />' in out
    assert 'src="/r/tok/assets/index.js"' in out


def test_map_api_review_daw_project():
    assert _map_local_path("api/review/daw/project", "tok") == "/api/review/tok/daw/project"


def test_map_api_review_daw_waveform_status():
    assert (
        _map_local_path("api/review/daw/waveform/status", "tok")
        == "/api/review/tok/daw/waveform/status"
    )


def test_map_api_review_daw_audio():
    assert _map_local_path("api/review/daw/audio", "tok") == "/api/review/tok/daw/audio"


def test_map_api_review_daw_ws():
    assert _map_local_path("api/review/daw/ws", "tok") == "/api/review/tok/daw/ws"


def test_map_api_review_root():
    assert _map_local_path("api/review/", "tok") == "/api/review/tok"


def test_map_api_review_project():
    assert _map_local_path("api/review/project", "tok") == "/api/review/tok/project"


def test_map_mcp_root():
    assert _map_local_path("mcp/", "tok") == "/mcp/tok"


def test_map_mcp_subpath():
    assert _map_local_path("mcp/tools/list", "tok") == "/mcp/tok/tools/list"


def test_map_share_mcp_alias_rewrites_to_api_mcp():
    assert _map_local_path("r/mcp", "tok") == "/mcp/tok/mcp"
    assert _map_local_path("r/mcp/", "tok") == "/mcp/tok/mcp"


def test_map_unknown_prefix_rejected():
    with pytest.raises(UnsafeProxyPath):
        _map_local_path("other/foo", "tok")


@pytest.mark.parametrize(
    ("suffix", "match"),
    [
        # No relay prefix maps to /api/export/*.
        ("api/export/bounce", "unknown proxy prefix"),
        ("api/export/deliverables", "unknown proxy prefix"),
        # Traversal is rejected by the generic guard before prefix mapping.
        ("api/review/../export/bounce", "unsafe proxy path"),
        ("r/../api/export/deliverables", "unsafe proxy path"),
        ("api/review/%2e%2e/%2e%2e/api/export/bounce", "unsafe proxy path"),
    ],
)
def test_map_export_routes_rejected(suffix: str, match: str) -> None:
    """#219: the tunnel never forwards a guest request to host export jobs.

    Plain export suffixes fail prefix mapping and traversal forms fail
    ``assert_safe_proxy_path``. The post-mapping allowlist
    (``assert_allowed_local_gui_path``) is defense in depth and is covered in
    ``tests/test_proxy_paths.py``.
    """
    with pytest.raises(UnsafeProxyPath, match=match):
        _map_local_path(suffix, "tok")


def test_map_local_path_rec_prefixes():
    assert _map_local_path("rec/", "abc") == "/rec/abc"
    assert _map_local_path("rec/assets/foo.js", "abc") == "/assets/foo.js"
    assert _map_local_path("api/rec/bootstrap", "tok") == "/api/rec/tok/bootstrap"
    assert _map_local_path("api/rec/ws", "tok") == "/api/rec/tok/ws"


def test_rewrite_share_html_rec_prefix():
    html = b'<head></head><script src="/assets/app.js"></script>'
    out = _rewrite_share_html(html, "tok", prefix="rec").decode()
    assert 'src="/rec/tok/assets/app.js"' in out
    assert '<base href="/rec/tok/" />' in out


def test_map_rejects_asset_traversal():
    with pytest.raises(UnsafeProxyPath):
        _map_local_path("r/assets/../../api/pipeline/run", "tok")


def test_map_rejects_encoded_dotdot():
    with pytest.raises(UnsafeProxyPath):
        _map_local_path("r/assets/%2e%2e/api/project", "tok")


def test_map_rejects_backslash():
    with pytest.raises(UnsafeProxyPath):
        _map_local_path("r/assets\\..\\api/project", "tok")


def test_map_rejects_review_dotdot_rest():
    with pytest.raises(UnsafeProxyPath):
        _map_local_path("api/review/../../../api/pipeline/run", "tok")


# ---------------------------------------------------------------------------
# TunnelClient._build_shares
# ---------------------------------------------------------------------------


def test_build_shares_no_project():
    cfg = RelayConfig()
    client = TunnelClient(cfg, project_path=None)
    assert client._build_shares() == []


def test_build_shares_with_project(minimal_project, published_share):
    from podcast_mcp.services.collaboration.share_capabilities import DEFAULT_CAPABILITIES

    published_share(capabilities=list(DEFAULT_CAPABILITIES), label="test")

    cfg = RelayConfig()
    tc = TunnelClient(cfg, project_path=minimal_project)
    shares = tc._build_shares()
    assert len(shares) == 1
    assert "token" in shares[0]
    assert shares[0]["capabilities"] == list(DEFAULT_CAPABILITIES)
    assert "mcp" not in shares[0]["capabilities"]


def test_build_shares_skips_revoked(minimal_project, published_share):
    from podcast_mcp.services.collaboration.review_shares import revoke_share
    from podcast_mcp.services.collaboration.share_capabilities import DEFAULT_CAPABILITIES

    ws, _, row = published_share(capabilities=list(DEFAULT_CAPABILITIES), label="test2")
    revoke_share(ws.project, row["token"])

    cfg = RelayConfig()
    tc = TunnelClient(cfg, project_path=minimal_project)
    assert tc._build_shares() == []


# ---------------------------------------------------------------------------
# TunnelClient._proxy_http
# ---------------------------------------------------------------------------


class _StreamResp:
    def __init__(self, status: int, content: bytes, headers: dict[str, str]) -> None:
        self.status_code = status
        self.headers = headers
        self._content = content

    async def aread(self) -> bytes:
        return self._content

    async def aiter_bytes(self, chunk_size: int = 65536):
        data = self._content
        for i in range(0, len(data), chunk_size):
            yield data[i : i + chunk_size]

    async def aiter_raw(self, chunk_size: int = 65536):
        data = self._content
        for i in range(0, len(data), chunk_size):
            yield data[i : i + chunk_size]

    async def __aenter__(self) -> _StreamResp:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


def _stream_client(status: int, content: bytes, headers: dict[str, str]):
    """Build an httpx-like client whose ``.stream`` yields ``content``."""
    resp = _StreamResp(status, content, headers)
    mock_client = AsyncMock()
    mock_client.stream = MagicMock(return_value=resp)
    return mock_client


@pytest.mark.asyncio
async def test_proxy_http_success():
    cfg = RelayConfig(local_gui_url="http://gui.test")
    tc = TunnelClient(cfg)
    sent: list[dict] = []

    async def _send(payload: dict) -> None:
        sent.append(payload)

    await tc._proxy_http(
        _stream_client(200, b'{"ok":true}', {"content-type": "application/json"}),
        {
            "id": "req1",
            "method": "GET",
            "path": "api/review/project",
            "query": "",
            "headers": {},
            "share_token": "tok",
            "body_b64": "",
        },
        send=_send,
    )
    assert sent[0]["type"] == "http_response"
    assert sent[0]["id"] == "req1"
    assert sent[0]["status"] == 200
    assert sent[-1]["eof"] is True


@pytest.mark.asyncio
async def test_proxy_http_strips_gzip_content_length_mismatch():
    """Decoded body must not keep compressed Content-Length (breaks HTTP/2)."""
    import gzip

    plain = b'{"ok":true}'
    raw = gzip.compress(plain)
    cfg = RelayConfig(local_gui_url="http://gui.test")
    tc = TunnelClient(cfg)
    sent: list[dict] = []

    async def _send(payload: dict) -> None:
        sent.append(payload)

    # Mock returns already-decoded body the way httpx aiter_bytes would after
    # reading a gzip response (headers still advertise compressed length).
    await tc._proxy_http(
        _stream_client(
            200,
            plain,
            {
                "content-type": "application/json",
                "content-encoding": "gzip",
                "content-length": str(len(raw)),
            },
        ),
        {
            "id": "gz1",
            "method": "GET",
            "path": "api/review/project",
            "query": "",
            "headers": {"accept-encoding": "gzip"},
            "share_token": "tok",
            "body_b64": "",
        },
        send=_send,
    )
    assert sent[0]["status"] == 200
    hdrs = {k.lower(): v for k, v in sent[0]["headers"].items()}
    assert "content-encoding" not in hdrs
    assert "content-length" not in hdrs
    body = b"".join(base64.b64decode(p["body_b64"]) for p in sent if p.get("body_b64"))
    assert body == plain


@pytest.mark.asyncio
async def test_proxy_http_unsafe_path():
    cfg = RelayConfig(local_gui_url="http://gui.test")
    tc = TunnelClient(cfg)
    sent: list[dict] = []

    async def _send(payload: dict) -> None:
        sent.append(payload)

    await tc._proxy_http(
        AsyncMock(),
        {
            "id": "bad1",
            "method": "GET",
            "path": "other/unsafe",
            "query": "",
            "headers": {},
            "share_token": "tok",
            "body_b64": "",
        },
        send=_send,
    )
    assert len(sent) == 1
    assert sent[0]["type"] == "http_response"
    assert sent[0]["status"] == 400
    assert sent[0]["eof"] is True
    assert b"unsafe proxy path" in base64.b64decode(sent[0]["body_b64"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "malformed",
    [
        {"headers": ["bad"]},
        {"headers": []},
        {"headers": {7: "bad"}},
        {"headers": {"x-test": 7}},
        {"body_b64": "%%%"},
        {"body_b64": 7},
        {"body_b64": None},
    ],
)
async def test_proxy_http_rejects_malformed_relay_payload(malformed):
    client = TunnelClient(RelayConfig())
    http_client = MagicMock()
    sent: list[dict] = []

    async def send(payload: dict) -> None:
        sent.append(payload)

    await client._proxy_http(
        http_client,
        {"id": "r1", "path": "r/", "share_token": "tok", **malformed},
        send=send,
    )
    http_client.stream.assert_not_called()
    assert len(sent) == 1
    assert sent[0]["type"] == "http_response"
    assert sent[0]["status"] == 400
    assert sent[0]["eof"] is True
    assert base64.b64decode(sent[0]["body_b64"]) == b'{"detail":"invalid proxy request"}'


@pytest.mark.asyncio
async def test_proxy_http_does_not_follow_redirects():
    """object storage bypass needs 302 Location to reach the browser unchanged."""
    cfg = RelayConfig(local_gui_url="http://gui.test")
    tc = TunnelClient(cfg)
    sent: list[dict] = []

    async def _send(payload: dict) -> None:
        sent.append(payload)

    client = _stream_client(
        302,
        b"",
        {
            "location": "https://media.example.test/example-bucket/x.mp3",
            "content-length": "0",
        },
    )
    await tc._proxy_http(
        client,
        {
            "id": "redir",
            "method": "GET",
            "path": "api/review/tok/audio",
            "query": "",
            "headers": {},
            "share_token": "tok",
            "body_b64": "",
        },
        send=_send,
    )
    client.stream.assert_called()
    kwargs = client.stream.call_args.kwargs
    assert kwargs.get("follow_redirects") is False
    assert sent[0]["status"] == 302
    assert sent[0]["headers"]["location"] == "https://media.example.test/example-bucket/x.mp3"


@pytest.mark.asyncio
async def test_proxy_http_event_stream_uses_unbuffered_aiter_bytes():
    """SSE frames must not wait for the fixed-size HTTP chunker."""
    cfg = RelayConfig(local_gui_url="http://gui.test")
    tc = TunnelClient(cfg)
    sent: list[dict] = []
    chunk_sizes: list[int | None] = []

    class _SseResp(_StreamResp):
        async def aiter_bytes(self, chunk_size: int | None = None):
            chunk_sizes.append(chunk_size)
            async for piece in super().aiter_bytes(chunk_size or 65536):
                yield piece

    sse = (
        b'event: message\ndata: {"method":"notifications/progress"}\n\n'
        b'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{}}\n\n'
    )
    resp = _SseResp(200, sse, {"content-type": "text/event-stream"})
    mock_client = AsyncMock()
    mock_client.stream = MagicMock(return_value=resp)

    async def _send(payload: dict) -> None:
        sent.append(payload)

    await tc._proxy_http(
        mock_client,
        {
            "id": "sse1",
            "method": "POST",
            "path": "mcp/mcp",
            "query": "",
            "headers": {"accept": "text/event-stream"},
            "share_token": "tok",
            "body_b64": "",
        },
        send=_send,
    )
    assert chunk_sizes == [None]
    assert sent[0]["status"] == 200
    body = b"".join(base64.b64decode(p["body_b64"]) for p in sent if p.get("body_b64"))
    assert b"notifications/progress" in body


@pytest.mark.asyncio
async def test_proxy_http_sends_an_asset_in_frames_one_tunnel_write_can_carry():
    """A big asset goes up in 64 KiB pieces, so no single tunnel write outlasts its deadline."""
    tc = TunnelClient(RelayConfig(local_gui_url="http://gui.test"))
    sent: list[dict] = []

    async def _send(payload: dict) -> None:
        sent.append(payload)

    asset = bytes(range(256)) * 1024
    await tc._proxy_http(
        _stream_client(200, asset, {"content-type": "text/javascript"}),
        {
            "id": "asset",
            "method": "GET",
            "path": "r/assets/index.js",
            "query": "",
            "headers": {},
            "share_token": "tok",
            "body_b64": "",
        },
        send=_send,
    )
    pieces = [base64.b64decode(p["body_b64"]) for p in sent if p.get("body_b64")]
    assert b"".join(pieces) == asset
    assert len(pieces) == 4
    assert max(len(piece) for piece in pieces) == 64 * 1024
    assert sent[-1]["eof"] is True


@pytest.mark.asyncio
async def test_proxy_http_error_returns_502():
    cfg = RelayConfig(local_gui_url="http://gui.test")
    tc = TunnelClient(cfg)
    sent: list[dict] = []

    async def _send(payload: dict) -> None:
        sent.append(payload)

    mock_client = AsyncMock()
    mock_client.stream = MagicMock(side_effect=Exception("connection refused"))

    await tc._proxy_http(
        mock_client,
        {
            "id": "req2",
            "method": "GET",
            "path": "r/",
            "query": "",
            "headers": {},
            "share_token": "tok",
            "body_b64": "",
        },
        send=_send,
    )
    assert sent[0]["status"] == 502
    assert sent[0]["id"] == "req2"
    assert sent[0]["delivery_error"] is False


@pytest.mark.asyncio
async def test_proxy_http_mid_stream_error_marks_delivery_error():
    tc = TunnelClient(RelayConfig(local_gui_url="http://gui.test"))
    sent: list[dict] = []

    async def _send(payload: dict) -> None:
        sent.append(payload)

    resp = MagicMock()
    resp.status_code = 200
    resp.headers = {"content-type": "application/octet-stream"}

    async def _failing_bytes(_size: int = 65536):
        yield b"first-chunk"
        raise RuntimeError("mid-stream failure")

    resp.aiter_bytes = _failing_bytes
    cm = AsyncMock()
    cm.__aenter__.return_value = resp
    mock_client = MagicMock()
    mock_client.stream.return_value = cm

    await tc._proxy_http(
        mock_client,
        {
            "id": "req-mid",
            "method": "GET",
            "path": "r/assets/index.js",
            "query": "",
            "headers": {},
            "share_token": "tok",
            "body_b64": "",
        },
        send=_send,
    )
    assert len(sent) == 2
    assert sent[0]["status"] == 200
    assert sent[0]["eof"] is False
    assert sent[1]["status"] == 502
    assert sent[1]["eof"] is True
    assert sent[1]["delivery_error"] is True


@pytest.mark.asyncio
async def test_proxy_http_rewrites_share_html_assets():
    import base64

    cfg = RelayConfig(local_gui_url="http://gui.test")
    tc = TunnelClient(cfg)
    sent: list[dict] = []

    async def _send(payload: dict) -> None:
        sent.append(payload)

    await tc._proxy_http(
        _stream_client(
            200,
            b'<script src="/assets/app.js"></script>',
            {"content-type": "text/html; charset=utf-8"},
        ),
        {
            "id": "req5",
            "method": "GET",
            "path": "r/",
            "query": "",
            "headers": {},
            "share_token": "tok",
            "body_b64": "",
        },
        send=_send,
    )
    body = base64.b64decode(sent[0]["body_b64"]).decode()
    assert 'src="/r/tok/assets/app.js"' in body


@pytest.mark.asyncio
async def test_proxy_http_strips_forwarded_headers():
    cfg = RelayConfig(local_gui_url="http://gui.test")
    tc = TunnelClient(cfg)
    sent: list[dict] = []

    async def _send(payload: dict) -> None:
        sent.append(payload)

    client = _stream_client(200, b"ok", {"content-type": "text/plain"})

    await tc._proxy_http(
        client,
        {
            "id": "req4",
            "method": "GET",
            "path": "r/",
            "query": "",
            "headers": {
                "accept": "text/html",
                "x-forwarded-proto": "https",
                "x-forwarded-host": "share.example.test",
                "forwarded": "proto=https",
                "host": "share.example.test",
            },
            "share_token": "tok",
            "body_b64": "",
        },
        send=_send,
    )
    assert client.stream.call_args[1]["headers"] == {
        "accept": "text/html",
        "x-sharecut-relayed": "1",
    }
    assert sent


@pytest.mark.asyncio
async def test_proxy_http_replaces_guest_relayed_header():
    """A guest-forged marker is stripped and replaced with the tunnel's own stamp."""
    cfg = RelayConfig(local_gui_url="http://gui.test")
    tc = TunnelClient(cfg)
    sent: list[dict] = []

    async def _send(payload: dict) -> None:
        sent.append(payload)

    client = _stream_client(200, b"ok", {"content-type": "text/plain"})

    await tc._proxy_http(
        client,
        {
            "id": "req4b",
            "method": "GET",
            "path": "r/",
            "query": "",
            "headers": {
                "accept": "*/*",
                "X-Sharecut-Relayed": "0",
            },
            "share_token": "tok",
            "body_b64": "",
        },
        send=_send,
    )
    assert client.stream.call_args[1]["headers"] == {
        "accept": "*/*",
        "x-sharecut-relayed": "1",
    }
    assert sent


@pytest.mark.asyncio
async def test_proxy_http_with_body():
    import base64

    cfg = RelayConfig(local_gui_url="http://gui.test")
    tc = TunnelClient(cfg)
    sent: list[dict] = []

    async def _send(payload: dict) -> None:
        sent.append(payload)

    client = _stream_client(200, b"", {})
    body = base64.b64encode(b'{"body":"data"}').decode("ascii")

    await tc._proxy_http(
        client,
        {
            "id": "req3",
            "method": "POST",
            "path": "api/review/comments",
            "query": "foo=bar",
            "headers": {"content-type": "application/json"},
            "share_token": "tok",
            "body_b64": body,
        },
        send=_send,
    )
    assert sent[0]["status"] == 200
    assert client.stream.call_args[1]["content"] == b'{"body":"data"}'


@pytest.mark.asyncio
async def test_proxy_ws_empty_stream_id():
    client = TunnelClient(RelayConfig())
    sent: list[dict] = []

    async def send(payload: dict) -> None:
        sent.append(payload)

    await client._proxy_ws(
        {"id": "", "path": "api/review/daw/ws", "share_token": "tok"},
        stream=TextWsStream(),
        send=send,
        streams={},
    )
    assert sent == []


@pytest.mark.asyncio
async def test_proxy_ws_unsafe_path():
    client = TunnelClient(RelayConfig())
    sent: list[dict] = []

    async def send(payload: dict) -> None:
        sent.append(payload)

    await client._proxy_ws(
        {
            "id": "sid1",
            "path": "other/unsafe",
            "share_token": "tok",
        },
        stream=TextWsStream(),
        send=send,
        streams={},
    )
    assert sent[0]["type"] == "ws_close"
    assert sent[0]["code"] == 4400


@pytest.mark.asyncio
async def test_proxy_ws_connect_failure_sends_close():
    client = TunnelClient(RelayConfig(local_gui_url="http://127.0.0.1:1"))
    sent: list[dict] = []

    async def send(payload: dict) -> None:
        sent.append(payload)

    streams: dict = {}
    await client._proxy_ws(
        {
            "id": "sid2",
            "path": "api/review/daw/ws",
            "share_token": "tok",
        },
        stream=TextWsStream(),
        send=send,
        streams=streams,
    )
    assert "sid2" not in streams
    assert any(m.get("type") == "ws_close" and m.get("id") == "sid2" for m in sent)


@pytest.mark.asyncio
async def test_proxy_ws_https_base_url_conversion():
    client = TunnelClient(RelayConfig(local_gui_url="https://127.0.0.1:1"))
    sent: list[dict] = []

    async def send(payload: dict) -> None:
        sent.append(payload)

    await client._proxy_ws(
        {
            "id": "sid-https",
            "path": "api/review/daw/ws",
            "share_token": "tok",
        },
        stream=TextWsStream(),
        send=send,
        streams={},
    )
    assert any(m.get("type") == "ws_close" for m in sent)


@pytest.mark.asyncio
async def test_proxy_ws_successful_bridge():
    """Cover the happy-path pump loops with a controlled fake local socket."""
    import asyncio

    import websockets

    client = TunnelClient(RelayConfig(local_gui_url="http://127.0.0.1:8765"))
    sent: list[dict] = []
    first_local_frame_sent = asyncio.Event()

    async def send(payload: dict) -> None:
        sent.append(payload)
        if (
            payload.get("type") == "ws_data"
            and payload.get("id") == "sid-ok"
            and payload.get("text") == '{"ok":true}'
        ):
            first_local_frame_sent.set()

    class _FakeLocal:
        def __init__(self) -> None:
            self.received: list[str] = []
            self._hold = asyncio.Event()

        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            yield '{"ok":true}'
            yield b'{"bin":true}'
            await self._hold.wait()
            return

        async def send(self, text: str) -> None:
            self.received.append(text)
            self._hold.set()

    fake_holder: dict[str, _FakeLocal] = {}

    class _Ctx:
        async def __aenter__(self):
            fake = _FakeLocal()
            fake_holder["ws"] = fake
            return fake

        async def __aexit__(self, *a):
            return False

    with patch.object(websockets, "connect", return_value=_Ctx()):
        stream = TextWsStream()
        streams = {"sid-ok": stream}
        task = asyncio.create_task(
            client._proxy_ws(
                {
                    "id": "sid-ok",
                    "path": "api/review/daw/ws",
                    "share_token": "tok",
                },
                stream=stream,
                send=send,
                streams=streams,
            )
        )
        try:
            await asyncio.wait_for(first_local_frame_sent.wait(), timeout=3.0)
            stream.queue.put_nowait('{"from":"relay"}')
            stream.queue.put_nowait(None)
            await asyncio.wait_for(task, timeout=3.0)
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    texts = [m.get("text") for m in sent if m.get("type") == "ws_data"]
    assert '{"ok":true}' in texts
    assert '{"bin":true}' in texts
    assert fake_holder["ws"].received == ['{"from":"relay"}']
    assert any(m.get("type") == "ws_close" and m.get("id") == "sid-ok" for m in sent)
    assert "sid-ok" not in streams


@pytest.mark.asyncio
async def test_proxy_ws_forwards_local_close_code():
    import websockets

    client = TunnelClient(RelayConfig(local_gui_url="http://127.0.0.1:8765"))
    sent: list[dict] = []

    async def send(payload: dict) -> None:
        sent.append(payload)

    class _FakeLocal:
        close_code = 4403
        close_reason = "participant removed"

        def __aiter__(self):
            return self._frames()

        async def _frames(self):
            if False:
                yield ""

    class _Ctx:
        async def __aenter__(self):
            return _FakeLocal()

        async def __aexit__(self, *args):
            return False

    with patch.object(websockets, "connect", return_value=_Ctx()):
        await client._proxy_ws(
            {"id": "sid-removed", "path": "api/rec/ws", "share_token": "tok"},
            stream=TextWsStream(),
            send=send,
            streams={},
        )
    assert sent[-1] == {
        "type": "ws_close",
        "id": "sid-removed",
        "code": 4403,
        "reason": "participant removed",
    }


@pytest.mark.asyncio
async def test_proxy_ws_stamps_relayed_header():
    import websockets

    client = TunnelClient(RelayConfig(local_gui_url="http://127.0.0.1:8765"))
    sent: list[dict] = []

    async def send(payload: dict) -> None:
        sent.append(payload)

    class _FakeLocal:
        close_code = 1000
        close_reason = ""

        def __aiter__(self):
            return self._frames()

        async def _frames(self):
            if False:
                yield ""

    class _Ctx:
        async def __aenter__(self):
            return _FakeLocal()

        async def __aexit__(self, *args):
            return False

    with patch.object(websockets, "connect", return_value=_Ctx()) as connect:
        await client._proxy_ws(
            {"id": "sid-stamp", "path": "api/rec/ws", "share_token": "tok"},
            stream=TextWsStream(),
            send=send,
            streams={},
        )
    assert connect.call_args.kwargs["additional_headers"] == {"x-sharecut-relayed": "1"}


@pytest.mark.asyncio
async def test_proxy_ws_non_http_base_url():
    client = TunnelClient(RelayConfig(local_gui_url="ws://127.0.0.1:1"))
    sent: list[dict] = []

    async def send(payload: dict) -> None:
        sent.append(payload)

    await client._proxy_ws(
        {
            "id": "sid-ws",
            "path": "api/review/daw/ws",
            "share_token": "tok",
        },
        stream=TextWsStream(),
        send=send,
        streams={},
    )
    assert any(m.get("type") == "ws_close" for m in sent)


@pytest.mark.asyncio
async def test_run_once_ws_dispatch_paths():
    """Drive _run_once through ws_open/data/close + ping/error/unknown."""
    import asyncio
    import json as _json

    import websockets

    client = TunnelClient(RelayConfig(host_token="t", relay_url="ws://relay"))
    messages = [
        {"type": "hello", "ok": True, "host_id": "h"},
        {"type": "register", "ok": True, "share_count": 0},
        {
            "type": "ws_open",
            "id": "s1",
            "path": "api/review/daw/ws",
            "share_token": "tok",
        },
        {"type": "ws_data", "id": "s1", "text": "hello-guest"},
        {
            "type": "ws_close",
            "id": "s1",
            "code": 4001,
            "reason": "relay-requested-close",
        },
        {
            "type": "ws_open",
            "id": "s2",
            "path": "other/bad",
            "share_token": "tok",
        },
        {"type": "ws_data", "id": "missing", "text": "x"},
        {"type": "ws_close", "id": "missing"},
        {"type": "ping"},
        {"type": "error", "detail": "nope"},
        {"type": "weird"},
    ]
    outbox: list[str] = []
    local_entered = asyncio.Event()
    guest_received = asyncio.Event()
    s1_close_sent = asyncio.Event()
    local_close_args: list[tuple[int, str]] = []
    idx = {"i": 0}

    class _FakeLocal:
        def __init__(self) -> None:
            self._done = asyncio.Event()

        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            yield '{"snap":1}'
            await self._done.wait()
            return

        async def send(self, text: str) -> None:
            if text == "hello-guest":
                guest_received.set()

        async def close(self, code: int, reason: str) -> None:
            local_close_args.append((code, reason))
            self._done.set()

    class _LocalCtx:
        def __init__(self) -> None:
            self.local = _FakeLocal()

        async def __aenter__(self):
            local_entered.set()
            return self.local

        async def __aexit__(self, *a):
            return False

    class _RelayWs:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def send(self, data: str) -> None:
            outbox.append(data)
            reply = _json.loads(data)
            if (
                reply.get("type") == "ws_close"
                and reply.get("id") == "s1"
                and reply.get("code") == 4001
                and reply.get("reason") == "relay-requested-close"
            ):
                s1_close_sent.set()

        async def recv(self) -> str:
            i = idx["i"]
            if i >= len(messages):
                raise RuntimeError("test-end")
            idx["i"] = i + 1
            message = messages[i]
            if message.get("type") == "ws_data" and message.get("id") == "s1":
                await asyncio.wait_for(local_entered.wait(), timeout=2)
            elif message.get("type") == "ws_close" and message.get("id") == "s1":
                await asyncio.wait_for(guest_received.wait(), timeout=2)
            elif i == 5:
                await asyncio.wait_for(s1_close_sent.wait(), timeout=2)
            return _json.dumps(message)

    def _connect(url, **kwargs):
        if "relay" in str(url):
            return _RelayWs()
        return _LocalCtx()

    with patch.object(websockets, "connect", side_effect=_connect):
        with pytest.raises(RuntimeError, match="test-end"):
            await asyncio.wait_for(client._run_once(), timeout=5.0)
        assert local_entered.is_set()
        assert guest_received.is_set()
        assert local_close_args == [(4001, "relay-requested-close")]

    joined = "\n".join(outbox)
    assert "hello" in joined
    assert "register" in joined
    assert "pong" in joined
    assert "ws_close" in joined
    assert "snap" in joined or "ws_data" in joined


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "query", "token", "expected"),
    [
        (
            "api/review/daw/ws",
            "client_id=viewer-abc&name=Ada+L",
            "tok",
            "ws://127.0.0.1:8765/api/review/tok/daw/ws?client_id=viewer-abc&name=Ada+L",
        ),
        (
            "api/rec/ws",
            "client_id=prod-1&name=Pat+Q%26A&observe=1",
            "rtok",
            "ws://127.0.0.1:8765/api/rec/rtok/ws?client_id=prod-1&name=Pat+Q%26A&observe=1",
        ),
    ],
    ids=["review", "producer-look-in"],
)
async def test_proxy_ws_forwards_query_to_local_gui(path, query, token, expected):
    import websockets

    client = TunnelClient(RelayConfig(local_gui_url="http://127.0.0.1:8765"))

    async def send(payload: dict) -> None:
        return None

    class _FakeLocal:
        close_code = 1000
        close_reason = ""

        def __aiter__(self):
            return self._frames()

        async def _frames(self):
            if False:
                yield ""

    class _Ctx:
        async def __aenter__(self):
            return _FakeLocal()

        async def __aexit__(self, *args):
            return False

    with patch.object(websockets, "connect", return_value=_Ctx()) as connect:
        await client._proxy_ws(
            {
                "id": "sid-query",
                "path": path,
                "query": query,
                "share_token": token,
            },
            stream=TextWsStream(),
            send=send,
            streams={},
        )
    assert connect.call_args.args[0] == expected


_STORE_YAML = """object_store:
  endpoint_url: https://store.example.test
  region: us-east-1
  bucket: media
  access_key_id: k
  secret_access_key: s
"""


class _LiveRelayWs:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._inbox: asyncio.Queue[str] = asyncio.Queue()
        self._inbox.put_nowait(json.dumps({"type": "hello", "ok": True, "host_id": "h"}))
        self._inbox.put_nowait(json.dumps({"type": "register", "ok": True, "share_count": 1}))

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def recv(self) -> str:
        return await self._inbox.get()

    async def __aenter__(self) -> _LiveRelayWs:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None


@pytest.fixture
def record_project(tmp_workspace: Path) -> Path:
    return make_project(tmp_workspace, "readvertise")


@contextlib.asynccontextmanager
async def _live_session(client: TunnelClient, ws: _LiveRelayWs):
    with (
        patch("websockets.connect", return_value=ws),
        patch("httpx.AsyncClient") as http_cls,
    ):
        http = AsyncMock()
        http.__aenter__ = AsyncMock(return_value=http)
        http.__aexit__ = AsyncMock(return_value=None)
        http_cls.return_value = http
        task = asyncio.create_task(client._run_once())
        try:
            await until(lambda: client._send is not None)
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_tunnel_writer_times_each_write_not_the_queue_behind_it():
    from podcast_mcp.util.ws_delivery import TUNNEL_STALL_TIMEOUT_S, SerializedWsWriter

    client = TunnelClient(RelayConfig(host_token="t", relay_url="ws://relay"))
    with patch(
        "podcast_mcp.services.collaboration.tunnel.SerializedWsWriter", wraps=SerializedWsWriter
    ) as writer_cls:
        relay_ws = _LiveRelayWs()
        relay_ws.transport = SimpleNamespace(get_write_buffer_size=lambda: 0, abort=lambda: None)
        async with _live_session(client, relay_ws):
            pass
    writer_cls.assert_called_once()
    assert writer_cls.call_args.kwargs == {
        "timeout": TUNNEL_STALL_TIMEOUT_S,
        "deadline_includes_queue": False,
        "progress": relay_ws.transport.get_write_buffer_size,
        "abort": relay_ws.transport.abort,
    }


@pytest.mark.asyncio
async def test_readvertise_sends_one_register_on_live_session(record_project):
    path = record_project
    first = mint_record_link(path)
    client = TunnelClient(RelayConfig(host_token="t", relay_url="ws://relay"), path)
    ws = _LiveRelayWs()

    async with _live_session(client, ws):
        assert [m["type"] for m in ws.sent] == ["hello", "register"]
        second = mint_record_link(path)

        assert await client.readvertise(path) is True

    assert len(ws.sent) == 3
    assert ws.sent[2]["type"] == "register"
    assert [share["token"] for share in ws.sent[2]["shares"]] == [first, second]


@pytest.mark.asyncio
async def test_readvertise_sends_the_store_origins_in_effect_now(
    record_project, monkeypatch, tmp_path
):
    config = tmp_path / "relay.yaml"
    monkeypatch.setenv("PODCAST_RELAY_CONFIG", str(config))
    mint_record_link(record_project)
    client = TunnelClient(RelayConfig(host_token="t", relay_url="ws://relay"), record_project)
    ws = _LiveRelayWs()

    async with _live_session(client, ws):
        config.write_text(_STORE_YAML, encoding="utf-8")
        assert await client.readvertise(record_project) is True
        config.write_text("{}", encoding="utf-8")
        assert await client.readvertise(record_project) is True

    assert [m["object_store_origins"] for m in ws.sent[2:]] == [
        ["https://store.example.test"],
        [],
    ]


@pytest.mark.asyncio
async def test_readvertise_sends_nothing_when_the_shares_cannot_be_read(
    record_project, monkeypatch
):
    mint_record_link(record_project)
    client = TunnelClient(RelayConfig(host_token="t", relay_url="ws://relay"), record_project)
    ws = _LiveRelayWs()

    async with _live_session(client, ws):
        monkeypatch.setattr(
            "podcast_mcp.services.collaboration.tunnel.load_project",
            MagicMock(side_effect=OSError("mid-save")),
        )

        assert await client.readvertise(record_project) is False

    assert [m["type"] for m in ws.sent] == ["hello", "register"]


@pytest.mark.asyncio
async def test_readvertise_without_session_returns_false_and_next_connect_uses_new_project(
    record_project, tmp_path
):
    old_path = record_project
    mint_record_link(old_path)
    (tmp_path / "other_ws").mkdir()
    other_path = make_project(tmp_path / "other_ws", "other")
    other_token = mint_record_link(other_path)
    client = TunnelClient(RelayConfig(host_token="t", relay_url="ws://relay"), old_path)

    assert await client.readvertise(other_path) is False

    ws = _LiveRelayWs()
    async with _live_session(client, ws):
        assert [share["token"] for share in ws.sent[1]["shares"]] == [other_token]


@pytest.mark.asyncio
async def test_proxy_http_preserves_identity_body_length():
    tc = TunnelClient(RelayConfig(local_gui_url="http://gui.test"))
    sent: list[dict] = []

    async def send(payload: dict) -> None:
        sent.append(payload)

    await tc._proxy_http(
        _stream_client(200, b"asset", {"content-type": "text/javascript", "content-length": "5"}),
        {"id": "asset", "method": "GET", "path": "r/asset.js", "headers": {}, "share_token": "tok"},
        send=send,
    )
    assert sent[0]["headers"]["content-length"] == "5"
    assert b"".join(base64.b64decode(p["body_b64"]) for p in sent if p.get("body_b64")) == b"asset"
    assert sent[-1]["eof"] is True


@pytest.mark.asyncio
async def test_hello_includes_host_object_store_origins_only_when_configured(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from podcast_mcp.services.collaboration.tunnel import host_object_store_origins

    monkeypatch.setenv("PODCAST_RELAY_CONFIG", str(tmp_path / "missing-relay.yaml"))
    for key in (
        "PODCAST_OBJECT_STORE_ENDPOINT_URL",
        "PODCAST_OBJECT_STORE_REGION",
        "PODCAST_OBJECT_STORE_BUCKET",
        "PODCAST_OBJECT_STORE_ACCESS_KEY_ID",
        "PODCAST_OBJECT_STORE_SECRET_ACCESS_KEY",
        "PODCAST_OBJECT_STORE_CDN_ENDPOINT",
    ):
        monkeypatch.delenv(key, raising=False)

    assert host_object_store_origins() == ()

    ws_plain = _LiveRelayWs()
    client_plain = TunnelClient(RelayConfig(host_token="t", relay_url="ws://relay"))
    async with _live_session(client_plain, ws_plain):
        assert "object_store_origins" not in ws_plain.sent[0]

    monkeypatch.setenv("PODCAST_OBJECT_STORE_ENDPOINT_URL", "https://s3.us-west-2.example.test")
    monkeypatch.setenv("PODCAST_OBJECT_STORE_REGION", "us-west-2")
    monkeypatch.setenv("PODCAST_OBJECT_STORE_BUCKET", "review-media")
    monkeypatch.setenv("PODCAST_OBJECT_STORE_ACCESS_KEY_ID", "access-key")
    monkeypatch.setenv("PODCAST_OBJECT_STORE_SECRET_ACCESS_KEY", "secret-key")
    monkeypatch.setenv("PODCAST_OBJECT_STORE_CDN_ENDPOINT", "https://media.example.test")

    origins = host_object_store_origins()
    assert origins[0] == "https://media.example.test"
    assert len(origins) == 2
    assert "s3.us-west-2.example.test" in origins[1]

    ws_store = _LiveRelayWs()
    client_store = TunnelClient(RelayConfig(host_token="t", relay_url="ws://relay"))
    async with _live_session(client_store, ws_store):
        assert ws_store.sent[0]["object_store_origins"] == list(origins)


@pytest.mark.asyncio
async def test_readvertise_rate_limit_error_sets_and_register_ack_clears_state(record_project):
    mint_record_link(record_project)
    client = TunnelClient(RelayConfig(host_token="t", relay_url="ws://relay"), record_project)
    ws = _LiveRelayWs()

    async with _live_session(client, ws):
        assert client.register_rate_limited is None
        assert await client.readvertise(record_project) is True

        # Unrelated errors must not mark register_rate_limited.
        ws._inbox.put_nowait(json.dumps({"type": "error", "detail": "bad ws", "bucket": "ws_msg"}))
        ws._inbox.put_nowait(
            json.dumps(
                {
                    "type": "error",
                    "detail": "rate limit exceeded",
                    "bucket": "relay_register",
                    "retry_after_sec": 2.5,
                }
            )
        )
        await until(lambda: client.register_rate_limited == (1, 2.5))

        # Starting a new readvertise clears the active rejection while in flight.
        assert await client.readvertise(record_project) is True
        assert client.register_rate_limited is None

        ws._inbox.put_nowait(
            json.dumps(
                {
                    "type": "error",
                    "detail": "rate limit exceeded",
                    "bucket": "relay_register",
                    "retry_after_sec": 1.25,
                }
            )
        )
        await until(lambda: client.register_rate_limited == (2, 1.25))

        # Subsequent register ack clears the rejection and applies updated limits.
        assert await client.readvertise(record_project) is True
        ws._inbox.put_nowait(
            json.dumps({"type": "register", "ok": True, "share_count": 1, "limited": "shares"})
        )
        await until(lambda: client._pending_registers == 0)
        assert client.register_rate_limited is None
        assert client.tracker.status.limits.kind == "shares"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raw_retry", "expected"),
    [
        (None, 0.0),
        ("not-a-number", 0.0),
        (True, 0.0),
        (-3.5, 0.0),
        (float("nan"), 0.0),
        (float("inf"), 0.0),
        (0, 0.0),
        (3, 3.0),
        (1.5, 1.5),
    ],
)
async def test_readvertise_rate_limit_error_sanitizes_retry_after_sec(
    record_project, raw_retry: object, expected: float
):
    mint_record_link(record_project)
    client = TunnelClient(RelayConfig(host_token="t", relay_url="ws://relay"), record_project)
    ws = _LiveRelayWs()

    async with _live_session(client, ws):
        assert await client.readvertise(record_project) is True
        ws._inbox.put_nowait(
            json.dumps(
                {
                    "type": "error",
                    "detail": "rate limit exceeded",
                    "bucket": "relay_register",
                    "retry_after_sec": raw_retry,
                }
            )
        )
        await until(lambda: client.register_rate_limited == (1, expected))


@pytest.mark.asyncio
async def test_readvertise_overlapping_in_flight_ignores_stale_rejection(record_project):
    mint_record_link(record_project)
    client = TunnelClient(RelayConfig(host_token="t", relay_url="ws://relay"), record_project)
    ws = _LiveRelayWs()

    async with _live_session(client, ws):
        assert await client.readvertise(record_project) is True
        assert await client.readvertise(record_project) is True
        assert client._pending_registers == 2

        # First reply is a rejection for the superseded frame; newer frame is still pending.
        ws._inbox.put_nowait(
            json.dumps(
                {
                    "type": "error",
                    "detail": "rate limit exceeded",
                    "bucket": "relay_register",
                    "retry_after_sec": 4.0,
                }
            )
        )
        await until(lambda: client._pending_registers == 1)
        assert client.register_rate_limited is None

        # Second reply is also rejected; now no newer frame is pending.
        ws._inbox.put_nowait(
            json.dumps(
                {
                    "type": "error",
                    "detail": "rate limit exceeded",
                    "bucket": "relay_register",
                    "retry_after_sec": 3.0,
                }
            )
        )
        await until(lambda: client.register_rate_limited == (1, 3.0))


@pytest.mark.asyncio
async def test_readvertise_rate_limit_resets_on_disconnect_and_send_failure(record_project):
    mint_record_link(record_project)
    client = TunnelClient(RelayConfig(host_token="t", relay_url="ws://relay"), record_project)
    ws = _LiveRelayWs()

    async with _live_session(client, ws):
        assert await client.readvertise(record_project) is True
        ws._inbox.put_nowait(
            json.dumps(
                {
                    "type": "error",
                    "detail": "rate limit exceeded",
                    "bucket": "relay_register",
                    "retry_after_sec": 2.0,
                }
            )
        )
        await until(lambda: client.register_rate_limited == (1, 2.0))

        async def _boom(_payload: dict[str, Any]) -> None:
            raise RuntimeError("socket closed")

        client._send = _boom
        with pytest.raises(RuntimeError, match="socket closed"):
            await client.readvertise(record_project)
        assert client._pending_registers == 0

    assert client.register_rate_limited is None
    assert client._pending_registers == 0
    assert client._register_rejection_seq == 1

    # On reconnect, rejection sequence keeps advancing monotonically so supervisor never aliases it.
    ws2 = _LiveRelayWs()
    async with _live_session(client, ws2):
        assert await client.readvertise(record_project) is True
        ws2._inbox.put_nowait(
            json.dumps(
                {
                    "type": "error",
                    "detail": "rate limit exceeded",
                    "bucket": "relay_register",
                    "retry_after_sec": 1.0,
                }
            )
        )
        await until(lambda: client.register_rate_limited == (2, 1.0))
