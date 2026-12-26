"""One guest receipt function for every path of the guest inbox engine (#5268)."""

from __future__ import annotations

import re
from dataclasses import replace
from itertools import permutations
from pathlib import Path
from typing import get_args

import pytest
from tests.guest_inbox_fixtures import (
    LINK_SECRET,
    NOW,
    decision,
    make_cap_state,
    make_capability,
    part_arrival,
    plain_header,
    run,
    saved_mac,
    staged_state,
    wav_sha,
)

from podcast_mcp.engines.guest_inbox import (
    REVOCATION_CLOSE,
    Closed,
    GuestWithdrew,
    HostRefused,
    InboxState,
    KeyRetired,
    LocalCopy,
    RefusalKind,
    Revoked,
    Saved,
    Staged,
    Tick,
    Uploading,
    apply,
    start_envelope,
)
from podcast_mcp.engines.guest_inbox_capability import (
    CapabilityState,
    IntentGrant,
    RefusalReason,
    Refused,
    Revocation,
    RevocationKind,
    add_revocation,
    close_attempt,
    decide_intent,
    revocation_refusal,
)
from podcast_mcp.engines.guest_inbox_receipt import (
    COPY_DAMAGED,
    COPY_EXPIRED,
    COPY_EXPIRED_KEPT,
    COPY_NOT_ACCEPTED,
    COPY_NOT_AGREED,
    COPY_NOT_DELIVERED,
    COPY_NOT_FINISHED,
    COPY_PAUSED,
    COPY_UPLOADING,
    COPY_WAITING_HOST,
    COPY_WAITING_PICKUP,
    COPY_WITHDRAWN,
    HINT_ASK_HOST,
    HINT_ASK_KEEP,
    HINT_HOST_CANNOT_TAKE,
    HINT_HOST_FULL,
    HINT_HOST_UNAVAILABLE,
    HINT_KEEP,
    HINT_LINK_FULL,
    HINT_LINK_FULL_ASK,
    HINT_NEW_LINK,
    HINT_NO_COPY,
    HINT_NOT_COVERED,
    HINT_NOT_COVERED_ASK,
    HINT_RENEW_ASK,
    HINT_RENEW_LINK,
    HINT_SEND_AGAIN,
    HINT_STUCK,
    HINT_STUCK_ASK,
    HINT_TRY_LATER,
    HINT_UNREACHABLE,
    HINT_UNREACHABLE_KEEP,
    HINT_WILL_RETRY,
    GuestReceipt,
    NextAttempt,
    ReceiptCause,
    Unreachable,
    cause_of_closed,
    guest_receipt,
    receipt_for,
    refusal_receipt,
)
from podcast_mcp.engines.guest_inbox_wire import KeyId, header_hash

HEADER = plain_header()
FRESH = plain_header(segment_index=1)
FILE_SHA = wav_sha(HEADER.wav_byte_length)
COPIES: tuple[LocalCopy, ...] = ("present", "absent", "unknown")
DOC = Path(__file__).resolve().parent.parent / "docs" / "guest-inbox.md"

_PICKUP_KIND: dict[RevocationKind, RefusalKind] = {
    "link": "link_revoked",
    "removed": "participant_removed",
    "consent": "consent_withdrawn",
    "tombstone": "take_discarded",
    "guest_withdrew": "guest_withdrew",
    "key_retired": "key_retired",
}


