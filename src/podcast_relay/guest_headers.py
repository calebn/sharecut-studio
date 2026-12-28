"""Security headers the relay puts on the responses it sends.

Every proxied response gets the policy, whatever its type: browsers run script in HTML, SVG and
XML documents and read ``Content-Type`` in their own way.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from podcast_mcp import settings

REPORT_ONLY = "Content-Security-Policy-Report-Only"
ENFORCED = "Content-Security-Policy"
# Violations post here (``podcast_relay/csp_reports.py``): ``report-to`` names the Reporting API
# group, and ``report-uri`` serves browsers without it.
CSP_REPORT_PATH = "/api/relay/csp-report"
CSP_REPORT_GROUP = "csp"
MAX_TUNNEL_OBJECT_STORE_ORIGINS = 2
_MAX_TUNNEL_CANDIDATES = 16

_FORBIDDEN_ORIGIN_CHARS = frozenset(";,\\'\"*@% \t\r\n")
# Require an alphabetic-leading TLD (>=2 chars) so shorthand/octal/hex IPv4 forms (e.g. 127.1, 0x7f.0.0.1) never match.
_DNS_HOST_RE = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$"
)
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_NON_PUBLIC_SUFFIXES = (".localhost", ".local", ".internal", ".arpa")


def csp_enforced() -> bool:
    return settings.flag("PODCAST_RELAY_CSP_ENFORCE")


def _parse_origin(raw: object) -> tuple[str, str, int | None] | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or len(text) > 255 or any(ch in _FORBIDDEN_ORIGIN_CHARS for ch in text):
        return None
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        return None
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return None
    if parts.username is not None or parts.password is not None or not parts.hostname:
        return None
    if port == 0 or len(parts.hostname) > 253:
        return None
    return scheme, parts.hostname.lower(), port


def _format_origin(scheme: str, host: str, port: int | None) -> str:
    rendered_host = f"[{host}]" if ":" in host else host
    default_port = 443 if scheme == "https" else 80
    if port is None or port == default_port:
        return f"{scheme}://{rendered_host}"
    return f"{scheme}://{rendered_host}:{port}"


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def valid_operator_connect_origin(raw: object) -> str | None:
    """Validate an operator-supplied origin for CSP ``connect-src``."""
    parsed = _parse_origin(raw)
    if parsed is None:
        return None
    scheme, host, port = parsed
    if not _is_ip_literal(host) and host != "localhost" and not _DNS_HOST_RE.fullmatch(host):
        return None
    return _format_origin(scheme, host, port)


def valid_tunnel_object_store_origin(
    raw: object, *, allow_http_loopback: bool = False
) -> str | None:
    """Validate a host-declared object-store origin for guest CSP ``connect-src``.

    Production relays accept only exact ``https://`` public DNS origins (no IP literals,
    loopback, or local suffixes) so a tunnel cannot expose LAN or loopback targets.
    """
    parsed = _parse_origin(raw)
    if parsed is None:
        return None
    scheme, host, port = parsed
    if scheme == "http":
        if not allow_http_loopback or host not in _LOOPBACK_HOSTS:
            return None
        return _format_origin(scheme, host, port)
    if host == "localhost" or host.endswith(_NON_PUBLIC_SUFFIXES):
        return None
    if _is_ip_literal(host) or not _DNS_HOST_RE.fullmatch(host):
        return None
    return _format_origin(scheme, host, port)


def filter_tunnel_connect_origins(
    raw: object, *, allow_http_loopback: bool = False
) -> tuple[str, ...]:
    """Keep at most ``MAX_TUNNEL_OBJECT_STORE_ORIGINS`` valid host-declared store origins."""
    if not isinstance(raw, list | tuple):
        return ()
    accepted: list[str] = []
    for item in raw[:_MAX_TUNNEL_CANDIDATES]:
        normalized = valid_tunnel_object_store_origin(item, allow_http_loopback=allow_http_loopback)
        if normalized is not None and normalized not in accepted:
            accepted.append(normalized)
            if len(accepted) >= MAX_TUNNEL_OBJECT_STORE_ORIGINS:
                break
    return tuple(accepted)


def _operator_connect_origins() -> tuple[str, ...]:
    raw = settings.text("PODCAST_RELAY_CSP_CONNECT_SRC")
    if not raw:
        return ()
    tokens = re.split(r"[\s,]+", raw)
    accepted: list[str] = []
    for token in tokens:
        normalized = valid_operator_connect_origin(token)
        if normalized is not None and normalized not in accepted:
            accepted.append(normalized)
    return tuple(accepted)


def guest_csp(origin: str, *, report_to: bool = True, connect_origins: Iterable[str] = ()) -> str:
    """The policy for a page served from *origin* (``scheme://host``); sockets use its ws twin."""
    socket_origin = origin.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
    extra: list[str] = []
    for candidate in (*connect_origins, *_operator_connect_origins()):
        normalized = valid_operator_connect_origin(candidate)
        if normalized is not None and normalized != origin and normalized not in extra:
            extra.append(normalized)
    connect_sources = " ".join(("'self'", socket_origin, *extra))
    group = (f"report-to {CSP_REPORT_GROUP}",) if report_to else ()
    return "; ".join(
        (
            "form-action 'none'",
            f"connect-src {connect_sources}",
            "object-src 'none'",
            # Share pages carry a same-origin base tag (``/`` from the GUI, ``/r/{token}/`` from
            # the tunnel when the page has none), so ``'none'`` would block it.
            "base-uri 'self'",
            "frame-ancestors 'none'",
            f"report-uri {CSP_REPORT_PATH}",
            *group,
        )
    )


def is_html(content_type: str | None) -> bool:
    return (content_type or "").split(";", 1)[0].strip().lower() == "text/html"


def proxied_security_headers(
    origin: str, *, report_to: bool = True, connect_origins: Iterable[str] = ()
) -> dict[str, str]:
    policy = guest_csp(origin, report_to=report_to, connect_origins=connect_origins)
    headers = {ENFORCED if csp_enforced() else REPORT_ONLY: policy}
    if report_to:
        headers["Reporting-Endpoints"] = f'{CSP_REPORT_GROUP}="{origin}{CSP_REPORT_PATH}"'
    return headers


_NOSNIFF = {"X-Content-Type-Options": "nosniff"}


class _NoSniff:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def _send(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(_NOSNIFF)
            await send(message)

        await self.app(scope, receive, _send if scope["type"] == "http" else send)


async def _server_error(request: Request, exc: Exception) -> PlainTextResponse:
    return PlainTextResponse("Internal Server Error", status_code=500, headers=_NOSNIFF)


def add_nosniff(app: FastAPI) -> None:
    """``nosniff`` on every HTTP response, the 500 sent from outside the middleware included.

    Websocket handshakes (the 101 and the 403 rejection) are not covered.
    """
    app.add_middleware(_NoSniff)
    app.add_exception_handler(Exception, _server_error)
