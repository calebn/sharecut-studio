"""What a guest needs to get a recording to the host, which no usage cap stops.

A link records when its capabilities hold ``join`` (a guest in the room) or ``recover`` (sending a
take later). Such a link stays open with the month spent, but only for the routes named here and
the recording room's socket, and it takes none of the host's share slots, so it serves recording
paths and nothing else. A take's own bytes are never counted against the month. Body size, rate,
concurrency and byte pacing limits apply to them as to any other request.
"""

from __future__ import annotations

from collections.abc import Iterable

_RECORDING_CAPS = frozenset({"join", "recover"})
_RECORDING_PATHS = ("rec/", "api/rec/")

# The take's bytes: not counted against the month.
_TAKE_UPLOAD = ("POST", "api/rec/upload")
_SEND_ROUTES = frozenset(
    {
        _TAKE_UPLOAD,
        ("GET", "api/rec/bootstrap"),
        ("GET", "api/rec/upload"),
        ("DELETE", "api/rec/upload"),
        ("POST", "api/rec/upload/presign"),
        ("POST", "api/rec/upload/commit"),
        ("GET", "api/rec/video/segments"),
        ("POST", "api/rec/video/segments/presign"),
        ("POST", "api/rec/video/segments/complete"),
    }
)
_PAGE_METHODS = frozenset({"GET", "HEAD"})


def can_record(capabilities: Iterable[str]) -> bool:
    return not _RECORDING_CAPS.isdisjoint(capabilities)


def is_recording_path(path_suffix: str) -> bool:
    return path_suffix.startswith(_RECORDING_PATHS)


def is_send_route(method: str, path_suffix: str) -> bool:
    """True for the room page, its assets and the calls that send a take."""
    if method in _PAGE_METHODS and (path_suffix == "rec/" or path_suffix.startswith("rec/assets/")):
        return True
    return (method, path_suffix) in _SEND_ROUTES


def is_take_upload(method: str, path_suffix: str) -> bool:
    return (method, path_suffix) == _TAKE_UPLOAD
