"""Security headers the relay puts on the responses it sends.

Every proxied response gets the policy, whatever its type: browsers run script in HTML, SVG and
XML documents and read ``Content-Type`` in their own way.
"""

from __future__ import annotations

import ipaddress
import logging
import re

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
# A host declares its bucket endpoint and, at most, a CDN in front of it.
MAX_STORE_ORIGINS = 2
_MAX_ORIGIN_CHARS = len("https://") + 253
_ORIGIN = re.compile(r"https://(?P<host>[a-z0-9.-]+)(?::(?P<port>[0-9]{1,5}))?")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_LOCAL_SUFFIXES = (".localhost", ".local")

log = logging.getLogger(__name__)


def _is_public_host(host: str) -> bool:
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        labels = host.split(".")
        return (
            len(labels) >= 2
            and all(_LABEL.fullmatch(label) for label in labels)
            # A browser reads a name whose last label is a number (``0x1`` too) as an IP address.
            and labels[-1][0].isalpha()
            and not host.endswith(_LOCAL_SUFFIXES)
        )
    return address.is_global and not address.is_multicast


def _is_store_origin(entry: str) -> bool:
    if len(entry) > _MAX_ORIGIN_CHARS:
        return False
    match = _ORIGIN.fullmatch(entry)
    if match is None or not _is_public_host(match["host"]):
        return False
    return match["port"] is None or 0 < int(match["port"]) <= 65535


def parse_store_origins(value: object) -> tuple[str, ...]:
    """The origins of a host's ``register`` frame that may join its pages' ``connect-src``.

    A host is not trusted to write the policy: an entry is kept only as a whole
    ``https://name[:port]``, so it cannot add a directive, a keyword or a wildcard.
    """
    if value is None:
        return ()
    entries = value if isinstance(value, list) else [None]
    valid = [e for e in entries if isinstance(e, str) and _is_store_origin(e)]
    kept = tuple(dict.fromkeys(valid))[:MAX_STORE_ORIGINS]
    dropped = len(entries) - sum(e in kept for e in valid)
    if dropped:
        log.warning("dropped %d store origin(s) a host declared", dropped)
    return kept


def csp_enforced() -> bool:
    return settings.flag("PODCAST_RELAY_CSP_ENFORCE")


def guest_csp(origin: str, *, report_to: bool = True, store_origins: tuple[str, ...] = ()) -> str:
    """The policy for a page served from *origin* (``scheme://host``); sockets use its ws twin.

    *store_origins* come from ``parse_store_origins``, never from a frame as sent.
    """
    socket_origin = origin.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
    group = (f"report-to {CSP_REPORT_GROUP}",) if report_to else ()
    return "; ".join(
        (
            "form-action 'none'",
            " ".join(("connect-src", "'self'", socket_origin, *store_origins)),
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
    origin: str, *, report_to: bool = True, store_origins: tuple[str, ...] = ()
) -> dict[str, str]:
    policy = guest_csp(origin, report_to=report_to, store_origins=store_origins)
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