_GONE_HINTS: dict[LocalCopy, str] = {
    "present": HINT_NEW_LINK,
    "absent": HINT_NO_COPY,
    "unknown": HINT_ASK_HOST,
}
_HINT_CODES = {
    HINT_NEW_LINK: "new_link",
    HINT_HOST_CANNOT_TAKE: "plan",
    HINT_KEEP: "keep",
    HINT_NO_COPY: "no_copy",
    HINT_ASK_HOST: "ask_host",
    HINT_ASK_KEEP: "ask_keep",
    HINT_TRY_LATER: "try_later",
    HINT_WILL_RETRY: "will_retry",
    HINT_RENEW_LINK: "renew",
    HINT_HOST_UNAVAILABLE: "host_unavailable",
    HINT_HOST_FULL: "host_full",
    HINT_RENEW_ASK: "renew_ask",
    HINT_LINK_FULL: "link_full",
    HINT_LINK_FULL_ASK: "link_full_ask",
    HINT_NOT_COVERED: "not_covered",
    HINT_NOT_COVERED_ASK: "not_covered_ask",
    HINT_STUCK: "stuck",
    HINT_STUCK_ASK: "stuck_ask",
    HINT_SEND_AGAIN: "send_again",
    HINT_UNREACHABLE: "unreachable",
    HINT_UNREACHABLE_KEEP: "unreachable_keep",
}
_TEMPORARY: tuple[RefusalReason, ...] = ("presign_unavailable", "entitlement_unavailable")
_PAUSED_HINTS: dict[RefusalReason, tuple[str, str]] = {
    "no_entitlement": (HINT_ASK_KEEP, HINT_HOST_UNAVAILABLE),
    "over_quota": (HINT_HOST_CANNOT_TAKE, HINT_HOST_FULL),
    "capacity": (HINT_HOST_CANNOT_TAKE, HINT_HOST_FULL),
    "expired": (HINT_RENEW_LINK, HINT_RENEW_ASK),
    "over_budget": (HINT_LINK_FULL, HINT_LINK_FULL_ASK),
    "out_of_scope": (HINT_NOT_COVERED, HINT_NOT_COVERED_ASK),
    "unknown_suite": (HINT_STUCK, HINT_STUCK_ASK),
    "part_invalid": (HINT_STUCK, HINT_STUCK_ASK),
}
_FRESH_HINTS: dict[RefusalReason, str] = {
    "no_entitlement": HINT_ASK_KEEP,
    "entitlement_unavailable": HINT_TRY_LATER,
    "presign_unavailable": HINT_TRY_LATER,
    "over_quota": HINT_HOST_CANNOT_TAKE,
    "capacity": HINT_HOST_CANNOT_TAKE,
    "over_budget": HINT_LINK_FULL,
    "out_of_scope": HINT_NOT_COVERED,
    "part_invalid": HINT_STUCK,
    "unknown_suite": HINT_STUCK,
    "expired": HINT_NEW_LINK,
}
_CLOSED_REFUSALS = (Refused("not_uploading"), Refused("attempt_closed"))


def _staged() -> Staged:
    state = staged_state()
    assert isinstance(state, Staged)
    return state


def _cap_state(*revocations: Revocation, expired: bool = False) -> tuple[CapabilityState, int]:
    state = make_cap_state()
    for revocation in revocations:
        state = add_revocation(state, revocation)
    return state, (state.not_after_ns + 1 if expired else NOW)


def _next(*revocations: Revocation, expired: bool = False) -> IntentGrant | Refused:
    state, now = _cap_state(*revocations, expired=expired)
    return decide_intent(decision(), make_capability(), state, FRESH, now)


def _refusal(*revocations: Revocation, expired: bool = False) -> Refused:
    refused = _next(*revocations, expired=expired)
    assert isinstance(refused, Refused)
    return refused


def _shown(
    answer: Refused | Unreachable,
    local: LocalCopy,
    next_attempt: NextAttempt,
    state: InboxState | None = None,
) -> GuestReceipt:
    return refusal_receipt(
        answer,
        state,
        link_secret=LINK_SECRET,
        envelope_id=HEADER.envelope_id,
        file_sha256=FILE_SHA,
        local_copy=local,
        next_attempt=next_attempt,
    )


def _own(
    state: InboxState,
    local: LocalCopy,
    next_attempt: NextAttempt,
) -> GuestReceipt:
    return guest_receipt(
        state,
        link_secret=LINK_SECRET,
        envelope_id=HEADER.envelope_id,
        file_sha256=FILE_SHA,
        local_copy=local,
        next_attempt=next_attempt,
    )


