"""One HTTP request and its reply for calls that carry a credential: no redirect is followed."""

from __future__ import annotations

import http.client
import io
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import IO, Any

from podcast_mcp.config.runtime import is_loopback_host
from podcast_mcp.util.asset_sources import https_context

_CHUNK_BYTES = 65_536
# An error body is read for its code, however small the answer asked for.
_ERROR_BYTES = 4096
# An edge may refuse urllib's own User-Agent.
_USER_AGENT = "sharecut-studio"
# ASCII digits only, and few enough that ``int`` takes them.
_LENGTH = re.compile(r"[0-9]{1,18}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Answer a 3xx as it is, so a secret never follows one to another origin."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


class _TimedReader(io.RawIOBase):
    """A socket's bytes, each wait cut to what is left of the call."""

    def __init__(self, sock: socket.socket, deadline: float, stall: float) -> None:
        self._sock = sock
        self._deadline = deadline
        self._stall = stall
        # Its own handle: the socket outlives urllib closing its side of it.
        self._raw = sock.makefile("rb", buffering=0)

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int | None:
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("the reply took too long")
        self._sock.settimeout(min(left, self._stall))
        return self._raw.readinto(buffer)

    def close(self) -> None:
        self._raw.close()
        super().close()


def _opener(
    context: ssl.SSLContext, timeout: float, stall: float, *extra: urllib.request.BaseHandler
) -> urllib.request.OpenerDirector:
    """An opener whose replies, headers and chunk sizes included, are read within ``timeout``."""

    class Response(http.client.HTTPResponse):
        def __init__(self, sock: socket.socket, *args: Any, **kwargs: Any) -> None:
            super().__init__(sock, *args, **kwargs)
            self.fp.close()
            # Built once the request is sent: a slow connect does not use up the reply's time.
            self.fp = io.BufferedReader(_TimedReader(sock, time.monotonic() + timeout, stall))

    class Connection(http.client.HTTPConnection):
        response_class = Response

    class TlsConnection(http.client.HTTPSConnection):
        response_class = Response

        def _tunnel(self) -> None:
            parent: Any = super()  # typeshed has no _tunnel
            parent._tunnel()
            # Reading the proxy's reply cut the socket's wait; TLS and sending get a whole step.
            self.sock.settimeout(self.timeout)

    class Handler(urllib.request.HTTPHandler):
        def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
            return self.do_open(Connection, req)

    class TlsHandler(urllib.request.HTTPSHandler):
        def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
            return self.do_open(TlsConnection, req, context=context)

    return urllib.request.build_opener(Handler(), TlsHandler(), _NoRedirect(), *extra)


def _read(response: http.client.HTTPResponse, limit: int, framed: bool) -> bytes:
    """At most ``limit + 1`` bytes, so a caller can tell a reply over its limit."""
    if not 200 <= response.status < 300:
        limit = max(limit, _ERROR_BYTES)
    declared = response.headers.get("Content-Length", "").strip(" \t")
    length = int(declared) if _LENGTH.fullmatch(declared) else None
    # A body that ends only when the connection does may have been cut.
    if framed and response.status == 200 and length is None and not response.chunked:
        raise http.client.HTTPException("the end of the reply is not marked")
    got = bytearray()
    while len(got) <= limit:
        chunk = response.read1(min(_CHUNK_BYTES, limit + 1 - len(got)))
        if not chunk:
            break
        got += chunk
    # ``read1`` answers a connection that closed early with what it has, and no error.
    if length is not None and len(got) < min(length, limit + 1):
        raise http.client.IncompleteRead(bytes(got), length - len(got))
    return bytes(got)


def exchange(
    method: str,
    url: str,
    headers: Mapping[str, str],
    body: bytes | None,
    *,
    timeout: float,
    limit: int,
    stall: float | None = None,
    framed: bool = False,
) -> tuple[int, bytes]:
    """The status and body of one request, any status included.

    Names itself ``sharecut-studio`` unless ``headers`` say who is calling, and reaches this
    computer without a proxy.

    Reads up to ``limit + 1`` bytes (an error body: at least 4 KiB) and raises when fewer arrive than ``Content-Length`` says,
    and with ``framed`` also on a 200 that has neither a length nor chunks.
    ``timeout`` bounds the reply, headers and body, from when the request has been sent.
    ``stall`` bounds one wait for bytes, and each step of connecting, TLS and sending.
    Network faults raise ``OSError`` or ``http.client.HTTPException``.
    """
    sent = dict(headers)
    if not any(name.lower() == "user-agent" for name in sent):
        sent["User-Agent"] = _USER_AGENT
    request = urllib.request.Request(url, data=body, method=method, headers=sent)
    stall = min(timeout, stall or timeout)
    host = urllib.parse.urlsplit(url).hostname
    direct = (urllib.request.ProxyHandler({}),) if is_loopback_host(host) else ()
    opener = _opener(https_context(), timeout, stall, *direct)
    try:
        with opener.open(request, timeout=stall) as response:
            return response.status, _read(response, limit, framed)
    except urllib.error.HTTPError as exc:
        if not isinstance(exc.fp, http.client.HTTPResponse):
            return exc.code, b""
        with exc:
            return exc.code, _read(exc.fp, limit, framed)
