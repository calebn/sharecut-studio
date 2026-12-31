"""JSON messages between relay and host tunnel client."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal
from uuid import uuid4

# Bump on breaking frame shape changes; clients negotiate via hello.protocol_version.
PROTOCOL_VERSION = 1

MsgType = Literal[
    "hello",
    "register",
    "http",
    "http_response",
    "ws_open",
    "ws_data",
    "ws_close",
    "ping",
    "pong",
    "error",
    "limit",
]


# In an ``http`` frame from the relay: a compressed body may come back as it is, with its
# ``content-encoding``. Without it the tunnel unpacks the body, as an older relay drops
# that header.
ENCODED_OK = "encoded_ok"

# A record guest's page closes its socket with this code when the person chose Leave, so the
# host skips the reconnect hold. The relay passes on no other code a guest sends.
RECORD_LEFT_CLOSE_CODE = 4100


class VideoBudget(StrEnum):
    """How much of the month review video has left, in the ``video`` field of the relay's
    ``register`` ack and ``limit`` frame. Absent or empty means enough.
    """

    LOW = "low"
    SPENT = "spent"


def new_id() -> str:
    return uuid4().hex


def msg(
    type: MsgType,
    *,
    id: str | None = None,
    **payload: Any,
) -> dict[str, Any]:
    out: dict[str, Any] = {"type": type, **payload}
    if id is not None:
        out["id"] = id
    return out
