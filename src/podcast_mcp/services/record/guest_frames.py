"""Parsing, limits, refusal frames and rate spends for a guest record socket's inbound frames."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from podcast_mcp.services.record import RecordRole, live_request_id
from podcast_mcp.services.remote_mcp import get_host_limiters
from podcast_mcp.util.rate_limit import Spend
from podcast_mcp.util.ws_limits import (
    GUEST_FRAME_MAX_BYTES,
    RECORD_GUEST_FRAME_MAX_BYTES,
    RECORD_LIVE_FRAME_MAX_BYTES,
    RECORD_SIGNAL_FRAME_MAX_BYTES,
)

#: Commands that carry a WebRTC description, with their own frame limit; every other guest
#: frame keeps the plain guest limit. A media server description carries every track the
#: person sends and receives, so ``Live`` takes the most.
_FRAME_MAX_BYTES: dict[str, int] = {
    "Signal": RECORD_SIGNAL_FRAME_MAX_BYTES,
    "Live": RECORD_LIVE_FRAME_MAX_BYTES,
}
#: Those commands also share the signaling rate limit.
_SDP_COMMANDS = frozenset(_FRAME_MAX_BYTES)


def parse_record_role(raw: object) -> RecordRole | None:
    text = str(raw or "guest")
    if text == "guest":
        return "guest"
    if text == "producer":
        return "producer"
    return None


def parse_guest_frame(text: str, *, joined: bool = True) -> tuple[Any, int]:
    """The parsed frame and its size in UTF-8 bytes. ``ValueError`` when it is malformed or over
    the limit for its kind: only a joined socket's ``Record`` frame's ``Signal`` or ``Live`` may
    pass the plain guest limit. Before Join every frame is refused unparsed past that limit, as
    nothing but a Join is taken then."""
    most = RECORD_GUEST_FRAME_MAX_BYTES if joined else GUEST_FRAME_MAX_BYTES
    if len(text) > most:  # every character is at least a byte
        raise ValueError("frame too large")
    size = len(text) if text.isascii() else len(text.encode("utf-8"))
    if size > most:
        raise ValueError("frame too large")
    try:
        msg = json.loads(text)
    except RecursionError as exc:
        raise ValueError("frame nested too deeply") from exc
    limit = GUEST_FRAME_MAX_BYTES
    if isinstance(msg, dict) and msg.get("type") == "Record":
        command_type = msg.get("command_type")
        if isinstance(command_type, str):
            limit = _FRAME_MAX_BYTES.get(command_type, GUEST_FRAME_MAX_BYTES)
    if size > limit:
        raise ValueError("frame too large")
    return msg, size


def error_frame(code: str, msg: object, **detail: object) -> Mapping[str, Any]:
    """An ``Error`` frame. A ``Live`` request's also names the command and its ``request_id``,
    so the browser fails that request at once instead of waiting out its timeout."""
    frame: dict[str, Any] = {"plane": "record", "type": "Error", "code": code, **detail}
    if isinstance(msg, dict) and msg.get("command_type") == "Live":
        request_id = live_request_id(msg.get("payload"))
        if request_id is not None:
            frame.update(command_type="Live", request_id=request_id)
    return frame


def rate_spends(
    command_type: str, token: str, conn_key: str, person: str | None, frame_bytes: int
) -> list[Spend]:
    """Every bucket a guest command needs, all spent or none: its connection's and its link's
    message buckets, and for a ``Live`` frame its person's byte budget, shared by all their
    sockets. A socket that has not joined spends no byte budget: its frame is refused unrun.
    (Every record socket holds ``monitor``, which live media needs.)"""
    lim = get_host_limiters()
    if command_type not in _SDP_COMMANDS:
        return [Spend(lim.guest_ws_record, conn_key), Spend(lim.guest_ws_record_token, token)]
    spends = [
        Spend(lim.guest_ws_record_signal, conn_key),
        Spend(lim.guest_ws_record_signal_token, token),
    ]
    if command_type == "Live" and person is not None:
        spends.append(Spend(lim.guest_ws_record_live_bytes, f"{token}:{person}", frame_bytes))
    return spends
