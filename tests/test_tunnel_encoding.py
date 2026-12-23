"""A compressed answer reaches an online guest compressed, and only a guest who takes it (#6513)."""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import http.client
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi import FastAPI, Request, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse
from tests.relay_live import live_relay

from podcast_mcp.services.collaboration.tunnel import RelayConfig, TunnelClient
from podcast_mcp.services.collaboration.tunnel_http import passes_encoded
from podcast_mcp.services.collaboration.tunnel_status import TunnelPhase, TunnelStatus
from podcast_mcp.util.relay_protocol.protocol import ENCODED_OK
from podcast_mcp.util.relay_protocol.share_claims import attach_share_claims
from podcast_relay.routes import proxy

SCRIPT = b"export const words = ['one', 'two', 'three'];\n" * 9000
PAGE = "<html><head></head><body>" + "<p>Episode</p>" * 400 + "</body></html>"


def _gui() -> FastAPI:
    gui = FastAPI()
    gui.add_middleware(GZipMiddleware, minimum_size=500)

    @gui.get("/assets/app.js")
    async def script(request: Request) -> Response:
        if request.headers.get("range"):
            headers = {"content-range": f"bytes 0-999/{len(SCRIPT)}"}
            return Response(SCRIPT[:1000], 206, headers, "text/javascript")
        return Response(SCRIPT, media_type="text/javascript")

    @gui.get("/r/{token}")
    async def page(token: str) -> HTMLResponse:
        return HTMLResponse(PAGE)

    @gui.get("/api/review/{token}/small")
    async def small(token: str) -> dict[str, bool]:
        return {"ok": True}

    return gui


class _Registered:
    def __init__(self) -> None:
        self.event = asyncio.Event()

    def on_transition(self, status: TunnelStatus) -> None:
        if status.phase is TunnelPhase.CONNECTED and status.share_count == 1:
            self.event.set()

    def on_heartbeat(self, status: TunnelStatus) -> None:
        pass


@contextlib.asynccontextmanager
async def _online(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[str]:
    """The app, its tunnel and the relay, each on a real port; yields the relay's address."""
    with (
        live_relay(monkeypatch, app=_gui()) as gui_base,
        live_relay(monkeypatch) as relay_base,
    ):
        registered = _Registered()
        client = TunnelClient(
            RelayConfig(
                host_token="secret",
                host_id="host-gzip",
                relay_url=f"{relay_base}/tunnel",
                local_gui_url=gui_base.replace("ws://", "http://", 1),
            ),
            listeners=[registered],
        )
        shares = attach_share_claims(
            [{"token": "tok", "capabilities": ["view"]}], host_id="host-gzip", secret="secret"
        )
        monkeypatch.setattr(client, "_build_shares", lambda: shares)
        run = asyncio.create_task(client._run_once())
        try:
            await asyncio.wait_for(registered.event.wait(), timeout=10)
            yield urlsplit(relay_base).netloc
        finally:
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)


def _raw_get(netloc: str, path: str, headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
    """What travels to the guest, with nothing unpacked on the way in."""
    connection = http.client.HTTPConnection(netloc, timeout=10)
    try:
        connection.putrequest("GET", path, skip_accept_encoding=True)
        for name, value in headers.items():
            connection.putheader(name, value)
        connection.endheaders()
        answer = connection.getresponse()
        return answer.status, {k.lower(): v for k, v in answer.getheaders()}, answer.read()
    finally:
        connection.close()


@pytest.mark.asyncio
async def test_a_guest_gets_a_script_compressed_through_the_relay(monkeypatch) -> None:
    async with _online(monkeypatch) as relay:
        status, headers, body = await asyncio.to_thread(
            _raw_get, relay, "/r/tok/assets/app.js", {"Accept-Encoding": "gzip, deflate, br"}
        )
    assert status == 200
    assert headers["content-encoding"] == "gzip"
    assert "accept-encoding" in headers["vary"].lower()
    assert len(body) < len(SCRIPT) / 10
    assert gzip.decompress(body) == SCRIPT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "headers", "status", "expected"),
    [
        ("/r/tok/assets/app.js", {}, 200, SCRIPT),
        ("/r/tok/assets/app.js", {"Accept-Encoding": "br"}, 200, SCRIPT),
        (
            "/r/tok/assets/app.js",
            {"Accept-Encoding": "gzip", "Range": "bytes=0-999"},
            206,
            SCRIPT[:1000],
        ),
        ("/api/review/tok/small", {"Accept-Encoding": "gzip"}, 200, b'{"ok":true}'),
    ],
    ids=["no coding named", "gzip not named", "a range", "too small"],
)
async def test_every_other_answer_stays_plain(monkeypatch, path, headers, status, expected) -> None:
    async with _online(monkeypatch) as relay:
        answer = await asyncio.to_thread(_raw_get, relay, path, headers)
    assert answer[0] == status
    assert "content-encoding" not in answer[1]
    assert answer[2] == expected