@pytest.mark.parametrize("expired", [False, True])
@pytest.mark.parametrize("local", COPIES)
@pytest.mark.parametrize("kind", list(get_args(RevocationKind)))
def test_a_revocation_reads_the_same_on_the_event_pickup_and_refusal_paths(
    kind: RevocationKind, local: LocalCopy, expired: bool
) -> None:
    revocation = Revocation(kind, NOW, 1)
    next_attempt = _next(revocation, expired=expired)
    assert isinstance(next_attempt, Refused)
    assert next_attempt == Refused("revoked", kind)
    event = _own(run(_staged(), [Revoked(revocation)]), local, next_attempt)
    pickup = _own(run(_staged(), [HostRefused(_PICKUP_KIND[kind])]), local, next_attempt)
    refusal = _shown(next_attempt, local, next_attempt)
    assert event == pickup == refusal
    assert not event.offers_retry
    assert event.offers_local_save is (local == "present")


@pytest.mark.parametrize("expired", [False, True])
@pytest.mark.parametrize("local", COPIES)
def test_withdrawal_and_key_retirement_events_match_their_refusals(
    local: LocalCopy, expired: bool
) -> None:
    withdrew = Revocation("guest_withdrew", NOW, 1)
    next_attempt = _refusal(withdrew, expired=expired)
    event = _own(run(_staged(), [GuestWithdrew()]), local, next_attempt)
    assert event == _shown(next_attempt, local, next_attempt)
    assert event.text == COPY_WITHDRAWN
    retired = Revocation("key_retired", NOW, 2)
    next_attempt = _refusal(retired, expired=expired)
    keyed = _own(run(_staged(), [KeyRetired(HEADER.inbox_key_id)]), local, next_attempt)
    assert keyed == _shown(next_attempt, local, next_attempt)
    assert keyed.text == (COPY_NOT_DELIVERED if local == "absent" else COPY_WAITING_HOST)
    hints = {"present": HINT_NEW_LINK, "absent": HINT_NO_COPY, "unknown": HINT_ASK_HOST}
    assert keyed.hint == hints[local]


@pytest.mark.parametrize("local", COPIES)
def test_a_key_mismatch_refusal_reads_as_a_retired_key(local: LocalCopy) -> None:
    other = replace(make_capability(), inbox_key_id=KeyId(b"\x00" * 8))
    refused = decide_intent(decision(), other, make_cap_state(), FRESH, NOW)
    assert refused == Refused("key_mismatch")
    retired = _own(run(_staged(), [KeyRetired(HEADER.inbox_key_id)]), local, refused)
    assert _shown(refused, local, refused) == retired


@pytest.mark.parametrize("expired", [False, True])
@pytest.mark.parametrize("local", COPIES)
@pytest.mark.parametrize("cause", ["bad_origin", "bad_digest", "undecryptable"])
def test_a_damaged_transfer_reads_the_same_at_pickup_and_in_the_event(
    cause: RefusalKind, local: LocalCopy, expired: bool
) -> None:
    next_attempt = _next(expired=expired)
    receipt = _own(run(_staged(), [HostRefused(cause)]), local, next_attempt)
    assert receipt.text == COPY_DAMAGED
    assert receipt.offers_retry is (local == "present" and not expired)
    assert receipt.offers_local_save is (local == "present")
    assert receipt == _own(Closed("damaged", cause), local, next_attempt)


@pytest.mark.parametrize("local", COPIES)
@pytest.mark.parametrize("kind", ["removed", "tombstone", "guest_withdrew"])
def test_a_removed_or_withdrawn_guest_never_gets_send_again_on_a_damaged_upload(
    kind: RevocationKind, local: LocalCopy
) -> None:
    next_attempt = _refusal(Revocation(kind, NOW, 1), expired=True)
    for state in (Closed("damaged", "bad_digest"), Closed("abandoned"), Closed("expired")):
        receipt = _own(state, local, next_attempt)
        assert not receipt.offers_retry
        if state.cause == "expired" and kind == "removed":
            assert receipt.text == (COPY_EXPIRED_KEPT if local == "present" else COPY_EXPIRED)
        else:
            assert receipt == _shown(next_attempt, local, next_attempt)


