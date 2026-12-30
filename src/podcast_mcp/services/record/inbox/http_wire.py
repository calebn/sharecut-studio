"""The host routes' JSON, decoded strictly (``docs/guest-inbox.md`` § Wire protocol). Pure.

Anything that does not decode is a ``ValueError``: one bad item fails its whole page, because
leaving it out would look like a closed envelope and delete a held file. Unknown reply fields
are ignored; a missing one, a wrong type or an unknown enum value is not.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, get_args

from podcast_mcp.engines.guest_inbox import (
    CloseCause,
    HostFetched,
    HostLanded,
    HostNeedsReview,
    NeedsReviewReason,
    PartStaged,
    Rejected,
    RejectReason,
)
from podcast_mcp.engines.guest_inbox_capability import (
    InboxCapability,
    Revocation,
    checked_capability,
)
from podcast_mcp.engines.guest_inbox_host_port import (
    AttemptRef,
    ClosedView,
    HostEvent,
    HostRevocationKind,
    InboxStateView,
    ListedAttempt,
    ListedStateView,
    NeedsReviewView,
    Page,
    PickedUpView,
    SavedView,
    StagedView,
    UploadingView,
)
from podcast_mcp.engines.guest_inbox_wire import (
    HEADER_LEN_2,
    MANIFEST_OBJECT,
    CapabilityId,
    EnvelopeId,
    KeyId,
    Sha256,
)
from podcast_mcp.util.coded_error import CodedValueError

NS_PER_MS = 1_000_000
MAX_TIME_MS = 2**53 - 1
MAX_CT_LEN = 16 * 1024 * 1024
_CURSOR = re.compile(r"[A-Za-z0-9_.~-]{1,512}")
_PART_NAME = re.compile(r"p[0-9]{5}\.bin")
_HEX = re.compile(r"(?:[0-9a-f]{2})*")
_ERROR_CODES = (
    "bad_request",
    "unauthorized",
    "forbidden",
    "turnstile_required",
    "turnstile_failed",
    "not_found",
    "object_gone",
    "too_large",
    "rate_limited",
    "unavailable",
    "internal",
    "conflict",
    "not_entitled",
)


def _bad(message: str) -> CodedValueError:
    return CodedValueError(message, code="inbox_broker_bad_reply")


def is_cursor(value: object) -> bool:
    return isinstance(value, str) and _CURSOR.fullmatch(value) is not None


def is_object_name(value: object) -> bool:
    return isinstance(value, str) and (
        value == MANIFEST_OBJECT or _PART_NAME.fullmatch(value) is not None
    )


def _object(value: object) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise _bad("expected an object")
    return value


def _field(value: Mapping[str, Any], name: str) -> Any:
    if name not in value:
        raise _bad(f"missing {name}")
    return value[name]


def _bytes(value: object, length: int) -> bytes:
    if not isinstance(value, str) or len(value) != 2 * length or not _HEX.fullmatch(value):
        raise _bad("expected lowercase hex of exact length")
    return bytes.fromhex(value)


def _int(value: object, low: int, high: int) -> int:
    # ``type`` rather than ``isinstance``: a bool is not a number here.
    if type(value) is not int or not low <= value <= high:
        raise _bad("number out of range")
    return value


def _choice(value: object, kind: Any) -> Any:
    if not isinstance(value, str) or value not in get_args(kind):
        raise _bad("unknown enum value")
    return value


def _time_ns(value: Mapping[str, Any], name: str) -> int:
    return _int(_field(value, name), 0, MAX_TIME_MS) * NS_PER_MS


def decode_state(value: object) -> InboxStateView:
    raw = _object(value)
    kind = _field(raw, "kind")
    if kind == "uploading":
        return UploadingView()
    if kind == "saved":
        return SavedView()
    if kind == "closed":
        detail = _field(raw, "detail")
        if detail is not None and not isinstance(detail, str):
            raise _bad("detail must be a string or null")
        return ClosedView(_choice(_field(raw, "cause"), CloseCause), detail)
    if kind not in ("staged", "picked_up", "needs_review"):
        raise _bad("unknown state")
    times = _time_ns(raw, "completedMs"), _time_ns(raw, "expiresMs")
    if kind == "staged":
        return StagedView(*times)
    if kind == "picked_up":
        return PickedUpView(*times)
    return NeedsReviewView(*times, _choice(_field(raw, "reason"), NeedsReviewReason))


def _listed_state(value: object) -> ListedStateView:
    state = decode_state(value)
    if isinstance(state, SavedView):
        raise _bad("a saved attempt is not listed")
    return state


def _objects(value: object) -> Mapping[str, PartStaged]:
    out: dict[str, PartStaged] = {}
    for name, item in _object(value).items():
        if not is_object_name(name):
            raise _bad("bad object name")
        raw = _object(item)
        out[name] = PartStaged(
            _int(_field(raw, "ctLen"), 1, MAX_CT_LEN),
            Sha256(_bytes(_field(raw, "ctSha256"), 32)),
        )
    return out


def _attempt(value: object) -> ListedAttempt:
    raw = _object(value)
    ref = AttemptRef(
        CapabilityId(_bytes(_field(raw, "capabilityId"), 16)),
        EnvelopeId(_bytes(_field(raw, "envelopeId"), 16)),
        Sha256(_bytes(_field(raw, "headerHash"), 32)),
    )
    # The header is not parsed: pickup checks headers itself.
    return ListedAttempt(
        ref,
        _bytes(_field(raw, "header"), HEADER_LEN_2),
        _listed_state(_field(raw, "state")),
        _objects(_field(raw, "objects")),
    )


def decode_page(value: object) -> Page:
    raw = _object(value)
    attempts = _field(raw, "attempts")
    if not isinstance(attempts, list):
        raise _bad("attempts must be a list")
    cursor = _field(raw, "nextCursor")
    if cursor is not None and not is_cursor(cursor):
        raise _bad("bad cursor")
    return Page(tuple(_attempt(item) for item in attempts), cursor)


def decode_report(status: int, value: object) -> InboxStateView | Rejected:
    """A 200 state or a 409 rejection; status and body must agree."""
    raw = _object(value)
    if status == 200:
        return decode_state(_field(raw, "state"))
    if status != 409 or _field(raw, "kind") != "rejected":
        raise _bad("not an answer to an event")
    return Rejected(_choice(_field(raw, "reason"), RejectReason))


def error_code(value: object) -> str | None:
    """The protocol's own code of an error reply, never other text a broker sent."""
    code = value.get("code") if isinstance(value, dict) else None
    return code if code in _ERROR_CODES else None


