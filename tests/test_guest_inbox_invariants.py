"""Receipt invariants over generated envelope states of the guest inbox engine (#5268)."""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any, get_args

from tests.guest_inbox_fixtures import (
    LINK_SECRET,
    NOW,
    decision,
    make_cap_state,
    make_capability,
    manifest_arrival,
    part_arrival,
    plain_header,
    saved_mac,
    staged_state,
    wav_sha,
)

from podcast_mcp.engines.guest_inbox import (
    Closed,
    Completed,
    GuestWithdrew,
    HostFetched,
    HostLanded,
    HostNeedsReview,
    HostRefused,
    InboxEvent,
    InboxState,
    KeyRetired,
    LocalCopy,
    NeedsReviewReason,
    PartArrived,
    PresignConflicted,
    RefusalKind,
    Rejected,
    Revoked,
    Saved,
    Tick,
    Uploading,
    apply,
    start_envelope,
)
from podcast_mcp.engines.guest_inbox_capability import (
    NS_PER_DAY,
    IntentGrant,
    RefusalReason,
    Refused,
    Revocation,
    RevocationKind,
    decide_intent,
)
from podcast_mcp.engines.guest_inbox_receipt import (
    COPY_SAVED,
    COPY_UPLOADING,
    COPY_WAITING_HOST,
    HINT_HOST_CANNOT_TAKE,
    HINT_NEW_LINK,
    HINT_NO_COPY,
    HINT_WILL_RETRY,
    GuestReceipt,
    disclosure_text,
    guest_receipt,
    refusal_receipt,
)

HEADER = plain_header()
MAC = saved_mac(HEADER)
FILE_SHA = wav_sha(HEADER.wav_byte_length)
COPIES: tuple[LocalCopy, ...] = ("present", "absent", "unknown")
DOC = Path(__file__).resolve().parent.parent / "docs" / "guest-inbox.md"
PLAN_REASONS: tuple[RefusalReason, ...] = (
    "no_entitlement",
    "over_quota",
    "capacity",
    "over_budget",
)


def _refusals() -> list[Refused]:
    plain = [Refused(r) for r in get_args(RefusalReason) if r != "revoked"]
    return plain + [Refused("revoked", kind) for kind in get_args(RevocationKind)]


def _attempts() -> list[IntentGrant | Refused]:
    granted = decide_intent(
        decision(), make_capability(), make_cap_state(), plain_header(segment_index=1), NOW
    )
    assert isinstance(granted, IntentGrant)
    return [granted, *_refusals()]


def _events() -> list[InboxEvent]:
    unknown: Any = "made_up"
    events: list[InboxEvent] = [manifest_arrival(), manifest_arrival(b"x"), Completed(), Tick()]
    events += [part_arrival(HEADER, seq) for seq in range(HEADER.part_count)]
    events += [
        part_arrival(HEADER, 0, b"other"),
        HostFetched(),
        GuestWithdrew(),
        PresignConflicted(),
    ]
    events += [HostLanded(MAC), HostLanded(b"wrong"), KeyRetired(HEADER.inbox_key_id)]
    events += [HostNeedsReview(reason) for reason in get_args(NeedsReviewReason)]
    events += [HostRefused(kind) for kind in (*get_args(RefusalKind), unknown)]
    events += [Revoked(Revocation(kind, NOW, 1)) for kind in (*get_args(RevocationKind), unknown)]
    return events


def _states() -> list[tuple[InboxState, int]]:
    events = _events()
    arrivals = [event for event in events if isinstance(event, PartArrived)]
    events += arrivals * 4
    seen: list[tuple[InboxState, int]] = []
    for seed in range(600):
        rng = random.Random(seed)
        now = NOW
        state: InboxState = staged_state() if seed % 2 else start_envelope(HEADER, NOW)
        for _ in range(12):
            now += rng.choice((0, 0, 0, NS_PER_DAY, 5 * NS_PER_DAY, 15 * NS_PER_DAY))
            result = apply(state, rng.choice(events), now)
            if not isinstance(result, Rejected):
                state = result
            if (state, now) not in seen:
                seen.append((state, now))
    return seen


STATES = _states()


def _own(state: InboxState, local: LocalCopy, attempt: IntentGrant | Refused) -> GuestReceipt:
    return guest_receipt(
        state,
        link_secret=LINK_SECRET,
        envelope_id=HEADER.envelope_id,
        file_sha256=FILE_SHA,
        local_copy=local,
        next_attempt=attempt,
    )


def test_the_generated_states_cover_every_state_and_close_cause() -> None:
    kinds = {type(state).__name__ for state, _ in STATES}
    assert kinds == {"Uploading", "Staged", "PickedUp", "NeedsReview", "Saved", "Closed"}
    causes = {state.cause for state, _ in STATES if isinstance(state, Closed)}
    assert causes == {
        "expired",
        "abandoned",
        "refused",
        "damaged",
        "part_conflict",
        "withdrawn",
        "key_retired",
    }