@pytest.mark.parametrize("local", COPIES)
@pytest.mark.parametrize("kind", list(get_args(RevocationKind)))
def test_an_expired_upload_keeps_its_words_beside_a_removal_or_link_revocation(
    kind: RevocationKind, local: LocalCopy
) -> None:
    next_attempt = Refused("revoked", kind)
    receipt = _own(Closed("expired"), local, next_attempt)
    assert not receipt.offers_retry
    hints = {"link": HINT_NEW_LINK, "removed": HINT_KEEP}
    if kind not in hints:
        assert receipt == _shown(next_attempt, local, next_attempt)
        return
    assert receipt.phase == "expired"
    assert receipt.text == (COPY_EXPIRED_KEPT if local == "present" else COPY_EXPIRED)
    assert receipt.offers_local_save is (local == "present")
    copy_hints = {"present": hints[kind], "absent": HINT_NO_COPY, "unknown": HINT_ASK_HOST}
    assert receipt.hint == copy_hints[local]


@pytest.mark.parametrize("local", COPIES)
def test_an_expired_link_gets_the_new_link_hint_instead_of_a_send_again_loop(
    local: LocalCopy,
) -> None:
    gone = _next(expired=True)
    assert gone == Refused("expired")
    for state in (Closed("expired"), Closed("abandoned"), Closed("part_conflict")):
        receipt = _own(state, local, gone)
        assert not receipt.offers_retry
        assert receipt.hint == _GONE_HINTS[local]
    refused = _shown(gone, local, gone)
    assert refused.text == (COPY_NOT_DELIVERED if local == "absent" else COPY_WAITING_HOST)
    assert not refused.offers_retry
    assert refused.hint == _GONE_HINTS[local]


@pytest.mark.parametrize("local", COPIES)
def test_send_again_is_offered_exactly_when_a_new_attempt_would_be_granted(
    local: LocalCopy,
) -> None:
    granted = _next()
    assert isinstance(granted, IntentGrant)
    for state in (
        Closed("abandoned"),
        Closed("part_conflict"),
        Closed("expired"),
        Closed("damaged", "bad_digest"),
    ):
        receipt = _own(state, local, granted)
        assert receipt.offers_retry is (local == "present")
        assert "again" not in receipt.hint.lower() or local == "present"
    reasons: tuple[RefusalReason, ...] = ("no_entitlement", "capacity", "over_budget")
    for reason in reasons:
        assert not _own(Closed("abandoned"), local, Refused(reason)).offers_retry


@pytest.mark.parametrize("local", COPIES)
def test_the_expired_hint_never_tells_a_guest_without_a_copy_to_send_it_again(
    local: LocalCopy,
) -> None:
    receipt = _own(Closed("expired"), local, _next())
    if local == "present":
        assert receipt.text == COPY_EXPIRED_KEPT
        assert receipt.offers_retry
    else:
        assert receipt.text == COPY_EXPIRED
        assert not receipt.offers_retry
        assert receipt.hint == _GONE_HINTS[local]
        assert "send" not in receipt.hint.lower()


def test_a_refusal_never_replaces_a_more_accurate_envelope_state() -> None:
    granted = _next()
    uploading = start_envelope(HEADER, NOW)
    staged = _staged()
    own_staged = _own(staged, "present", granted)
    assert own_staged.text == COPY_WAITING_PICKUP
    for refused in _CLOSED_REFUSALS:
        assert _shown(refused, "present", granted, staged) == own_staged
    idle_later = NOW + 4 * 24 * 3_600 * 1_000_000_000
    lapsed = apply(uploading, Tick(), idle_later)
    assert lapsed == Closed("abandoned")
    own_abandoned = _own(lapsed, "present", granted)
    assert own_abandoned.offers_retry
    for refused in _CLOSED_REFUSALS:
        assert _shown(refused, "present", granted, lapsed) == own_abandoned
    bare = _shown(Refused("attempt_closed"), "present", granted)
    assert bare.text == COPY_NOT_DELIVERED
    assert bare.offers_retry


@pytest.mark.parametrize("local", COPIES)
def test_a_part_conflict_presign_refusal_offers_what_the_event_offers(local: LocalCopy) -> None:
    granted = _next()
    event = _own(Closed("part_conflict"), local, granted)
    refusal = _shown(Refused("part_conflict"), local, granted)
    assert refusal == event
    assert refusal.offers_retry is (local == "present")