def decode_registered(value: object) -> int:
    """The stored expiry in ns."""
    raw = _object(value)
    decode_done(raw)
    return _time_ns(raw, "notAfterMs")


def decode_done(value: object) -> None:
    if _field(_object(value), "kind") != "ok":
        raise _bad("not an ok")


def encode_registration(
    cap: InboxCapability, token_hash: Sha256, not_after_ns: int
) -> Mapping[str, object]:
    """Key ids are derived by the broker, and the workspace comes from the credential."""
    keys = checked_capability(cap).public_keys
    return {
        "tokenHash": token_hash.hex(),
        "suiteId": int(cap.suite_id),
        "inboxPk": keys.inbox_pk.hex(),
        "recoveryPk": keys.recovery_pk.hex(),
        "takeRefs": sorted(ref.hex() for ref in cap.take_refs),
        "maxSegmentsPerTake": cap.max_segments_per_take,
        "maxBytes": cap.max_bytes,
        "notAfterMs": not_after_ns // NS_PER_MS,
    }


def encode_renewal(not_after_ns: int) -> Mapping[str, int]:
    return {"notAfterMs": not_after_ns // NS_PER_MS}


def _revocation(revocation: Revocation) -> Mapping[str, object]:
    if revocation.kind not in get_args(HostRevocationKind):
        raise CodedValueError("a host may not state this revocation", code="inbox_bad_revocation")
    takes = revocation.take_refs
    return {
        "kind": revocation.kind,
        "atMs": revocation.at_ns // NS_PER_MS,
        "seq": revocation.seq,
        "takeRefs": None if takes is None else sorted(ref.hex() for ref in takes),
    }


def encode_revocations(revocations: Sequence[Revocation]) -> Mapping[str, object]:
    return {"revocations": [_revocation(item) for item in revocations]}


def encode_retired_key(key: KeyId) -> Mapping[str, str]:
    return {"keyId": key.hex()}


def encode_event(event: HostEvent) -> Mapping[str, str]:
    if isinstance(event, HostFetched):
        return {"type": "host_fetched"}
    if isinstance(event, HostLanded):
        return {"type": "host_landed", "savedMac": event.saved_mac.hex()}
    if isinstance(event, HostNeedsReview):
        return {"type": "host_needs_review", "reason": event.reason}
    return {"type": "host_refused", "kind": event.kind}
