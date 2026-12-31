"""Guest HTTP proxy: share, record, review API and MCP paths forwarded to the host tunnel."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse

from podcast_mcp.util.body_limits import (
    BodyTooLarge,
    is_record_upload_path,
    payload_too_large_response,
    read_body_capped,
    record_upload_max_part_bytes,
    relay_max_body_bytes,
)
from podcast_mcp.util.proxy_paths import proxy_path_is_safe
from podcast_mcp.util.rate_limit import is_review_audio_path
from podcast_mcp.util.rate_limit_http import rate_limited_response
from podcast_mcp.util.relay_protocol.protocol import ENCODED_OK, msg, new_id
from podcast_relay.guest_headers import is_html, proxied_security_headers
from podcast_relay.limits import check_proxy_rpm, get_relay_limiters, relay_rate_limit_enabled
from podcast_relay.notice import (
    CONTINUE_PATH,
    continue_response,
    has_seen_notice,
    is_gated_before_forward,
    is_page_navigation,
    notice_response,
)
from podcast_relay.offline import (
    OFFLINE_RECORD_SCRIPT_PATH,
    offline_page,
    offline_record_script,
)
from podcast_relay.recording import (
    can_record,
    is_recording_path,
    is_send_route,
    is_take_upload,
)
from podcast_relay.state import PendingHttp, RelayState

_OFFLINE_HTML = offline_page(
    title="Host offline",
    heading="Host offline",
    body_html=(
        "<p>This link isn't available right now because the project host is not connected.\n"
        "Ask them to run <code>podcast tunnel</code> and try again.</p>"
    ),
)

_OFFLINE_RECORD_HTML = offline_page(
    title="Studio not open yet",
    heading="Studio not open yet",
    body_html=(
        "<p>The host isn't connected. Keep this link; try again when they are online.</p>\n"
        '<section id="offline-recovery" class="offline-recovery" hidden></section>'
    ),
    script_src=OFFLINE_RECORD_SCRIPT_PATH,
)

_OFFLINE_RECORD_HEADERS = {
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex",
}

_OFFLINE_SCRIPT_HEADERS = {"Cache-Control": "no-cache"}

_PAUSED_MESSAGE = (
    "Sharing for this link is paused for now because it has reached its limit. "
    "Try again later, or ask the person who sent it to check."
)
_PAUSED_HTML = offline_page(
    title="Link paused",
    heading="This link is paused for now",
    body_html=f"<p>{_PAUSED_MESSAGE}</p>",
)

_HOP_BY_HOP_RESP = frozenset(
    {
        "transfer-encoding",
        "connection",
    }
)

_UNFORWARDED_REQ_HEADERS = frozenset(
    {"host", "content-length", "connection", "cookie", "proxy-authorization"}
)

# Where a pending-preview file sits, for the guest's A / B playheads. The same nine names as
# podcast_mcp.gui.audio.PENDING_PREVIEW_HEADER_NAMES (a test keeps the two lists equal).
_PENDING_PREVIEW_RESP_HEADERS = frozenset(
    {
        "x-preview-edit-id",
        "x-preview-mode",
        "x-preview-pad-sec",
        "x-preview-start-sec",
        "x-preview-end-sec",
        "x-preview-edit-start-sec",
        "x-preview-edit-end-sec",
        "x-preview-suggested-at-sec",
        "x-preview-shift-sec",
    }
)

# Only these response headers may leave the relay toward guests (drop Set-Cookie).
_ALLOWED_RESP_HEADERS = _PENDING_PREVIEW_RESP_HEADERS | frozenset(
    {
        "content-type",
        "content-length",
        "content-encoding",
        "cache-control",
        "accept-ranges",
        "etag",
        "content-disposition",
        "location",
        "content-range",
        "last-modified",
        "vary",
        "retry-after",
        "x-sharecut-error-code",
        "x-robots-tag",
    }
)


def _response_headers(headers: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    seen: set[str] = set()
    for k, v in headers.items():
        lk = k.lower()
        if lk in _HOP_BY_HOP_RESP or lk in seen:
            continue
        if lk not in _ALLOWED_RESP_HEADERS:
            continue
        seen.add(lk)
        out[k] = v
    return out


def _header(headers: dict[str, str], name: str) -> str | None:
    """A header value by name, whatever case the host used for the key."""
    for key, value in headers.items():
        if key.lower() == name:
            return value
    return None


_PAUSED_HEADERS = {
    "Retry-After": "3600",
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex",
}


def _paused_response(path_suffix: str) -> Response:
    if (
        path_suffix.startswith(("api/review", "api/rec", "mcp"))
        or path_suffix.rstrip("/") == "r/mcp"
    ):
        return JSONResponse(
            {"detail": "sharing paused", "message": _PAUSED_MESSAGE},
            status_code=503,
            headers=_PAUSED_HEADERS,
        )
    return HTMLResponse(_PAUSED_HTML, status_code=503, headers=_PAUSED_HEADERS)


async def proxy_to_host(
    state: RelayState,
    request: Request,
    token: str,
    path_suffix: str,
) -> Response:
    if not proxy_path_is_safe(path_suffix):
        return JSONResponse(
            {"detail": "unsafe proxy path"},
            status_code=400,
        )

    session = state.tunnel_for_token(token)
    if session is None:
        # SPA fetches under /api/review and /mcp - return JSON so the client
        # does not render the offline HTML document as plain-text error UI.
        if (
            path_suffix.startswith(("api/review", "api/rec", "mcp"))
            or path_suffix.rstrip("/") == "r/mcp"
        ):
            return JSONResponse(
                {
                    "detail": "host offline",
                    "message": (
                        "This link isn't available right now because the project host is "
                        "not connected. Ask them to run podcast tunnel."
                    ),
                },
                status_code=503,
            )
        if path_suffix.startswith("rec/"):
            origin = f"{request.url.scheme}://{request.url.netloc}"
            headers = {
                **_OFFLINE_RECORD_HEADERS,
                **proxied_security_headers(origin),
            }
            return HTMLResponse(_OFFLINE_RECORD_HTML, status_code=503, headers=headers)
        return HTMLResponse(_OFFLINE_HTML, status_code=503)

    caps = session.capabilities.get(token) or []
    # Path-based capability gates (best-effort; host enforces too)
    mcp_path = path_suffix.startswith("mcp") or path_suffix.rstrip("/") == "r/mcp"
    if mcp_path and "mcp" not in caps:
        return JSONResponse({"detail": "share does not allow mcp"}, status_code=403)

    meter = session.meter
    notice_if_html = False
    past_caps = False
    if meter is not None:
        records = can_record(caps)
        if records and not is_recording_path(path_suffix):
            return JSONResponse({"detail": "share is for recording only"}, status_code=403)
        past_caps = records and is_send_route(request.method, path_suffix)
        await state.notify_limit(session)
        if meter.exhausted() and not past_caps:
            return _paused_response(path_suffix)
        if (
            state.unverified(session)
            and is_page_navigation(request, path_suffix)
            and not has_seen_notice(request)
        ):
            if is_gated_before_forward(path_suffix):
                return notice_response(request)
            # Decided from the host's answer, so these paths spend the rate and concurrency
            # budgets first and a limited guest gets the 429.
            notice_if_html = True

    client_ip = request.client.host if request.client else None
    rpm = check_proxy_rpm(token=token, client_ip=client_ip, path_suffix=path_suffix)
    if not rpm.allowed:
        return rate_limited_response(rpm)

    # Hold concurrency until the proxied response finishes streaming.
    gates: list[tuple[Any, str]] = []

    def _release_gates() -> None:
        for gate, key in reversed(gates):
            gate.exit(key)

    if relay_rate_limit_enabled():
        lim = get_relay_limiters()
        if is_review_audio_path(path_suffix):
            d = lim.audio_concurrent.try_enter(token)
            if not d.allowed:
                return rate_limited_response(d)
            gates.append((lim.audio_concurrent, token))
        d = lim.token_concurrent.try_enter(token)
        if not d.allowed:
            _release_gates()
            return rate_limited_response(d)
        gates.append((lim.token_concurrent, token))
        host_key = state.route_key(session)
        d = lim.host_concurrent.try_enter(host_key)
        if not d.allowed:
            _release_gates()
            return rate_limited_response(d)
        gates.append((lim.host_concurrent, host_key))

    limit = relay_max_body_bytes()
    if is_record_upload_path(path_suffix):
        limit = max(limit, record_upload_max_part_bytes())
    try:
        body = await read_body_capped(request, limit)
    except BodyTooLarge:
        _release_gates()
        return payload_too_large_response(limit)
    if meter is not None and not (past_caps and is_take_upload(request.method, path_suffix)):
        meter.charge(len(body))

    req_id = new_id()
    pending = PendingHttp()
    session.pending[req_id] = pending
    try:
        if meter is not None and past_caps:
            await meter.pace(len(body))
        if session.writer.closed:
            session.pending.pop(req_id, None)
            _release_gates()
            return JSONResponse({"detail": "host offline"}, status_code=503)
        await session.send(
            msg(
                "http",
                id=req_id,
                method=request.method,
                path=path_suffix,
                query=str(request.url.query or ""),
                headers={
                    k: v
                    for k, v in request.headers.items()
                    if k.lower() not in _UNFORWARDED_REQ_HEADERS
                },
                body_b64=base64.b64encode(body).decode("ascii") if body else "",
                share_token=token,
                **{ENCODED_OK: True},
            )
        )
        if session.writer.closed:
            session.pending.pop(req_id, None)
            _release_gates()
            return JSONResponse({"detail": "host offline"}, status_code=503)
        try:
            await asyncio.wait_for(pending.headers_ready.wait(), timeout=300.0)
        except TimeoutError:
            session.pending.pop(req_id, None)
            _release_gates()
            return JSONResponse({"detail": "host timed out"}, status_code=504)

        media = _header(pending.headers, "content-type")
        # Whatever the status: a host's HTML error page is a page it chose too.
        if notice_if_html and is_html(media):
            # The tunnel drops later chunks for an id with no pending entry.
            session.pending.pop(req_id, None)
            _release_gates()
            return notice_response(request)
        out_headers = _response_headers(pending.headers)
        if (
            pending.status != 200
            or request.method != "GET"
            or (_header(pending.headers, "content-encoding") or "").lower() not in ("", "identity")
        ):
            out_headers = {k: v for k, v in out_headers.items() if k.lower() != "content-length"}
        out_headers.update(
            proxied_security_headers(
                f"{request.url.scheme}://{request.url.netloc}",
                report_to=meter is not None,
                connect_origins=session.object_store_origins,
            )
        )
        idle = meter.idle_sec if meter is not None and meter.idle_sec > 0 else None

        async def _stream() -> AsyncIterator[bytes]:
            try:
                while True:
                    try:
                        chunk = await asyncio.wait_for(pending.queue.get(), idle)
                    except TimeoutError as exc:
                        raise RuntimeError("host delivery timed out") from exc
                    if isinstance(chunk, Exception):
                        raise chunk
                    if chunk is None:
                        break
                    if meter is not None:
                        meter.charge(len(chunk))
                        if meter.exhausted() and not past_caps:
                            await state.notify_limit(session)
                            # Abort, so the client sees an incomplete transfer.
                            raise RuntimeError("relay byte cap reached")
                        await meter.pace(len(chunk))
                    yield chunk
            finally:
                session.pending.pop(req_id, None)
                _release_gates()

        return StreamingResponse(
            _stream(),
            status_code=pending.status,
            headers=out_headers,
            media_type=media,
        )
    except TimeoutError:
        session.pending.pop(req_id, None)
        _release_gates()
        return JSONResponse({"detail": "host delivery timed out"}, status_code=504)
    except (asyncio.CancelledError, Exception):
        session.pending.pop(req_id, None)
        _release_gates()
        raise


def build_proxy_router(state: RelayState) -> APIRouter:
    router = APIRouter()

    @router.get(OFFLINE_RECORD_SCRIPT_PATH)
    async def offline_record_js() -> Response:
        return Response(
            offline_record_script(),
            media_type="application/javascript; charset=utf-8",
            headers=_OFFLINE_SCRIPT_HEADERS,
        )

    if state.meter is not None:

        @router.post(CONTINUE_PATH)
        async def notice_continue(request: Request) -> Response:
            return await continue_response(request)

    @router.api_route(
        "/r/{token}",
        methods=["GET", "HEAD"],
    )
    async def share_root(token: str, request: Request) -> Response:
        return await proxy_to_host(state, request, token, "r/")

    @router.api_route(
        "/r/{token}/{path:path}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )
    async def share_path(token: str, path: str, request: Request) -> Response:
        return await proxy_to_host(state, request, token, f"r/{path}")

    @router.api_route(
        "/rec/{token}",
        methods=["GET", "HEAD"],
    )
    async def record_root(token: str, request: Request) -> Response:
        return await proxy_to_host(state, request, token, "rec/")

    @router.api_route(
        "/rec/{token}/{path:path}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )
    async def record_path(token: str, path: str, request: Request) -> Response:
        return await proxy_to_host(state, request, token, f"rec/{path}")

    @router.api_route(
        "/api/review/{token}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )
    async def api_review_root(token: str, request: Request) -> Response:
        return await proxy_to_host(state, request, token, "api/review/")

    @router.api_route(
        "/api/review/{token}/{path:path}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )
    async def api_review_path(token: str, path: str, request: Request) -> Response:
        return await proxy_to_host(state, request, token, f"api/review/{path}")

    @router.api_route(
        "/api/rec/{token}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )
    async def api_rec_root(token: str, request: Request) -> Response:
        return await proxy_to_host(state, request, token, "api/rec/")

    @router.api_route(
        "/api/rec/{token}/{path:path}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )
    async def api_rec_path(token: str, path: str, request: Request) -> Response:
        return await proxy_to_host(state, request, token, f"api/rec/{path}")

    @router.api_route(
        "/mcp/{token}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )
    async def mcp_root(token: str, request: Request) -> Response:
        return await proxy_to_host(state, request, token, "mcp/")

    @router.api_route(
        "/mcp/{token}/{path:path}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )
    async def mcp_path(token: str, path: str, request: Request) -> Response:
        return await proxy_to_host(state, request, token, f"mcp/{path}")

    return router