@pytest.mark.asyncio
async def test_the_rewritten_page_stays_plain(monkeypatch) -> None:
    async with _online(monkeypatch) as relay:
        status, headers, body = await asyncio.to_thread(
            _raw_get, relay, "/r/tok", {"Accept-Encoding": "gzip"}
        )
    assert status == 200
    assert "content-encoding" not in headers
    assert b'<base href="/r/tok/" />' in body


@pytest.mark.asyncio
async def test_an_older_relay_gets_the_script_unpacked(monkeypatch) -> None:
    """It drops ``content-encoding``, so a packed body would reach the guest as noise."""
    real_msg = proxy.msg

    def without_the_mark(kind: Any, **payload: Any) -> dict[str, Any]:
        payload.pop(ENCODED_OK, None)
        return real_msg(kind, **payload)

    monkeypatch.setattr(proxy, "msg", without_the_mark)
    async with _online(monkeypatch) as relay:
        status, headers, body = await asyncio.to_thread(
            _raw_get, relay, "/r/tok/assets/app.js", {"Accept-Encoding": "gzip"}
        )
    assert status == 200
    assert "content-encoding" not in headers
    assert body == SCRIPT


@pytest.mark.parametrize(
    ("accept", "passes"),
    [
        ("gzip", True),
        ("br;q=1.0, GZIP;q=0.5", True),
        ("gzip;q=0", False),
        ("gzip; q=0.000, br", False),
        ("gzip;q=soon", False),
        ("identity", False),
        ("", False),
    ],
)
def test_what_a_guest_takes(accept: str, passes: bool) -> None:
    request = {"headers": {"Accept-Encoding": accept}, ENCODED_OK: True}
    assert passes_encoded(request, 200, {"content-encoding": "gzip"}) is passes


@pytest.mark.parametrize(
    ("status", "headers"),
    [
        (404, {"content-encoding": "gzip"}),
        (200, {"content-encoding": "gzip", "content-range": "bytes 0-9/99"}),
        (200, {}),
    ],
    ids=["an error", "a range", "a plain body"],
)
def test_what_is_never_passed_on_packed(status: int, headers: dict[str, str]) -> None:
    request = {"headers": {"Accept-Encoding": "gzip"}, ENCODED_OK: True}
    assert not passes_encoded(request, status, headers)
    assert not passes_encoded({ENCODED_OK: True}, 200, {"content-encoding": "gzip"})


@pytest.mark.asyncio
async def test_an_answer_without_a_body_names_no_coding() -> None:
    frames: list[dict[str, Any]] = []

    async def send(frame: dict[str, Any]) -> None:
        frames.append(frame)

    def answer(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(b"")
        )

    tunnel = TunnelClient(RelayConfig(local_gui_url="http://gui.test"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as local:
        request = {"id": "h", "method": "HEAD", "path": "r/assets/app.js", "share_token": "tok"}
        await tunnel._proxy_http(local, {**request, "headers": {}, ENCODED_OK: True}, send=send)
    assert [frame["status"] for frame in frames] == [200]
    assert "content-encoding" not in frames[0]["headers"]
