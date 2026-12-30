"""Keep link tokens out of the relay's request and WebSocket log lines.

This uses the same approach as the host GUI's ``gui/log_redaction.py`` (rewrite uvicorn's arguments before
a handler formats them), kept here because the relay image ships no ``podcast_mcp.gui``. It is
stricter: a path the relay does not know is not logged at all, so a mistyped or oddly shaped
link cannot put its token in the log, and no query string is logged.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import quote, unquote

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
    r"|rec|r|mcp)/+(?P<token>[^/]+)(?P<rest>(?:/.*)?)"
)
_WITHHELD = "/<redacted>"


def redact_path(target: str) -> str:
    """*target* (a path, maybe with a query) with nothing in it that opens a link."""
    path, query_mark, _ = target.partition("?")
    for _ in range(3):
        path = unquote(path)
    suffix = "?<redacted>" if query_mark else ""
    if path in _PLAIN_PATHS:
        return path + suffix
    match = _TOKEN_PATH.fullmatch(path)
    # A dot segment can stand where the token is expected and push it into the rest.
    if match is None or any(part in (".", "..") for part in path.split("/")):
        return _WITHHELD + suffix
    root = re.sub("/+", "/", match["root"])
    name = "<report-id>" if "reports" in root.lower() else "<share-token>"
    rest = match["rest"].replace(match["token"], name)
    return f"/{root}/{name}{quote(rest, safe='/<>-._~')}{suffix}"


class LinkTokenFilter(logging.Filter):
    """Rewrite the path arguments of uvicorn's records; the relay's own lines pass untouched."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name.startswith("uvicorn") and isinstance(record.args, tuple):
            # Of uvicorn's arguments only a request target holds a slash.
            record.args = tuple(
                redact_path(arg) if isinstance(arg, str) and "/" in arg else arg
                for arg in record.args
            )
        return True
