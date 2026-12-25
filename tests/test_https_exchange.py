"""One no-redirect exchange for the calls that carry a credential."""

from __future__ import annotations

import contextlib
import http.client
import socket
import socketserver
import ssl
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest
from tests.test_asset_sources_tls import _certificate

from podcast_mcp.util import https_exchange
from podcast_mcp.util.https_exchange import exchange

SEEN: list[str] = []
AGENTS: list[str] = []


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        SEEN.append(self.path)
        AGENTS.append(self.headers.get("User-Agent", ""))
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()
            return
        self.send_response(404 if self.path == "/missing" else 200)
        self.send_header("Content-Length", "10")
        self.end_headers()
        self.wfile.write(b"short" if self.path == "/short" else b"0123456789")

    def log_message(self, format: str, *args: object) -> None:
        del format, args


@pytest.fixture
def origin() -> Iterator[str]:
    SEEN.clear()
    AGENTS.clear()
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Handler) as server:
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}"
        finally:
            server.shutdown()


def _get(url: str, *, limit: int = 100, timeout: float = 5.0) -> tuple[int, bytes]:
    return exchange("GET", url, {}, None, timeout=timeout, limit=limit)


def test_any_status_answers_with_its_body(origin: str) -> None:
    assert _get(f"{origin}/ok") == (200, b"0123456789")
    assert _get(f"{origin}/missing") == (404, b"0123456789")


def test_a_redirect_is_answered_and_not_followed(origin: str) -> None:
    assert _get(f"{origin}/redirect")[0] == 302
    assert SEEN == ["/redirect"]


def test_the_body_stops_one_byte_past_the_limit(origin: str) -> None:
    assert _get(f"{origin}/ok", limit=4) == (200, b"01234")


def test_a_body_shorter_than_its_length_raises(origin: str) -> None:
    with pytest.raises(http.client.IncompleteRead):
        _get(f"{origin}/short")


def test_a_request_names_itself(origin: str) -> None:
    _get(f"{origin}/ok")
    exchange("GET", f"{origin}/ok", {"user-agent": "mine"}, None, timeout=5, limit=100)
    assert AGENTS == ["sharecut-studio", "mine"]


