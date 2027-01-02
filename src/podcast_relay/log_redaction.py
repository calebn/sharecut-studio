"""Keep link tokens out of the relay's request and WebSocket log lines.

This uses the same approach as the host GUI's ``gui/log_redaction.py`` (rewrite uvicorn's arguments before
a handler formats them), kept here because the relay image ships no ``podcast_mcp.gui``. It is
stricter. A request target is logged only in a known shape: one of the tokenless paths, or a link
root, then a segment shaped like a token (masked), then only known route words, with an id after
one of them shown as ``<id>``. Any other path is ``/<redacted>``, and a query string is
``?<redacted>``.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import unquote

from podcast_relay.notice import CONTINUE_PATH
from podcast_relay.offline import OFFLINE_RECORD_SCRIPT_PATH

# Logged as they are. A route with no token in its path belongs here, or its lines are withheld.
_PLAIN_PATHS = frozenset(
    {
        "/",
        "/healthz",
        "/llms.txt",
        "/tunnel",
        "/api/reports",
        "/api/reports/capabilities",
        "/api/relay/enroll",
        "/api/relay/enroll/renew",
        "/api/relay/csp-report",
        CONTINUE_PATH,
        OFFLINE_RECORD_SCRIPT_PATH,
    }
)
# The segment after one of these is a link token, or a report id that downloads its bundle.
# A longer root comes before the shorter one it starts with.
_TOKEN_PATH = re.compile(
    r"(?i)/+(?P<root>api/+(?:reports/+bundles|reports|shares/+record|shares|review|rec|mcp)"
    r"|rec|r|mcp)/+(?P<token>[A-Za-z0-9_-]{8,})(?P<rest>(?:/.*)?)"
)
# The words that may follow the token: those of the host's token routes.
_ROUTE_WORDS = frozenset(
    """
    actions approval archive audio audition-context audition-context-image bootstrap boundary
    cancel caption command comments commit complete context daw deliver document done edit
    edit-impact events exclude export features feed files frame ice-servers jobs listen-undo listen-update
    manifest mcp media meta move-lane-span over pause peaks pending-preview pending-preview-image
    picture pipeline presign project proxy qr range-audio refine render-preview replace
    replacement-preview replies restore revoke run segments social-clips speaker split state
    status tiles transcript upload video vocabulary waive waveform waveform-snap
    word-timing-context write ws
    """.split()  # noqa: SIM905
)
# How many segments after a word may be ids.
_IDS_AFTER = {
    "actions": 1,
    "caption": 1,
    "comments": 1,
    "jobs": 1,
    "over": 1,
    "proxy": 3,
    "render-preview": 1,
    "tiles": 1,
    "upload": 1,
}
# Everything after one of these words is one id, slashes and all.
_TAIL_AFTER = frozenset({"files", "picture"})
_WITHHELD = "/<redacted>"


def _route_shape(rest: str) -> str | None:
    """*rest* (what follows the token) with its ids named, or None if it is no known shape."""
    shape: list[str] = []
    ids = 0
    segments = rest.split("/")
    for index, segment in enumerate(segments):
        if not segment:
            shape.append(segment)
        elif segment in _ROUTE_WORDS:
            shape.append(segment)
            ids = _IDS_AFTER.get(segment, 0)
            if segment in _TAIL_AFTER and any(segments[index + 1 :]):
                shape.append("<id>")
                break
        elif ids:
            shape.append("<id>")
            ids -= 1
        else:
            return None
    return "/".join(shape)


def redact_path(target: str) -> str:
    """*target* (a path, maybe with a query) with nothing in it that opens a link."""
    path, query_mark, _ = target.partition("?")
    for _ in range(3):
        path = unquote(path)
    suffix = "?<redacted>" if query_mark else ""
    if path in _PLAIN_PATHS:
        return path + suffix
    match = _TOKEN_PATH.fullmatch(path)
    # A dot segment would be taken for an id.
    if match is None or any(part in (".", "..") for part in path.split("/")):
        return _WITHHELD + suffix
    rest = _route_shape(match["rest"])
    if rest is None:
        return _WITHHELD + suffix
    root = re.sub("/+", "/", match["root"])
    name = "<report-id>" if "reports" in root.lower() else "<share-token>"
    return f"/{root}/{name}{rest}{suffix}"


def _target_index(message: object) -> int | None:
    """Where a uvicorn request or WebSocket line takes its request target."""
    if isinstance(message, str):
        if '"%s %s HTTP/' in message:
            return 2
        if '"WebSocket %s"' in message:
            return 1
    return None


class LinkTokenFilter(logging.Filter):
    """Rewrite the path arguments of uvicorn's records; the relay's own lines pass untouched."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name.startswith("uvicorn") and isinstance(record.args, tuple):
            # The target of a request line, with or without a slash, and any other path.
            target = _target_index(record.msg)
            record.args = tuple(
                redact_path(arg)
                if isinstance(arg, str) and (index == target or "/" in arg)
                else arg
                for index, arg in enumerate(record.args)
            )
        return True


CAP_REACHED = "relay byte cap reached"


class CapAbortFilter(logging.Filter):
    """Rewrite uvicorn's traceback for a response the byte cap aborted into one warning line."""

    def filter(self, record: logging.LogRecord) -> bool:
        error = record.exc_info[1] if record.exc_info else None
        if isinstance(error, RuntimeError) and str(error) == CAP_REACHED:
            record.levelno, record.levelname = logging.WARNING, "WARNING"
            record.msg, record.args = f"{CAP_REACHED}; response ended early", ()
            record.exc_info = record.exc_text = None
        return True
