"""What the tunnel client changes on a guest request and reads off the relay's frames."""

from __future__ import annotations

import asyncio
import base64
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any, NamedTuple
from urllib.parse import urlparse

from podcast_mcp.config.runtime import (
    ObjectStoreConfig,
    RuntimeConfigError,
    load_object_store_config,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.proxy_paths import (
    RELAYED_REQUEST_HEADER,
    VIDEO_SPENT_HEADER,
    UnsafeProxyPath,
    assert_allowed_local_gui_path,
    assert_safe_proxy_path,
)
from podcast_mcp.util.relay_protocol.protocol import ENCODED_OK, VideoBudget, msg

log = logging.getLogger(__name__)

PROXY_TIMEOUT = 300.0
RESPONSE_CHUNK = 64 * 1024

# Map (relay path prefix) -> (local path template with {token} placeholder).
# Longer prefixes first: share HTML is rewritten so browsers request
# /r/{token}/assets/... which must hit the GUI's /assets mount.
_PATH_PREFIXES: list[tuple[str, str]] = [
    ("r/assets/", "/assets/"),
    ("r/favicon.svg", "/favicon.svg"),
    ("r/favicon.ico", "/favicon.ico"),
    ("r/", "/r/{token}/"),
    ("rec/assets/", "/assets/"),
    ("rec/favicon.svg", "/favicon.svg"),
    ("rec/favicon.ico", "/favicon.ico"),
    ("rec/", "/rec/{token}/"),
    ("api/review/", "/api/review/{token}/"),
    ("api/rec/", "/api/rec/{token}/"),
    ("mcp/", "/mcp/{token}/"),
]

_SHARE_HTML_ROOT_PATHS = ("/assets/", "/favicon.svg", "/favicon.ico")


def _rewrite_share_html(content: bytes, share_token: str, *, prefix: str = "r") -> bytes:
    """Prefix root-absolute static URLs so they stay under /{prefix}/{token}/ on the relay.

    Also injects ``<base href="/{prefix}/{token}/">`` so Vite's relative ``./assets/...``
    lazy chunks resolve under the share path when the document URL has no
    trailing slash (``/{prefix}/{token}``).
    """
    if not share_token or not content:
        return content
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return content
    html_prefix = f"/{prefix}/{share_token}"
    base_tag = f'<base href="{html_prefix}/" />'
    if "<base " not in text.lower():
        lowered = text.lower()
        head_idx = lowered.find("<head")
        if head_idx != -1:
            gt = text.find(">", head_idx)
            if gt != -1:
                text = text[: gt + 1] + base_tag + text[gt + 1 :]
    for root in _SHARE_HTML_ROOT_PATHS:
        rewritten = f"{html_prefix}{root}"
        text = text.replace(f'"{root}', f'"{rewritten}')
        text = text.replace(f"'{root}", f"'{rewritten}")
        # Vite ``base: './'`` emits ``./assets/...`` / ``./favicon.svg``
        dotted = f".{root}"
        text = text.replace(f'"{dotted}', f'"{rewritten}')
        text = text.replace(f"'{dotted}", f"'{rewritten}")
    return text.encode("utf-8")


def _map_local_path(path_suffix: str, share_token: str) -> str:
    """Map a relay ``path_suffix`` + ``share_token`` to a local GUI URL path.

    Raises ``UnsafeProxyPath`` for traversal attempts or unknown prefixes.
    """
    assert_safe_proxy_path(path_suffix)
    # Claude / mistaken share+/mcp URL: rewrite to canonical guest MCP bridge
    # (no HTTP redirect - same-host path rewrite).
    if path_suffix.rstrip("/") == "r/mcp":
        return assert_allowed_local_gui_path(f"/mcp/{share_token}/mcp", share_token)
    mapped: str | None = None
    for prefix, local_tpl in _PATH_PREFIXES:
        if path_suffix.startswith(prefix):
            rest = path_suffix[len(prefix) :]
            # Share document root must match GUI ``/r/{token}`` / ``/rec/{token}``
            # (no trailing slash) or Starlette emits a 307 Location to localhost.
            if prefix in {"r/", "rec/"} and rest == "":
                mapped = f"/{prefix.rstrip('/')}/{share_token}"
            else:
                local_base = local_tpl.replace("{token}", share_token)
                mapped = local_base + rest
            break
    if mapped is None:
        raise UnsafeProxyPath(f"unknown proxy prefix: {path_suffix!r}")
    return assert_allowed_local_gui_path(mapped, share_token)


def _origin_of(url: str | None) -> str | None:
    if not url:
        return None
    parts = urlparse(url)
    if parts.scheme in ("http", "https") and parts.netloc:
        return f"{parts.scheme.lower()}://{parts.netloc.lower()}"
    return None


def host_object_store() -> ObjectStoreConfig | None:
    """The configured object store, or None when there is none or its settings are invalid."""
    try:
        return load_object_store_config()
    except RuntimeConfigError:
        return None


def host_object_store_origins() -> tuple[str, ...]:
    """Presigned GET/PUT origins guests need in CSP ``connect-src`` when object storage is set."""
    cfg = host_object_store()
    if cfg is None:
        return ()
    urls: list[str] = []
    try:
        from podcast_mcp.util.object_store import ObjectStoreClient

        client = ObjectStoreClient(cfg)
        urls.append(client.presigned_get_url("probe", expires_in=60))
        if cfg.cdn_endpoint:
            urls.append(client.presigned_put_url("probe", expires_in=60))
    except Exception:
        log.debug("Falling back to configured object-store endpoints for origins", exc_info=True)
        if cfg.cdn_endpoint:
            urls.append(cfg.cdn_endpoint)
        urls.append(cfg.endpoint_url)
    origins: list[str] = []
    for url in urls:
        origin = _origin_of(url)
        if origin is not None and origin not in origins:
            origins.append(origin)
    return tuple(origins)


if TYPE_CHECKING:
    import httpx

_HOP_BY_HOP = frozenset(
    {
        "host",
        "content-length",
        "connection",
        "transfer-encoding",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "upgrade",
        # Forwarding headers make Starlette/uvicorn emit https:// redirects
        # to the local GUI, which has no TLS.
        "forwarded",
        "x-forwarded-for",
        "x-forwarded-host",
        "x-forwarded-proto",
        "x-forwarded-port",
        "x-forwarded-server",
        "x-real-ip",
        # guest-supplied copies are dropped; relayed_headers stamps its own
        RELAYED_REQUEST_HEADER,
        VIDEO_SPENT_HEADER,
    }
)


class RelayLimits(NamedTuple):
    """What the relay holds back now, from its ``register`` ack or a later ``limit`` frame."""

    # ``shares`` or ``bandwidth``: some links do not open.
    kind: str | None = None
    # A ``VideoBudget`` value: every link opens, and video stops soon or has stopped.
    video: str | None = None

    @classmethod
    def of(cls, frame: Mapping[str, Any]) -> RelayLimits:
        kind = frame.get("kind" if frame.get("type") == "limit" else "limited")
        return cls(str(kind or "") or None, str(frame.get("video") or "") or None)

    @property
    def video_spent(self) -> bool:
        return self.video == VideoBudget.SPENT


NO_LIMITS = RelayLimits()


def relayed_headers(headers: Mapping[str, str], *, video_spent: bool) -> Mapping[str, str]:
    """The guest's headers for the local app, marked as relayed and never with its own marks."""
    kept = {k: v for k, v in headers.items() if k.lower() not in _HOP_BY_HOP}
    kept[RELAYED_REQUEST_HEADER] = "1"
    if video_spent:
        kept[VIDEO_SPENT_HEADER] = "1"
    return kept


def _accepted_encodings(accept_encoding: str) -> set[str]:
    """The codings an ``Accept-Encoding`` header names and does not refuse with ``q=0``."""
    accepted = set()
    for item in accept_encoding.lower().split(","):
        coding, _, params = item.partition(";")
        name, _, weight = params.partition("=")
        try:
            refused = name.strip() == "q" and float(weight) == 0
        except ValueError:
            refused = True
        if not refused:
            accepted.add(coding.strip())
    return accepted


def passes_encoded(
    request: Mapping[str, Any], status: int, response_headers: Mapping[str, str]
) -> bool:
    """Whether the guest gets this compressed body as the local app sent it.

    Both the relay and the guest must take it. The local HTTP client asks for gzip of its
    own accord when the guest names no coding, so what came back proves nothing. A range
    counts unpacked bytes, so it is unpacked.
    """
    coding = response_headers.get("content-encoding", "").strip().lower()
    accept = next(
        (v for k, v in request.get("headers", {}).items() if k.lower() == "accept-encoding"),
        "",
    )
    return (
        bool(coding)
        and request.get(ENCODED_OK) is True
        and status == 200
        and "content-range" not in response_headers
        and coding in _accepted_encodings(accept)
    )


def stream_headers_for_delivery(
    headers: dict[str, str], status: int, method: str, *, encoded: bool = False
) -> Mapping[str, str]:
    """Keep length only when it describes the decoded bytes being streamed.

    ``encoded`` keeps the coding, for a body that goes out as it came.
    """
    known_length = (
        headers.get("content-encoding", "").lower() in ("", "identity")
        and status == 200
        and method == "GET"
    )
    return {
        key: value
        for key, value in headers.items()
        if (encoded or key.lower() != "content-encoding")
        and (key.lower() != "content-length" or known_length)
    }


def body_pieces(
    resp: httpx.Response, content_type: str, size: int, *, encoded: bool
) -> AsyncIterator[bytes]:
    """The body in pieces for the tunnel; an event stream in the pieces it was sent in."""
    if encoded:
        return resp.aiter_raw(size)
    if "text/event-stream" in content_type:
        return resp.aiter_bytes()
    return resp.aiter_bytes(size)


def decode_relay_http_request(
    request_data: Mapping[str, Any], *, video_spent: bool
) -> tuple[Mapping[str, str], bytes | None]:
    """Validate and decode relay-forwarded request headers and optional base64 body."""
    raw_headers = request_data.get("headers", {})
    if not isinstance(raw_headers, dict) or any(
        not isinstance(k, str) or not isinstance(v, str) for k, v in raw_headers.items()
    ):
        raise CodedValueError("invalid relay request headers", code="relay_request_headers_invalid")
    headers = relayed_headers(raw_headers, video_spent=video_spent)
    body_b64 = request_data.get("body_b64", "")
    if not isinstance(body_b64, str):
        raise CodedValueError("invalid relay request body", code="relay_request_body_invalid")
    body = base64.b64decode(body_b64, validate=True) if body_b64 else None
    return headers, body


async def send_json_http_error(
    send: Callable[[dict[str, Any]], Awaitable[Any]],
    req_id: str,
    status: int,
    detail: bytes,
) -> None:
    """Send a single-frame JSON ``http_response`` error payload over the tunnel."""
    await send(
        msg(
            "http_response",
            id=req_id,
            status=status,
            headers={"content-type": "application/json"},
            body_b64=base64.b64encode(detail).decode("ascii"),
            eof=True,
        )
    )


async def send_rewritten_html_response(
    send: Callable[[dict[str, Any]], Awaitable[Any]],
    req_id: str,
    resp: httpx.Response,
    resp_headers: dict[str, str],
    *,
    share_token: str,
    path_suffix: str,
) -> None:
    """Read, rewrite root asset paths in share HTML, and emit a single ``http_response``."""
    # aread() decompresses; drop encoding and recompute length.
    content = _rewrite_share_html(
        await resp.aread(),
        share_token,
        prefix="rec" if path_suffix.startswith("rec/") else "r",
    )
    html_headers = {
        k: v
        for k, v in resp_headers.items()
        if k.lower() not in ("content-length", "content-encoding")
    }
    html_headers["content-length"] = str(len(content))
    await send(
        msg(
            "http_response",
            id=req_id,
            status=resp.status_code,
            headers=html_headers,
            body_b64=base64.b64encode(content).decode("ascii") if content else "",
            eof=True,
        )
    )


async def stream_proxy_response(
    send: Callable[[dict[str, Any]], Awaitable[Any]],
    req_id: str,
    resp: httpx.Response,
    resp_headers: dict[str, str],
    request_data: Mapping[str, Any],
    *,
    method: str,
    ctype: str,
    on_chunk_sent: Callable[[], None] | None = None,
) -> None:
    """Stream ``resp`` body chunks as ``http_response`` frames."""
    encoded = passes_encoded(request_data, resp.status_code, resp_headers)
    stream_headers = stream_headers_for_delivery(
        resp_headers, resp.status_code, method, encoded=encoded
    )
    first = True
    async for piece in body_pieces(resp, ctype, RESPONSE_CHUNK, encoded=encoded):
        payload: dict[str, Any] = {
            "type": "http_response",
            "id": req_id,
            "body_b64": base64.b64encode(piece).decode("ascii"),
            "eof": False,
        }
        if first:
            payload["status"] = resp.status_code
            payload["headers"] = stream_headers
            first = False
        await send(payload)
        if on_chunk_sent is not None:
            on_chunk_sent()
        await asyncio.sleep(0)

    final: dict[str, Any] = {
        "type": "http_response",
        "id": req_id,
        "body_b64": "",
        "eof": True,
    }
    if first:
        final["status"] = resp.status_code
        final["headers"] = stream_headers
    await send(final)