def test_waiting_for_pickup_offers_the_local_copy_when_there_is_one() -> None:
    granted = _next()
    for state in (_staged(),):
        present = _own(state, "present", granted)
        assert present.text == COPY_WAITING_PICKUP
        assert present.offers_local_save
        assert not present.offers_retry
        assert not _own(state, "absent", granted).offers_local_save
        assert not _own(state, "unknown", granted).offers_local_save
    uploading = _own(Uploading(HEADER, {}, None, NOW), "present", granted)
    assert not uploading.offers_local_save


def test_consent_that_was_not_given_has_its_own_words() -> None:
    receipt = receipt_for("not_agreed", "present", _next())
    assert receipt.text == COPY_NOT_AGREED
    assert receipt.text != COPY_NOT_ACCEPTED
    closed = _own(run(_staged(), [HostRefused("consent_withdrawn")]), "present", _next())
    assert closed == receipt
    host_kinds: tuple[RefusalKind, ...] = (
        "scope_mismatch",
        "participant_removed",
        "take_discarded",
        "link_revoked",
    )
    for kind in host_kinds:
        refused = _own(run(_staged(), [HostRefused(kind)]), "present", _next())
        assert refused.text == COPY_NOT_ACCEPTED


def test_a_closed_attempt_refusal_still_offers_send_again_on_a_fresh_header() -> None:
    state, now = _cap_state()
    closed = close_attempt(state, header_hash(HEADER))
    again = decide_intent(decision(), make_capability(), closed, HEADER, now)
    assert again == Refused("attempt_closed")
    fresh = decide_intent(decision(), make_capability(), closed, FRESH, now)
    assert isinstance(fresh, IntentGrant)
    assert _shown(again, "present", fresh).offers_retry
    assert not _shown(again, "absent", fresh).offers_retry


def _doc_rows() -> dict[str, list[str]]:
    rows: dict[str, list[str]] = {}
    for line in DOC.read_text().splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        match = re.fullmatch(r"`([a-z_]+)`", cells[0]) if cells else None
        if match and len(cells) == 5 and match.group(1) in get_args(ReceiptCause):
            rows[match.group(1)] = cells
    return rows


def _expected_row(cause: ReceiptCause) -> list[str]:
    reasons: tuple[RefusalReason, ...] = (
        "expired",
        "over_quota",
        "out_of_scope",
        "no_entitlement",
        "entitlement_unavailable",
        "presign_unavailable",
        "capacity",
        "over_budget",
        "unknown_suite",
    )
    attempts = (_next(), *(Refused(reason) for reason in reasons), Unreachable())
    if cause == "expired":
        # The two revocations that leave its words; the others replace the cause.
        attempts += (Refused("revoked", "link"), Refused("revoked", "removed"))
    texts: list[str] = []
    hints: list[str] = []
    local_save = retry = False
    for local in COPIES:
        for attempt in attempts:
            receipt = receipt_for(cause, local, attempt)
            texts += [receipt.text] if receipt.text not in texts else []
            hints += [receipt.hint] if receipt.hint and receipt.hint not in hints else []
            local_save = local_save or receipt.offers_local_save
            retry = retry or receipt.offers_retry
    return [
        f"`{cause}`",
        " or ".join(texts),
        "when a copy is present" if local_save else "never",
        "when a copy is present and a new attempt would be granted" if retry else "never",
        ", ".join(f"`{_HINT_CODES[h]}`" for h in hints) if hints else "none",
    ]


def test_the_doc_spells_out_every_hint_code() -> None:
    doc = DOC.read_text()
    for hint, code in _HINT_CODES.items():
        assert f'- `{code}`: "{hint}"' in doc


def _staged_parts() -> InboxState:
    state = apply(start_envelope(HEADER, NOW), part_arrival(HEADER, 0), NOW)
    assert isinstance(state, Uploading)
    return state


def _live() -> InboxState:
    return start_envelope(HEADER, NOW)


