"""What the tunnel client changes on a guest request and reads off the relay's frames."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NamedTuple

from podcast_mcp.util.proxy_paths import RELAYED_REQUEST_HEADER, VIDEO_SPENT_HEADER
from podcast_mcp.util.relay_protocol.protocol import VideoBudget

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


def stream_headers_for_delivery(
    headers: dict[str, str], status: int, method: str
) -> Mapping[str, str]:
    """Keep length only when it describes the decoded bytes being streamed."""
    known_length = (
        headers.get("content-encoding", "").lower() in ("", "identity")
        and status == 200
        and method == "GET"
    )
    return {
        key: value
        for key, value in headers.items()
        if key.lower() != "content-encoding" and (key.lower() != "content-length" or known_length)
    }
