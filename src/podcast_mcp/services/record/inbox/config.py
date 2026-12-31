"""Which upload service recovery pages may use, as the operator set it."""

from __future__ import annotations

import ipaddress
import re

from podcast_mcp import settings
from podcast_mcp.config.runtime import RuntimeConfigError, normalize_exact_origin

GUEST_INBOX_ORIGIN_VARIABLE = "PODCAST_GUEST_INBOX_ORIGIN"

#: The hosts a browser page accepts over http (``broker.ts``).
_HTTP_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]"})
_ORIGIN = re.compile(
    r"(?P<scheme>https?)://(?P<host>\[[0-9a-f:]+\]|[a-z0-9_-]+(\.[a-z0-9_-]+)*\.?)(:\d+)?"
)
_NUMBER = re.compile(r"\d+|0x[0-9a-f]*")


def guest_inbox_origin() -> str | None:
    """The configured origin as a browser writes it, or None: unset or invalid means off."""
    value = settings.text(GUEST_INBOX_ORIGIN_VARIABLE)
    # What urlparse would drop or a browser would rewrite is refused, not cleaned.
    if not value.isascii() or any(c.isspace() or c in "?#@;" for c in value):
        return None
    try:
        origin = normalize_exact_origin(GUEST_INBOX_ORIGIN_VARIABLE, value)
    except RuntimeConfigError:
        return None
    match = _ORIGIN.fullmatch(origin)
    if match is None or (match["scheme"] == "http" and match["host"] not in _HTTP_HOSTS):
        return None
    # urlparse drops the brackets of a form such as [v1.host], which would name another host.
    if "[" in value and not match["host"].startswith("["):
        return None
    return origin if _is_canonical(match["host"]) else None


def _is_canonical(host: str) -> bool:
    """Whether a browser keeps this address as written; it rewrites other spellings."""
    try:
        if host.startswith("["):
            return host[1:-1] == ipaddress.IPv6Address(host[1:-1]).compressed
        if _NUMBER.fullmatch(host.rstrip(".").rsplit(".", 1)[-1]):
            return host == str(ipaddress.IPv4Address(host))
    except ValueError:
        return False
    return True