@pytest.mark.parametrize("local", COPIES)
@pytest.mark.parametrize("reason", list(_TEMPORARY))
@pytest.mark.parametrize("attempt", ["granted", "capacity", "over_budget"])
def test_a_temporary_refusal_on_a_live_attempt_keeps_uploading(
    reason: RefusalReason, local: LocalCopy, attempt: str
) -> None:
    refusals: dict[str, Refused] = {
        "capacity": Refused("capacity"),
        "over_budget": Refused("over_budget"),
    }
    own = _own(_live(), local, _next())
    next_attempt = refusals.get(attempt) or _next()
    shown = _shown(Refused(reason), local, next_attempt, _live())
    assert shown.phase == "uploading"
    assert shown.bytes_staged == own.bytes_staged
    assert not shown.offers_retry
    assert shown.offers_local_save is (local == "present")
    if local == "absent":
        assert shown.text == own.text
        assert shown.hint == HINT_NO_COPY
    else:
        assert shown.text == COPY_UPLOADING
        assert shown.hint == HINT_WILL_RETRY


@pytest.mark.parametrize("local", COPIES)
@pytest.mark.parametrize("reason", list(_PAUSED_HINTS))
def test_a_lasting_refusal_on_a_live_attempt_pauses_the_upload(
    reason: RefusalReason, local: LocalCopy
) -> None:
    own = _own(_staged_parts(), local, _next())
    shown = _shown(Refused(reason), local, _next(), _staged_parts())
    assert shown.phase == "paused"
    assert shown.text == (COPY_NOT_FINISHED if local == "absent" else COPY_PAUSED)
    assert shown.bytes_staged == own.bytes_staged > 0
    assert shown.offers_local_save is (local == "present")
    assert not shown.offers_retry
    present, unknown = _PAUSED_HINTS[reason]
    assert shown.hint == {"present": present, "unknown": unknown, "absent": HINT_NO_COPY}[local]
    assert "send" not in shown.hint.lower()
    assert shown == receipt_for("paused", local, Refused(reason), own.bytes_staged)


@pytest.mark.parametrize("reason", ["not_reserved", "attempt_closed", "not_uploading"])
def test_a_refusal_that_ends_the_attempt_does_not_read_as_uploading(
    reason: RefusalReason,
) -> None:
    shown = _shown(Refused(reason), "present", _next(), _live())
    assert shown.text == COPY_NOT_DELIVERED
    assert shown.offers_retry


@pytest.mark.parametrize("reason", list(_FRESH_HINTS))
def test_a_refusal_with_no_envelope_has_true_words_for_its_reason(reason: RefusalReason) -> None:
    refused = Refused(reason)
    next_attempt = _next() if reason == "presign_unavailable" else refused
    shown = _shown(refused, "present", next_attempt)
    if reason == "presign_unavailable":
        assert shown.offers_retry
        assert shown.hint == HINT_SEND_AGAIN
    else:
        assert not shown.offers_retry
        assert shown.hint == _FRESH_HINTS[reason]


@pytest.mark.parametrize("local", COPIES)
@pytest.mark.parametrize("kind", list(get_args(RevocationKind)))
def test_the_doc_table_still_holds_when_the_next_attempt_is_revoked(
    kind: RevocationKind, local: LocalCopy
) -> None:
    rows = _doc_rows()
    revoked = Refused("revoked", kind)
    replacement = _shown(revoked, local, revoked)
    for cause in get_args(ReceiptCause):
        receipt = receipt_for(cause, local, revoked)
        final = cause == "key_retired" and kind not in ("link", "key_retired")
        if cause == "expired" and kind in ("link", "removed"):
            assert receipt.text == (COPY_EXPIRED_KEPT if local == "present" else COPY_EXPIRED)
        elif final or cause in ("damaged", "expired", "abandoned", "part_conflict", "waiting_host"):
            assert receipt == replacement
        else:
            assert receipt.text in rows[cause][1]
    assert "If the next attempt would be refused for a revocation" in DOC.read_text()


def test_the_doc_receipt_table_is_the_engine_output() -> None:
    rows = _doc_rows()
    causes = list(get_args(ReceiptCause))
    assert list(rows) == causes
    for cause in causes:
        assert rows[cause] == _expected_row(cause), cause


