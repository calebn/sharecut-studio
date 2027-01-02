"""What a guest needs to get a recording to the host, which no usage cap stops.

A link records when its capabilities hold ``join`` (a guest in the room) or ``recover`` (sending a
take later). Such a link stays open with the month spent, but only for the routes named here and
the recording room's socket, and it takes none of the host's share slots, so it serves recording
paths and nothing else. Recording links have a limit of their own. A take's own bytes are never
counted against the month. Body size, rate, concurrency and byte pacing limits apply to them as to
any other request.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from typing import Any

_RECORDING_CAPS = frozenset({"join", "recover"})
_RECORDING_PATHS = ("rec/", "api/rec/")

_TAKE_UPLOAD = ("POST", "api/rec/upload")
_SEND_ROUTES = frozenset(
    {
        _TAKE_UPLOAD,
        ("GET", "api/rec/bootstrap"),
        ("GET", "api/rec/upload"),
        ("DELETE", "api/rec/upload"),
        ("POST", "api/rec/upload/presign"),
        ("POST", "api/rec/upload/commit"),
        ("POST", "api/rec/upload/exclude"),
        ("GET", "api/rec/video/segments"),
        ("POST", "api/rec/video/segments/presign"),
        ("POST", "api/rec/video/segments/complete"),
    }
)
_PAGE_METHODS = frozenset({"GET", "HEAD"})


def can_record(capabilities: Iterable[str]) -> bool:
    return not _RECORDING_CAPS.isdisjoint(capabilities)


def in_keeping_order(
    rows: Sequence[dict[str, Any]], *, live: Collection[str], connected: Collection[str]
) -> list[dict[str, Any]]:
    """The host's links, those to keep under a limit first; the host lists them oldest first.

    Other links keep their place, so one already live stays ahead of a new one. A recording link
    a guest is connected on comes first, then a room's invite, then the newest.
    """

    def rank(item: tuple[int, dict[str, Any]]) -> tuple[bool, bool, int]:
        position, row = item
        token = str(row.get("token") or "")
        capabilities = [str(c) for c in (row.get("capabilities") or [])]
        if can_record(capabilities):
            return token not in connected, "join" not in capabilities, -position
        return token not in live, False, position

    return [row for _, row in sorted(enumerate(rows), key=rank)]


def is_recording_path(path_suffix: str) -> bool:
    return path_suffix.startswith(_RECORDING_PATHS)


def is_send_route(method: str, path_suffix: str) -> bool:
    """True for the room page, its assets and the calls that send a take."""
    if method in _PAGE_METHODS and (path_suffix == "rec/" or path_suffix.startswith("rec/assets/")):
        return True
    return (method, path_suffix) in _SEND_ROUTES


def is_take_upload(method: str, path_suffix: str) -> bool:
    return (method, path_suffix) == _TAKE_UPLOAD
