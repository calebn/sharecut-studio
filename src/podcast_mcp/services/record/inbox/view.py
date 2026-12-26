"""What the last pickup pass left in temporary storage, as a small file the host's screen reads.

The file is a view: the next pass rewrites it, and pickup never reads it back. It holds no
token, key, digest, capability id, name or path. Imports no cipher, so the GUI route can read
it on a host without ``cryptography``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, assert_never, cast, get_args

from typing_extensions import TypedDict

from podcast_mcp.services.record.inbox.outcomes import (
    About,
    Deferred,
    Elsewhere,
    InReview,
    PickupOutcome,
    Refused,
    SavedToProject,
    Unmatched,
    Waiting,
)
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.coded_error import CodedValueError

log = logging.getLogger(__name__)

VIEW_VERSION = 1
VIEW_FILENAME = "inbox_view.json"
# The last instant of the year 9999: a later stamp cannot be written as a date.
_MAX_NS = 253_402_300_799 * 10**9

ItemState = Literal["waiting", "needs_attention"]
ItemReason = Literal[
    "queued",
    "take_open",
    "unchecked",
    "first_take",
    "room_tone_exists",
    "refetch",
    "disk_full",
    "land_failed",
    "landed_different",
    "no_key",
    "record_damaged",
    "upload_refused",
    "past_removal",
    "unknown_session",
    "recovered",
    "unverified",
    "unmatched",
    "other",
]

_warned: set[Path] = set()


@dataclass(frozen=True)
class ViewItem:
    envelope_id: str
    state: ItemState
    reason: ItemReason
    about: About | None
    segment_index: int
    """From the checked header; which of the take's segments the envelope holds."""
    duration_ms: int
    completed_ns: int
    expires_ns: int


@dataclass(frozen=True)
class InboxView:
    checked_ns: int
    items: tuple[ViewItem, ...]


def shown_as(outcome: PickupOutcome) -> tuple[ItemState, ItemReason] | None:
    """How the host's screen shows an envelope's outcome, or None when it shows nothing."""
    match outcome:
        case SavedToProject() | Refused() | Elsewhere():
            return None
        case Unmatched():
            return "needs_attention", "unmatched"
        case Waiting(why=why):
            match why:
                case "room_tone_first_take":
                    return "waiting", "first_take"
                case "room_tone_host":
                    return "waiting", "room_tone_exists"
                case _:
                    assert_never(why)
        case InReview(reason=reason):
            match reason:
                case "refetch":
                    return "waiting", "refetch"
                case (
                    "land_failed" | "landed_different" | "no_key" | "unknown_session" | "recovered"
                ):
                    return "needs_attention", reason
                case "recovered_unverified":
                    return "needs_attention", "unverified"
                case "unknown_refusal":
                    return "needs_attention", "other"
                case _:
                    assert_never(reason)
        case Deferred(why=deferred):
            match deferred:
                case "land_busy":
                    return "waiting", "queued"
                case "take_open" | "unchecked":
                    return "waiting", deferred
                case "disk_full" | "upload_refused" | "past_removal":
                    return "needs_attention", deferred
                case "key_unreadable" | "capability_unreadable":
                    return "needs_attention", "record_damaged"
                case "not_staged" | "object_gone" | "proof_rejected" | "listing_damaged":
                    return None
                case _:
                    assert_never(deferred)
        case _:
            assert_never(outcome)


class _Row(TypedDict):
    envelope_id: str
    state: ItemState
    reason: ItemReason
    session_id: str | None
    participant_id: str | None
    take_index: int | None
    segment_index: int
    duration_ms: int
    completed_ns: int
    expires_ns: int


def _row(item: ViewItem) -> _Row:
    about = item.about
    return {
        "envelope_id": item.envelope_id,
        "state": item.state,
        "reason": item.reason,
        "session_id": None if about is None else about.session_id,
        "participant_id": None if about is None else about.participant_id,
        "take_index": None if about is None else about.take_index,
        "segment_index": item.segment_index,
        "duration_ms": item.duration_ms,
        "completed_ns": item.completed_ns,
        "expires_ns": item.expires_ns,
    }


def write_view(record_dir: Path, view: InboxView) -> None:
    """Replace the view; a view with no items removes the file."""
    path = record_dir / VIEW_FILENAME
    if not view.items:
        path.unlink(missing_ok=True)
        return
    write_json_atomic(
        path,
        {
            "version": VIEW_VERSION,
            "checked_ns": view.checked_ns,
            "items": [_row(item) for item in view.items],
        },
        mode=0o600,
    )


def _unreadable(what: str) -> CodedValueError:
    return CodedValueError(what, code="inbox_view_unreadable")


def _ns(value: object) -> int:
    if type(value) is not int or not 0 <= value <= _MAX_NS:
        raise _unreadable("not a time")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise _unreadable("not text")
    return value


def _index(value: object) -> int:
    if type(value) is not int or value < 0:
        raise _unreadable("not a segment")
    return value


def _about(row: dict[str, Any]) -> About | None:
    session_id, participant_id = row.get("session_id"), row.get("participant_id")
    if session_id is None and participant_id is None:
        return None
    take_index = row.get("take_index")
    if take_index is not None and (type(take_index) is not int or take_index < 0):
        raise _unreadable("not a take")
    return About(_text(session_id), _text(participant_id), take_index)


def _item(row: object) -> ViewItem:
    if not isinstance(row, dict):
        raise _unreadable("not a row")
    state = row.get("state")
    if state not in get_args(ItemState):
        raise _unreadable("not a state")
    reason = _text(row.get("reason"))
    return ViewItem(
        envelope_id=_text(row.get("envelope_id")),
        state=cast(ItemState, state),
        reason=cast(ItemReason, reason if reason in get_args(ItemReason) else "other"),
        about=_about(row),
        segment_index=_index(row.get("segment_index")),
        duration_ms=_ns(row.get("duration_ms")),
        completed_ns=_ns(row.get("completed_ns")),
        expires_ns=_ns(row.get("expires_ns")),
    )


def read_view(record_dir: Path, now_ns: int) -> InboxView | None:
    """The unexpired items of the last pass; None when there is no readable view. Never raises."""
    path = record_dir / VIEW_FILENAME
    try:
        data = load_json_object(path)
        if data is None:
            return None
        if data.get("version") != VIEW_VERSION or not isinstance(data.get("items"), list):
            raise _unreadable("not a view this version reads")
        checked_ns = _ns(data.get("checked_ns"))
    except (OSError, ValueError, RecursionError) as exc:
        if path not in _warned:
            _warned.add(path)
            log.warning("cannot read the guest inbox view %s: %s", path, exc)
        return None
    items: list[ViewItem] = []
    for row in data["items"]:
        try:
            item = _item(row)
        except ValueError:
            continue
        if item.expires_ns > now_ns:
            items.append(item)
    return InboxView(checked_ns, tuple(items))