@pytest.mark.parametrize("local", COPIES)
def test_an_unreachable_broker_pauses_a_live_or_unadmitted_upload(local: LocalCopy) -> None:
    for state in (None, _staged_parts()):
        shown = _shown(Unreachable(), local, Unreachable(), state)
        assert shown.phase == "paused"
        assert shown.text == (COPY_NOT_FINISHED if local == "absent" else COPY_PAUSED)
        assert shown.hint == (HINT_NO_COPY if local == "absent" else HINT_UNREACHABLE)
        assert not shown.offers_retry
        assert shown.offers_local_save is (local == "present")
    assert _shown(Unreachable(), local, _next(), _staged_parts()).bytes_staged > 0
    assert _shown(Unreachable(), local, _next(), None).bytes_staged == 0


@pytest.mark.parametrize("local", COPIES)
def test_an_unreachable_broker_never_hides_a_state_past_uploading(local: LocalCopy) -> None:
    for state in (_staged(), Saved(saved_mac()), Saved(b"\x00" * 32)):
        assert _shown(Unreachable(), local, _next(), state) == _own(state, local, _next())


@pytest.mark.parametrize("state", [Closed("abandoned"), Closed("damaged", "bad_digest")])
def test_an_unreachable_broker_offers_no_send_again(state: InboxState) -> None:
    shown = _shown(Unreachable(), "present", _next(), state)
    assert shown.text == _own(state, "present", _next()).text
    assert shown.text != COPY_WAITING_HOST
    assert not shown.offers_retry
    assert shown.hint == HINT_UNREACHABLE_KEEP


def test_an_unreachable_broker_keeps_a_known_revocation() -> None:
    revoked = Refused("revoked", "removed")
    shown = _shown(Unreachable(), "present", revoked, Closed("abandoned"))
    assert shown == _own(Closed("abandoned"), "present", revoked)


@pytest.mark.parametrize("cause", ["abandoned", "part_conflict", "waiting_host"])
def test_an_offered_retry_never_blames_the_host_being_offline(cause: ReceiptCause) -> None:
    offered = receipt_for(cause, "present", _next())
    assert offered.text == COPY_NOT_DELIVERED
    assert offered.hint == HINT_SEND_AGAIN
    silent = receipt_for(cause, "present", Unreachable())
    assert silent.text == COPY_NOT_DELIVERED
    assert silent.hint == HINT_UNREACHABLE_KEEP
    held = receipt_for(cause, "present", Refused("capacity"))
    assert held.text == COPY_WAITING_HOST


@pytest.mark.parametrize("cause", ["damaged", "expired"])
def test_every_retriable_cause_says_the_host_need_not_be_online(cause: ReceiptCause) -> None:
    offered = receipt_for(cause, "present", _next())
    assert offered.offers_retry
    assert offered.hint == HINT_SEND_AGAIN


@pytest.mark.parametrize("local", COPIES)
@pytest.mark.parametrize("kind", ["removed", "consent", "tombstone", "guest_withdrew"])
def test_a_final_revocation_outranks_a_retired_key(kind: RevocationKind, local: LocalCopy) -> None:
    final = Refused("revoked", kind)
    wanted = receipt_for(cause_of_closed(Closed(*REVOCATION_CLOSE[kind])), local, final)
    assert receipt_for("key_retired", local, final) == wanted
    for earlier in (
        Refused("key_mismatch"),
        Refused("revoked", "key_retired"),
        Refused("revoked", "link"),
    ):
        assert _shown(earlier, local, final) == wanted


@pytest.mark.parametrize("order", list(permutations(get_args(RevocationKind), 2)))
def test_the_broker_names_a_final_revocation_before_an_earlier_one_a_new_link_lifts(
    order: tuple[RevocationKind, RevocationKind],
) -> None:
    state = make_cap_state()
    for seq, kind in enumerate(order, start=1):
        state = add_revocation(state, Revocation(kind, NOW + seq, seq))
    lifts = {"link", "key_retired"}
    named = order[1] if order[0] in lifts and order[1] not in lifts else order[0]
    assert revocation_refusal(state, HEADER, NOW + 10) == Refused("revoked", named)