def test_this_computer_is_reached_without_the_proxy(
    origin: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    with raw_server([b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n"], 0) as proxy:
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{proxy}")
        assert _get(f"{origin}/ok") == (200, b"0123456789")
        # The same proxy does answer for another host.
        assert _get("http://broker.invalid/ok") == (502, b"")


_OK = b"HTTP/1.1 200 OK\r\n"
_SIZED = _OK + b"Content-Length: 20\r\n\r\n"


@contextmanager
def raw_server(
    pieces: Sequence[bytes],
    gap: float = 0,
    tls: ssl.SSLContext | None = None,
    *,
    close: bool = False,
    tunnel: Sequence[bytes] = (),
) -> Iterator[int]:
    """One reply sent a piece at a time, ``gap`` seconds apart, then held open unless ``close``.

    With ``tunnel``, first answers a CONNECT with those pieces, as a proxy would.
    """
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(10)
    done = threading.Event()

    def serve() -> None:
        with contextlib.suppress(OSError), listener.accept()[0] as plain:
            if tunnel:
                plain.recv(65_536)
                for piece in tunnel:
                    plain.sendall(piece)
                    if done.wait(gap):
                        return
            with tls.wrap_socket(plain, server_side=True) if tls else plain as conn:
                conn.recv(65_536)
                for piece in pieces:
                    conn.sendall(piece)
                    if done.wait(gap):
                        return
                if not close:
                    done.wait(10)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1]
    finally:
        done.set()
        thread.join(10)
        listener.close()


@pytest.mark.parametrize(
    "pieces",
    [
        [_OK, *[b"x: y\r\n"] * 40],
        [_OK + b"Transfer-Encoding: chunked\r\n\r\n", *[b"0"] * 40],
        [_SIZED, *[b"z"] * 20],
    ],
    ids=["headers", "a chunk size", "the body"],
)
def test_a_drip_ends_at_the_total_limit(pieces: list[bytes]) -> None:
    with raw_server(pieces, 0.2) as port:
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            exchange("GET", f"http://127.0.0.1:{port}", {}, None, timeout=1, stall=0.5, limit=100)
        assert time.monotonic() - started < 2


def test_a_reply_that_stops_ends_at_the_stall() -> None:
    with raw_server([_SIZED + b"z"], 10) as port:
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            exchange("GET", f"http://127.0.0.1:{port}", {}, None, timeout=30, stall=0.3, limit=100)
        assert time.monotonic() - started < 5


def test_steady_bytes_may_take_longer_than_the_stall() -> None:
    with raw_server([_SIZED, *[b"z"] * 20], 0.05) as port:
        answer = exchange(
            "GET", f"http://127.0.0.1:{port}", {}, None, timeout=30, stall=0.5, limit=100
        )
    assert answer == (200, b"z" * 20)


def test_a_tls_reply_is_under_the_same_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cert, key = _certificate(tmp_path, "exchange")
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert, key)
    monkeypatch.setattr(
        https_exchange, "https_context", lambda: ssl.create_default_context(cafile=str(cert))
    )
    with raw_server([_SIZED, b"z" * 20], 0, server) as port:
        url = f"https://127.0.0.1:{port}"
        assert exchange("GET", url, {}, None, timeout=10, limit=100) == (200, b"z" * 20)
    with raw_server([_OK, *[b"x: y\r\n"] * 40], 0.2, server) as port:
        with pytest.raises(TimeoutError):
            exchange("GET", f"https://127.0.0.1:{port}", {}, None, timeout=1, limit=100)


def test_tls_through_a_proxy_keeps_its_step_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = "192.0.2.1"  # not this computer, so the proxy is used; nothing dials it
    cert, key = _certificate(tmp_path, "tunnel", host)
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert, key)
    client = ssl.create_default_context(cafile=str(cert))
    wrap = client.wrap_socket
    bounds: list[float | None] = []

    def seen(sock: socket.socket, *args: object, **kwargs: object) -> ssl.SSLSocket:
        bounds.append(sock.gettimeout())
        return wrap(sock, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(client, "wrap_socket", seen)
    monkeypatch.setattr(https_exchange, "https_context", lambda: client)
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    # The third piece is waited for after a gap, with less than the whole limit left.
    tunnel = [b"HTTP/1.1 200 Connection established\r\n", b"Via: a proxy\r\n", b"\r\n"]
    reply = [_SIZED + b"z" * 20]
    with raw_server(reply, 0.1, server, tunnel=tunnel) as port:
        monkeypatch.setenv("https_proxy", f"http://127.0.0.1:{port}")
        assert _get(f"https://{host}/ok", timeout=10) == (200, b"z" * 20)
    assert bounds == [10]


def test_a_slow_connect_does_not_use_up_the_replys_time(
    origin: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    connect = socket.create_connection
    waited = threading.Event()

    def slow(*args: object, **kwargs: object) -> socket.socket:
        waited.wait(0.6)  # longer than the whole limit below
        return connect(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(socket, "create_connection", slow)
    assert _get(f"{origin}/ok", timeout=0.5) == (200, b"0123456789")


def _raw_get(reply: bytes, *, framed: bool) -> tuple[int, bytes]:
    with raw_server([reply], close=True) as port:
        url = f"http://127.0.0.1:{port}"
        return exchange("GET", url, {}, None, timeout=5, limit=100, framed=framed)


def test_a_length_with_trailing_blanks_is_still_a_length() -> None:
    head = _OK + b"Content-Length: 4 \t\r\n\r\n"
    assert _raw_get(head + b"abcd", framed=True) == (200, b"abcd")
    with pytest.raises(http.client.IncompleteRead):
        _raw_get(head + b"ab", framed=False)


@pytest.mark.parametrize(
    "value", [b"\xb2", b"4\xa0", b"9" * 5000], ids=["superscript", "nbsp", "huge"]
)
def test_a_length_that_is_no_number_marks_no_end(value: bytes) -> None:
    reply = _OK + b"Content-Length: " + value + b"\r\n\r\nabcd"
    assert _raw_get(reply, framed=False) == (200, b"abcd")
    with pytest.raises(http.client.HTTPException, match="not marked"):
        _raw_get(reply, framed=True)