def _leaves_live(refused: Refused, attempt: IntentGrant | Refused) -> bool:
    ends = ("revoked", "key_mismatch", "attempt_closed", "not_uploading", "not_reserved")
    ends = (*ends, "part_conflict")
    if refused.reason in ends:
        return False
    return not (isinstance(attempt, Refused) and attempt.reason in ends)


def test_i1_an_envelope_past_uploading_wins_over_every_refusal() -> None:
    attempts = _attempts()
    for state, _ in STATES:
        for local in COPIES:
            for attempt in attempts:
                own = _own(state, local, attempt)
                for refused in _refusals():
                    shown = refusal_receipt(
                        refused,
                        state,
                        link_secret=LINK_SECRET,
                        envelope_id=HEADER.envelope_id,
                        file_sha256=FILE_SHA,
                        local_copy=local,
                        next_attempt=attempt,
                    )
                    if isinstance(state, Uploading):
                        assert shown.text != COPY_UPLOADING or refused.reason not in (
                            "attempt_closed",
                            "not_uploading",
                        )
                    else:
                        assert shown == own
                    if isinstance(state, Uploading) and _leaves_live(refused, attempt):
                        temporary = refused.reason in (
                            "presign_unavailable",
                            "entitlement_unavailable",
                        )
                        assert shown.phase == ("uploading" if temporary else "paused")
                        assert shown.bytes_staged == own.bytes_staged
                        assert not shown.offers_retry
                        assert shown.hint != HINT_NEW_LINK
                        assert "send" not in shown.hint.lower()
                        assert temporary or shown.hint != HINT_WILL_RETRY
                    elif isinstance(state, Uploading):
                        assert shown.phase not in ("uploading", "paused")
                    if local == "present" and shown.phase not in ("uploading", "saved"):
                        assert shown.offers_local_save


def test_i2_a_valid_proof_reads_saved_from_every_state() -> None:
    attempts = _attempts()
    events = _events()
    for state, now in STATES:
        landed = apply(state, HostLanded(MAC), now)
        if isinstance(state, Saved):
            assert landed == state
        assert isinstance(landed, Saved), (state, landed)
        for attempt in attempts:
            for local in COPIES:
                receipt = _own(landed, local, attempt)
                assert receipt.text == COPY_SAVED
                assert not receipt.offers_retry
        for event in events:
            assert apply(landed, event, now) == landed


def _check_truthful(
    receipt: GuestReceipt,
    local: LocalCopy,
    attempt: IntentGrant | Refused,
    state: InboxState | None,
    request: Refused | None = None,
) -> None:
    refused = attempt if isinstance(attempt, Refused) else None
    reason = refused.reason if refused else None
    refusals = [r for r in (refused, request) if r is not None]
    if local != "present":
        assert not receipt.offers_local_save
        assert not receipt.offers_retry
    if receipt.offers_retry:
        assert refused is None
    if local == "absent":
        assert receipt.text not in (COPY_WAITING_HOST, COPY_UPLOADING)
        assert receipt.hint in ("", HINT_NO_COPY)
    if receipt.hint == HINT_NEW_LINK:
        assert local == "present"
        retired = isinstance(state, Closed) and state.cause == "key_retired"
        key_refusal = any(
            r.reason in ("expired", "key_mismatch") or r.kind == "key_retired" for r in refusals
        )
        # A new link takes over an upload that expired before the old one was revoked.
        expired = isinstance(state, Closed) and state.cause == "expired"
        assert retired or key_refusal or (expired and any(r.kind == "link" for r in refusals))
    if receipt.hint == HINT_HOST_CANNOT_TAKE:
        assert local == "present"
        assert reason in PLAN_REASONS


def test_i3_every_receipt_is_true_for_its_cause_and_local_copy() -> None:
    attempts = _attempts()
    for state, _ in STATES:
        for local in COPIES:
            for attempt in attempts:
                _check_truthful(_own(state, local, attempt), local, attempt, state)
    for local in COPIES:
        for attempt in attempts:
            for refused in _refusals():
                shown = refusal_receipt(
                    refused,
                    None,
                    link_secret=LINK_SECRET,
                    envelope_id=HEADER.envelope_id,
                    file_sha256=FILE_SHA,
                    local_copy=local,
                    next_attempt=attempt,
                )
                _check_truthful(shown, local, attempt, None, refused)


def test_i4_the_disclosure_names_studio_first_and_the_recovery_code_as_fallback() -> None:
    text = disclosure_text("Sam")
    assert "only Sam's Studio, or the recovery code Sam keeps, can open it." in text
    assert "with the recovery code" not in text


def test_i5_the_doc_has_the_guest_client_build_the_receipt() -> None:
    doc = DOC.read_text()
    assert "broker computes it" not in doc
    assert "The guest client builds the receipt" in doc


def test_the_doc_requires_proof_of_a_real_second_fetch() -> None:
    doc = DOC.read_text()
    assert "prove that a second fetch really happened" in doc
