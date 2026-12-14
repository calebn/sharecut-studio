"""Intake for guest page CSP violation reports: count them in the log, keep nothing else.

The guest policy runs Report-Only until the guest app is proven under enforcement. Browsers post
each violation here (``report-to`` for the Reporting API, ``report-uri`` for the rest), and the
relay logs one line per violation: the directive, what was blocked reduced to an origin or a
keyword, and whether it was enforced. A report's page URL, source file and code sample can carry a
share token or guest content, so none of them is read or logged.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import Response
from starlette.requests import ClientDisconnect

from podcast_relay.guest_headers import CSP_REPORT_PATH
from podcast_relay.limits import check_csp_report

log = logging.getLogger(__name__)

# A browser batches a few reports per post; this keeps a post from making the relay buffer much.
_MAX_REPORT_BYTES = 16 * 1024
_MAX_VIOLATIONS_PER_POST = 20
_REPORT_TYPES = frozenset(
    {"application/csp-report", "application/reports+json", "application/json"}
)
# Browsers report data: and blob: sources as the bare scheme name.
_KEYWORDS = frozenset(
    {"inline", "eval", "wasm-eval", "trusted-types-policy", "trusted-types-sink", "data", "blob"}
)
_DIRECTIVE = re.compile(r"[a-z-]{1,40}")
_HOST = re.compile(r"[a-z0-9.-]{1,253}")
_DISPOSITIONS = frozenset({"enforce", "report"})

router = APIRouter()


def _blocked(value: object) -> str:
    """What was blocked, reduced to a scheme and host or one of CSP's keywords."""
    text = str(value or "").strip()
    if text in _KEYWORDS:
        return text
    try:
        parts = urlsplit(text)
        host = parts.hostname or ""
    except ValueError:  # a malformed bracketed host
        return "other"
    if parts.scheme in ("http", "https", "ws", "wss") and _HOST.fullmatch(host):
        return f"{parts.scheme}://{host}"
    if parts.scheme in ("data", "blob"):
        return parts.scheme
    return "other"


def _field(body: dict[str, Any], *names: str) -> str:
    for name in names:
        value = body.get(name)
        if isinstance(value, str) and value:
            return value
    return ""


def _directive(body: dict[str, Any]) -> str:
    """The violated directive's name; ``violated-directive`` may carry its sources after it."""
    text = _field(body, "effectiveDirective", "effective-directive", "violated-directive")
    name = text.split(" ", 1)[0]
    return name if _DIRECTIVE.fullmatch(name) else "unknown"


def _violations(payload: object) -> list[dict[str, Any]]:
    """The violation bodies in a ``report-uri`` post or a Reporting API batch."""
    if isinstance(payload, dict) and isinstance(payload.get("csp-report"), dict):
        return [payload["csp-report"]]
    if isinstance(payload, list):
        return [
            item["body"]
            for item in payload[:_MAX_VIOLATIONS_PER_POST]
            if isinstance(item, dict)
            and item.get("type") == "csp-violation"
            and isinstance(item.get("body"), dict)
        ]
    return []


async def _read_body(request: Request) -> bytes | None:
    raw = bytearray()
    try:
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > _MAX_REPORT_BYTES:
                return None
    except ClientDisconnect:
        return None
    return bytes(raw)


@router.post(CSP_REPORT_PATH)
async def csp_report(request: Request) -> Response:
    """Log each violation in a report post; answer 204 whatever it holds, so nothing retries."""
    # Refuse what no browser sends as a report before it spends the IP's tokens: any page can
    # make its visitors post text/plain here, and that must not crowd out their real reports.
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in _REPORT_TYPES:
        return Response(status_code=415)
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > _MAX_REPORT_BYTES:
        return Response(status_code=413)
    client_ip = request.client.host if request.client else None
    decision = check_csp_report(client_ip)
    if not decision.allowed:
        return Response(status_code=429, headers={"Retry-After": decision.retry_after_header})
    raw = await _read_body(request)
    if raw is None:
        return Response(status_code=413)
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):  # 16 KiB of "[" nests past the parser's limit
        return Response(status_code=204)
    for body in _violations(payload):
        disposition = _field(body, "disposition")
        log.info(
            "guest csp violation directive=%s blocked=%s disposition=%s",
            _directive(body),
            _blocked(_field(body, "blockedURL", "blocked-uri")),
            disposition if disposition in _DISPOSITIONS else "unknown",
        )
    return Response(status_code=204)
