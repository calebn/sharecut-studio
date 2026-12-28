"""What the tunnel client changes on a guest request and reads off the relay's frames."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Mapping
from typing import TYPE_CHECKING, Any, NamedTuple
from urllib.parse import urlparse

from podcast_mcp.config.runtime import (
    ObjectStoreConfig,
    RuntimeConfigError,
    load_object_store_config,
)
from podcast_mcp.util.proxy_paths import RELAYED_REQUEST_HEADER, VIDEO_SPENT_HEADER
from podcast_mcp.util.relay_protocol.protocol import ENCODED_OK, VideoBudget

log = logging.getLogger(__name__)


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
