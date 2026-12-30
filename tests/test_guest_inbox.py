"""Envelope state machine and guest receipts of the guest inbox engine (#5268)."""

from __future__ import annotations

from typing import Any, get_args

import pytest
from tests.guest_inbox_fake_broker import FakeBroker
from tests.guest_inbox_fixtures import (
    LINK_SECRET,
    NOW,
    OTHER_SECRET,
    OTHER_TAKE_REF,
    TAKE_REF,
    FixedEntitlement,
    RecordingPresigner,
    decision,
    make_cap_state,
    make_capability,
    manifest_arrival,
    part_arrival,
    plain_header,
    run,
    saved_mac,
    stage_events,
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
    ManifestStaged,
    NeedsReview,
    PartArrived,
    PartTarget,
    PickedUp,
    PresignConflicted,
    RefusalKind,
    Rejected,
    Revoked,
    Saved,
    Staged,
    Tick,
    Uploading,
    apply,
    expiry_of,
    may_delete_remote,
    may_release_local_copy,
    request_complete,
    request_intent,
    request_presign,
    staged_bytes,
    start_envelope,
)
from podcast_mcp.engines.guest_inbox_capability import (
    INCOMPLETE_TTL_NS,
    NS_PER_DAY,
    STAGING_DAYS,
    IntentGrant,
    Refused,
    Revocation,
    RevocationKind,
    add_revocation,
    decide_intent,
)
from podcast_mcp.engines.guest_inbox_host_port import ClosedView
from podcast_mcp.engines.guest_inbox_ports import PresignedPut
from podcast_mcp.engines.guest_inbox_receipt import (
    COPY_DAMAGED,
    COPY_EXPIRED,
    COPY_EXPIRED_KEPT,
    COPY_NOT_ACCEPTED,
    COPY_NOT_AGREED,
    COPY_SAVED,
    COPY_UPLOADING,
    COPY_WAITING_HOST,
    COPY_WAITING_PICKUP,
    COPY_WITHDRAWN,
    HINT_NO_COPY,
    HINT_SEND_AGAIN,
    GuestReceipt,
    disclosure_text,
    guest_receipt,
)
from podcast_mcp.engines.guest_inbox_wire import KeyId, Sha256, encode_header, saved_mac_for, sha256
from podcast_mcp.util.coded_error import CodedValueError

HEADER = plain_header()
FILE_SHA = wav_sha(HEADER.wav_byte_length)
MAC = saved_mac(HEADER)


GRANTED = decide_intent(
    decision(), make_capability(), make_cap_state(), plain_header(segment_index=1), NOW
)


def _receipt(
    state: InboxState,
    local_copy: LocalCopy = "unknown",
    next_attempt: IntentGrant | Refused = GRANTED,
) -> GuestReceipt:
    return guest_receipt(
        state,
        link_secret=LINK_SECRET,
        envelope_id=HEADER.envelope_id,
        file_sha256=FILE_SHA,
        local_copy=local_copy,
        next_attempt=next_attempt,
    )


def _staged() -> Staged:
    state = staged_state()
    assert isinstance(state, Staged)
    return state


def test_happy_path_walks_the_three_guest_receipts() -> None:
    cap = make_capability()
    grant = request_intent(FixedEntitlement(decision()), cap, make_cap_state(), HEADER, NOW)
    assert isinstance(grant, IntentGrant)
    state: InboxState = start_envelope(HEADER, NOW)
    presigner = RecordingPresigner()
    seen = []
    for seq in range(HEADER.part_count):
        arrival = part_arrival(HEADER, seq)
        presigned = request_presign(
            presigner,
            FixedEntitlement(decision()),
            cap,
            grant.cap_state,
            state,
            PartTarget(seq),
            arrival.ct_len,
            arrival.ct_sha256,
            NOW,
        )
        assert isinstance(presigned, PresignedPut)
        state = run(state, [arrival])
        seen.append(_receipt(state))
    assert len(presigner.calls) == 3
    assert {r.text for r in seen} == {COPY_UPLOADING}
    assert isinstance(state, Uploading)
    assert staged_bytes(state) == HEADER.wav_byte_length - 44
    state = run(state, [manifest_arrival(), Completed()])
    assert isinstance(state, Staged)
    assert _receipt(state).text == COPY_WAITING_PICKUP
    assert not may_release_local_copy(state, HEADER.envelope_id, FILE_SHA, LINK_SECRET)
    assert not may_delete_remote(state)
    state = run(state, [HostFetched()], NOW + 1)
    assert isinstance(state, PickedUp)
    assert _receipt(state).text == COPY_WAITING_PICKUP
    assert not may_release_local_copy(state, HEADER.envelope_id, FILE_SHA, LINK_SECRET)
    assert not may_delete_remote(state)
    state = run(state, [HostLanded(MAC)], NOW + 2)
    assert isinstance(state, Saved)
    assert may_release_local_copy(state, HEADER.envelope_id, FILE_SHA, LINK_SECRET)
    assert may_delete_remote(state)
    assert _receipt(state).text == COPY_SAVED


def test_a_bad_proof_is_rejected_and_a_later_valid_one_still_saves() -> None:
    staged = _staged()
    for bad in (b"\x00" * 32, b"", saved_mac_for(OTHER_SECRET, HEADER.envelope_id, FILE_SHA)):
        assert apply(staged, HostLanded(bad), NOW + 1) == Rejected("bad_proof")
    assert not may_delete_remote(staged)
    saved = run(staged, [HostLanded(MAC)], NOW + 2)
    assert isinstance(saved, Saved)
    assert may_release_local_copy(saved, HEADER.envelope_id, FILE_SHA, LINK_SECRET)
    assert not may_release_local_copy(saved, HEADER.envelope_id, sha256(b"other"), LINK_SECRET)
    assert not may_release_local_copy(saved, HEADER.envelope_id, FILE_SHA, OTHER_SECRET)
    assert _receipt(staged).text == COPY_WAITING_PICKUP


def test_direct_landing_proves_itself() -> None:
    uploading = run(start_envelope(HEADER, NOW), [part_arrival(HEADER, 0)])
    saved = run(uploading, [HostLanded(MAC)], NOW + 5)
    assert isinstance(saved, Saved)
    assert may_delete_remote(saved)
    other_file = saved_mac_for(LINK_SECRET, HEADER.envelope_id, sha256(b"another file"))
    assert apply(uploading, HostLanded(other_file), NOW + 5) == Rejected("bad_proof")


def test_double_send_counts_progress_once() -> None:
    state: InboxState = start_envelope(HEADER, NOW)
    state = run(state, [part_arrival(HEADER, 0)])
    again = run(state, [part_arrival(HEADER, 0)], NOW + 5)
    assert again == state
    assert isinstance(again, Uploading)
    assert len(again.parts) == 1
    assert staged_bytes(again) == 2_880_000
    done = run(again, [part_arrival(HEADER, 1), part_arrival(HEADER, 2), manifest_arrival()])
    assert run(done, [manifest_arrival()]) == done
    staged = run(done, [Completed()])
    assert run(staged, [Completed(), part_arrival(HEADER, 0)]) == staged
    assert run(staged, [HostFetched(), HostFetched()], NOW + 9) == run(
        staged, [HostFetched()], NOW + 9
    )


def test_part_conflict_closes_and_allows_remote_delete() -> None:
    state = run(start_envelope(HEADER, NOW), [part_arrival(HEADER, 0)])
    conflict = run(state, [part_arrival(HEADER, 0, tag=b"different")])
    assert conflict == Closed("part_conflict")
    assert may_delete_remote(conflict)


@pytest.mark.parametrize("missing", ["manifest", "part"])
def test_incomplete_transfer_never_reaches_staged(missing: str) -> None:
    events = [e for e in stage_events(HEADER) if e != Completed()]
    if missing == "manifest":
        events = [e for e in events if not isinstance(e, ManifestStaged)]
    else:
        events = [e for e in events if not (isinstance(e, PartArrived) and e.seq == 1)]
    state = run(start_envelope(HEADER, NOW), events)
    assert apply(state, Completed(), NOW) == Rejected("incomplete")


def test_second_manifest_digest_is_rejected() -> None:
    state = run(start_envelope(HEADER, NOW), [manifest_arrival()])
    assert apply(state, manifest_arrival(b"another"), NOW) == Rejected("manifest_conflict")
    assert run(state, [manifest_arrival()]) == state


def test_bad_arrivals_are_rejected_without_changing_state() -> None:
    state = start_envelope(HEADER, NOW)
    good = part_arrival(HEADER, 0)
    bad_parts = (
        PartArrived(0, 17, sha256(b"x")),
        PartArrived(3, 17, sha256(b"x")),
        PartArrived(-1, 2_880_016, sha256(b"x")),
        PartArrived(0, good.ct_len, Sha256(b"short")),
    )
    for bad in bad_parts:
        assert apply(state, bad, NOW) == Rejected("part_invalid")
    for manifest in (ManifestStaged(10, sha256(b"m")), ManifestStaged(300, Sha256(b"abc"))):
        assert apply(state, manifest, NOW) == Rejected("part_invalid")
    assert state.parts == {}
    assert state.manifest is None


def test_revocation_rules() -> None:
    live = start_envelope(HEADER, NOW)
    assert run(live, [Revoked(Revocation("link", NOW + 5, 1))], NOW + 5) == Closed(
        "refused", "link_revoked"
    )
    staged = _staged()
    assert run(staged, [Revoked(Revocation("link", NOW + 5, 1))], NOW + 5) == staged
    assert run(staged, [Revoked(Revocation("link", NOW, 2))], NOW + 5) == Closed(
        "refused", "link_revoked"
    )
    fetched = run(staged, [HostFetched()], NOW + 1)
    assert run(fetched, [Revoked(Revocation("link", NOW + 9, 3))], NOW + 9) == fetched
    for state in (live, staged, fetched, run(fetched, [HostNeedsReview("land_failed")])):
        removed = run(state, [Revoked(Revocation("removed", NOW, 4))], NOW + 9)
        assert removed == Closed("refused", "participant_removed")
        assert may_delete_remote(removed)
    scoped = Revoked(Revocation("consent", NOW + 9, 5, frozenset({TAKE_REF})))
    other_take = Revoked(Revocation("tombstone", NOW + 9, 6, frozenset({OTHER_TAKE_REF})))
    assert run(staged, [other_take], NOW + 9) == staged
    assert run(staged, [scoped], NOW + 9) == Closed("refused", "consent_withdrawn")
    saved = run(staged, [HostLanded(MAC)])
    for revocation in (Revocation("removed", NOW + 9, 7), Revocation("tombstone", NOW + 9, 8)):
        assert run(saved, [Revoked(revocation)], NOW + 9) == saved


def test_a_removal_takes_effect_at_its_date_and_spares_what_was_complete() -> None:
    at = NOW + NS_PER_DAY
    removal = Revoked(Revocation("removed", at, 1))
    live = start_envelope(HEADER, NOW)
    staged = _staged()
    for state in (live, staged):
        assert run(state, [removal], at - 1) == state
    assert run(live, [removal], at) == Closed("refused", "participant_removed")
    fetched = run(staged, [HostFetched()], NOW + 1)
    for state in (staged, fetched, run(fetched, [HostNeedsReview("land_failed")])):
        assert run(state, [removal], at) == state
    for completed_ns in (at, at + 1):
        late = staged_state(HEADER, completed_ns)
        assert run(late, [removal], completed_ns) == Closed("refused", "participant_removed")


@pytest.mark.parametrize("kind", ["link", "consent", "tombstone", "guest_withdrew", "key_retired"])
def test_no_other_revocation_waits_for_its_date(kind: RevocationKind) -> None:
    ahead = Revoked(Revocation(kind, NOW + NS_PER_DAY, 1))
    assert isinstance(run(start_envelope(HEADER, NOW), [ahead], NOW), Closed)
    # A link revocation spares what was complete before its date; the others spare nothing.
    assert isinstance(run(_staged(), [ahead], NOW), Staged if kind == "link" else Closed)


def test_complete_first_meets_a_removal_now_in_effect() -> None:
    at = NOW + NS_PER_DAY
    cap_state = add_revocation(make_cap_state(HEADER), Revocation("removed", at, 1))
    uploaded = run(start_envelope(HEADER, NOW), stage_events(HEADER)[:-1], NOW)
    in_time = request_complete(cap_state, uploaded, at - 1)
    assert isinstance(in_time, Staged) and in_time.completed_ns == at - 1
    late = request_complete(cap_state, uploaded, at)
    assert late == Closed("refused", "participant_removed")
    assert request_complete(cap_state, in_time, at) == in_time


@pytest.mark.parametrize("kind", ["new_kind", None, ["link"]])
def test_an_unknown_revocation_kind_never_stages_and_never_rejects_complete(kind: Any) -> None:
    cap_state = add_revocation(make_cap_state(HEADER), Revocation(kind, NOW, 1))
    uploaded = run(start_envelope(HEADER, NOW), stage_events(HEADER)[:-1], NOW)
    gap = start_envelope(HEADER, NOW)
    for state in (uploaded, gap):
        assert request_complete(cap_state, state, NOW) == state
    known = add_revocation(cap_state, Revocation("link", NOW + 1, 2))
    assert request_complete(known, uploaded, NOW) == Closed("refused", "link_revoked")


def test_the_fake_broker_applies_a_removal_at_complete() -> None:
    at = NOW + NS_PER_DAY
    broker = FakeBroker()
    ref = broker.start(encode_header(HEADER))
    broker.apply_revocation(HEADER.capability_id, Revocation("removed", at, 1))
    for event in stage_events(HEADER)[:-1]:
        broker.apply(ref, event)
    broker.now_ns = at
    assert broker.complete(ref) == ClosedView("refused", "participant_removed")


def test_expiry_rules() -> None:
    staged = _staged()
    assert staged.expires_ns == NOW + STAGING_DAYS * NS_PER_DAY
    assert run(staged, [Tick()], staged.expires_ns - 1) == staged
    expired = run(staged, [Tick()], staged.expires_ns)
    assert expired == Closed("expired")
    assert may_delete_remote(expired)
    idle = run(start_envelope(HEADER, NOW), [part_arrival(HEADER, 0)], NOW)
    assert run(idle, [Tick()], NOW + INCOMPLETE_TTL_NS - 1) == idle
    assert run(idle, [Tick()], NOW + INCOMPLETE_TTL_NS) == Closed("abandoned")
    for closed in (expired, Closed("abandoned"), Closed("key_retired")):
        assert not may_release_local_copy(closed, HEADER.envelope_id, FILE_SHA, LINK_SECRET)


def test_fetch_never_extends_retention() -> None:
    staged = _staged()
    late = NOW + 13 * NS_PER_DAY
    fetched = run(staged, [HostFetched()], late)
    assert isinstance(fetched, PickedUp)
    assert fetched.expires_ns == staged.expires_ns == NOW + 14 * NS_PER_DAY
    assert run(fetched, [HostFetched()], late + 1) == fetched
    assert run(fetched, [Tick()], staged.expires_ns) == Closed("expired")


def test_no_event_revives_an_expired_envelope() -> None:
    staged = _staged()
    events: tuple[InboxEvent, ...] = (
        part_arrival(HEADER, 0),
        manifest_arrival(),
        Completed(),
        HostFetched(),
        HostNeedsReview("no_key"),
        HostRefused("bad_digest"),
        GuestWithdrew(),
        KeyRetired(HEADER.inbox_key_id),
        Revoked(Revocation("removed", NOW, 1)),
        Tick(),
    )
    for event in events:
        assert run(staged, [event], staged.expires_ns) == Closed("expired"), event
    idle = run(start_envelope(HEADER, NOW), [part_arrival(HEADER, 0)], NOW)
    idle_events: tuple[InboxEvent, ...] = (part_arrival(HEADER, 1), manifest_arrival(), Completed())
    for event in idle_events:
        assert run(idle, [event], NOW + 30 * NS_PER_DAY) == Closed("abandoned"), event
    assert isinstance(run(staged, [HostLanded(MAC)], staged.expires_ns + NS_PER_DAY), Saved)
    assert apply(staged, HostLanded(b"\x00" * 32), staged.expires_ns) == Closed("expired")


def test_reported_expiry_is_when_tick_closes() -> None:
    idle = run(start_envelope(HEADER, NOW), [part_arrival(HEADER, 0)], NOW)
    fetched = run(_staged(), [HostFetched()], NOW + 1)
    reviewing = run(fetched, [HostNeedsReview("land_failed")])
    for state, cause in (
        (idle, "incomplete_ttl"),
        (_staged(), "staging_ttl"),
        (fetched, "staging_ttl"),
        (reviewing, "staging_ttl"),
    ):
        report = expiry_of(state)
        assert report is not None
        assert report.cause == cause
        assert report.envelope_id == HEADER.envelope_id
        assert not isinstance(run(state, [Tick()], report.expires_ns - 1), Closed)
        assert isinstance(run(state, [Tick()], report.expires_ns), Closed)
    assert expiry_of(Closed("expired")) is None
    assert expiry_of(run(_staged(), [HostLanded(MAC)])) is None


def test_crash_resume_keeps_the_remote_copy_until_saved() -> None:
    state = run(_staged(), [HostFetched(), HostFetched()], NOW + 1)
    assert isinstance(state, PickedUp)
    state = run(state, [HostNeedsReview("land_failed")], NOW + 2)
    assert isinstance(state, NeedsReview)
    assert state.reason == "land_failed"
    assert not may_delete_remote(state)
    assert _receipt(state).text == COPY_WAITING_PICKUP
    state = run(state, [HostFetched()], NOW + 3)
    assert isinstance(state, NeedsReview)
    saved = run(state, [HostLanded(MAC)], NOW + 4)
    assert isinstance(saved, Saved)
    assert may_delete_remote(saved)
    needs_key = run(_staged(), [HostNeedsReview("no_key")])
    assert isinstance(needs_key, NeedsReview)
    assert needs_key.reason == "no_key"
    recovered = run(_staged(), [HostNeedsReview("recovered")])
    assert isinstance(recovered, NeedsReview)
    assert not may_delete_remote(recovered)


def test_withdraw_and_key_retire_never_look_saved() -> None:
    staged = _staged()
    withdrawn = run(staged, [GuestWithdrew()])
    assert withdrawn == Closed("withdrawn")
    assert _receipt(withdrawn).text == COPY_WITHDRAWN
    for event in (KeyRetired(HEADER.inbox_key_id), KeyRetired(HEADER.recovery_key_id)):
        retired = run(staged, [event])
        assert retired == Closed("key_retired")
        receipt = _receipt(retired, "present")
        assert receipt.text == COPY_WAITING_HOST
        assert receipt.offers_local_save
        assert "new link" in receipt.hint
        assert receipt.phase != "saved"
        assert not may_release_local_copy(retired, HEADER.envelope_id, FILE_SHA, LINK_SECRET)
    assert run(staged, [KeyRetired(KeyId(b"\x00" * 8))]) == staged


def test_guest_words_for_non_saved_outcomes() -> None:
    refused = Closed("refused", "participant_removed")
    assert _receipt(refused).text == COPY_NOT_ACCEPTED == "Not accepted by the host"
    assert COPY_WITHDRAWN == "Withdrawn"
    expired = Closed("expired")
    kept = _receipt(expired, local_copy="present")
    assert kept.text == COPY_EXPIRED_KEPT == "Expired, your recording is still on this device"
    unsure: tuple[LocalCopy, ...] = ("absent", "unknown")
    for copy in unsure:
        receipt = _receipt(expired, local_copy=copy)
        assert receipt.text == COPY_EXPIRED
        assert "device" not in receipt.text
    assert _receipt(Closed("abandoned")).text == COPY_WAITING_HOST
    assert _receipt(Closed("part_conflict")).text == COPY_WAITING_HOST


def test_disclosure_names_where_and_how_long() -> None:
    text = disclosure_text("Sam")
    assert "encrypted" in text
    assert "Sam" in text
    assert "14 days after it finishes sending" in text
    assert "deleted" in text
    assert "7 days" in disclosure_text("Sam", staging_days=7)


def test_disclosure_names_the_recovery_code_and_the_unfinished_upload_window() -> None:
    text = disclosure_text("Sam")
    assert "recovery code" in text
    assert "kept for up to 3 days after its last new part" in text


def test_disclosure_promises_only_what_we_can_keep() -> None:
    text = disclosure_text("Sam")
    assert "stays until" not in text
    assert "We will not delete your copy on this device until Sam has saved it." in text
    assert "Do not clear this browser's data before then." in text


_DAMAGED: tuple[RefusalKind, ...] = ("bad_origin", "bad_digest", "undecryptable")
_HOST_DECISIONS: tuple[RefusalKind, ...] = (
    "scope_mismatch",
    "participant_removed",
    "take_discarded",
    "link_revoked",
)


def test_every_refusal_kind_has_the_right_guest_receipt() -> None:
    kinds = {*_DAMAGED, *_HOST_DECISIONS, "consent_withdrawn", "guest_withdrew", "key_retired"}
    assert kinds == set(get_args(RefusalKind))
    staged = _staged()
    for kind in _DAMAGED:
        closed = run(staged, [HostRefused(kind)])
        assert closed == Closed("damaged", kind)
        receipt = _receipt(closed, "present")
        assert receipt.text == COPY_DAMAGED == "This upload did not arrive intact"
        assert receipt.phase == "damaged"
        assert receipt.offers_retry
        assert receipt.offers_local_save
        assert COPY_NOT_ACCEPTED not in receipt.text
        assert may_delete_remote(closed)
    for kind in _HOST_DECISIONS:
        receipt = _receipt(run(staged, [HostRefused(kind)]), "present")
        assert receipt.text == COPY_NOT_ACCEPTED
        assert not receipt.offers_retry
    consent = _receipt(run(staged, [HostRefused("consent_withdrawn")]), "present")
    assert consent.text == COPY_NOT_AGREED
    withdrawn = _receipt(run(staged, [HostRefused("guest_withdrew")]), "present")
    assert withdrawn.text == COPY_WITHDRAWN
    retired = _receipt(run(staged, [HostRefused("key_retired")]), "present")
    assert retired.text == COPY_WAITING_HOST
    assert "new link" in retired.hint
    assert not retired.offers_retry


def test_local_save_is_offered_only_when_a_local_copy_is_present() -> None:
    closed_states: tuple[Closed, ...] = (
        Closed("abandoned"),
        Closed("part_conflict"),
        Closed("key_retired"),
        Closed("expired"),
        Closed("damaged", "bad_digest"),
        Closed("refused", "participant_removed"),
        Closed("withdrawn"),
    )
    absent: tuple[LocalCopy, ...] = ("absent", "unknown")
    for state in closed_states:
        assert _receipt(state, "present").offers_local_save
        for copy in absent:
            receipt = _receipt(state, copy)
            assert not receipt.offers_local_save
            assert not receipt.offers_retry


def test_retry_follows_the_engine_intent_predicate_and_a_present_copy() -> None:
    for state in (Closed("abandoned"), Closed("part_conflict"), Closed("expired")):
        assert _receipt(state, "present").offers_retry
        assert not _receipt(state, "present", Refused("expired")).offers_retry
    for state in (Closed("key_retired"), Closed("withdrawn"), Closed("refused", "link_revoked")):
        assert not _receipt(state, "present").offers_retry
    assert _receipt(Closed("expired"), "present").hint == HINT_SEND_AGAIN
    assert _receipt(Closed("expired"), "absent").hint == HINT_NO_COPY
    assert "new link" in _receipt(Closed("expired"), "present", Refused("expired")).hint


def test_same_fact_same_words_at_pickup_and_in_events() -> None:
    withdrawn = run(_staged(), [GuestWithdrew()])
    found = run(_staged(), [HostRefused("guest_withdrew")])
    assert _receipt(withdrawn) == _receipt(found)
    retired = run(_staged(), [KeyRetired(HEADER.inbox_key_id)])
    found_retired = run(_staged(), [HostRefused("key_retired")])
    assert _receipt(retired) == _receipt(found_retired)


def test_host_events_before_staging_do_nothing_and_terminal_states_absorb() -> None:
    live = start_envelope(HEADER, NOW)
    early: tuple[InboxEvent, ...] = (
        HostFetched(),
        HostRefused("bad_origin"),
        HostNeedsReview("no_key"),
    )
    for event in early:
        assert run(live, [event]) == live
    refused = run(_staged(), [HostRefused("bad_digest")])
    assert refused == Closed("damaged", "bad_digest")
    late: tuple[InboxEvent, ...] = (
        HostFetched(),
        HostLanded(MAC),
        Tick(),
        GuestWithdrew(),
        Completed(),
    )
    for terminal in (refused, Closed("expired"), run(_staged(), [HostLanded(MAC)])):
        for event in late:
            if isinstance(event, HostLanded) and terminal == refused:
                continue
            assert run(terminal, [event], NOW + 99 * NS_PER_DAY) == terminal


def test_a_non_bytes_proof_is_a_bad_proof_not_a_crash() -> None:
    bad: tuple[Any, ...] = ("not bytes", None, 5)
    for proof in bad:
        assert apply(_staged(), HostLanded(proof), NOW) == Rejected("bad_proof")


def test_malformed_arrivals_are_rejected_not_raised() -> None:
    state = start_envelope(HEADER, NOW)
    wrong: tuple[Any, ...] = (None, "x" * 32, b"x" * 31)
    for digest in wrong:
        assert apply(
            state, PartArrived(0, part_arrival(HEADER, 0).ct_len, digest), NOW
        ) == Rejected("part_invalid")
        assert apply(state, ManifestStaged(300, digest), NOW) == Rejected("part_invalid")
    bad_seqs: tuple[Any, ...] = ("0", None, 1.0)
    for seq in bad_seqs:
        arrival = part_arrival(HEADER, 0)
        assert apply(state, PartArrived(seq, arrival.ct_len, arrival.ct_sha256), NOW) == Rejected(
            "part_invalid"
        )


def test_an_unknown_refusal_kind_never_makes_the_remote_copy_deletable() -> None:
    unknown: Any = "made_up_kind"
    held = run(_staged(), [HostRefused(unknown)])
    assert held == NeedsReview(
        HEADER, _staged().completed_ns, "unknown_refusal", _staged().expires_ns
    )
    assert not may_delete_remote(held)


def test_an_unknown_revocation_kind_is_rejected_not_raised() -> None:
    unknown: tuple[Any, ...] = ("new_kind", None, ["link"])
    for kind in unknown:
        revoked = Revoked(Revocation(kind, NOW, 1))
        for state in (_staged(), start_envelope(HEADER, NOW)):
            assert apply(state, revoked, NOW) == Rejected("unknown_revocation")


def test_an_unhashable_refusal_kind_keeps_the_remote_copy() -> None:
    kind: Any = ["bad_digest"]
    held = run(_staged(), [HostRefused(kind)])
    assert isinstance(held, NeedsReview)
    assert not may_delete_remote(held)


def test_a_presign_conflict_closes_a_live_upload_and_keeps_the_proof_commit() -> None:
    closed = apply(start_envelope(HEADER, NOW), PresignConflicted(), NOW)
    assert closed == Closed("part_conflict")
    assert isinstance(closed, Closed)
    assert closed.saved_commit == HEADER.saved_commit
    assert apply(closed, HostLanded(MAC), NOW) == Saved(MAC)


def test_a_presign_conflict_leaves_later_states_alone() -> None:
    staged = _staged()
    fetched = run(staged, [HostFetched()])
    review = run(staged, [HostNeedsReview("no_key")])
    for state in (staged, fetched, review, Closed("abandoned"), Saved(MAC)):
        assert apply(state, PresignConflicted(), NOW) == state


def test_the_latest_review_reason_wins() -> None:
    held = run(_staged(), [HostNeedsReview("refetch"), HostNeedsReview("no_key")])
    assert isinstance(held, NeedsReview)
    assert held.reason == "no_key"


@pytest.mark.parametrize(
    "events",
    [
        [GuestWithdrew()],
        [HostRefused("bad_digest")],
        [HostRefused("participant_removed")],
        [KeyRetired(HEADER.inbox_key_id)],
    ],
)
def test_a_valid_proof_saves_a_closed_envelope(events: list[InboxEvent]) -> None:
    closed = run(_staged(), events)
    assert isinstance(closed, Closed)
    assert apply(closed, HostLanded(b"wrong"), NOW) == closed
    assert apply(closed, HostLanded(MAC), NOW) == Saved(MAC)


def test_a_stored_commit_of_the_wrong_type_is_coded() -> None:
    stored: Any = "ab" * 32
    with pytest.raises(CodedValueError) as raised:
        apply(Closed("abandoned", saved_commit=stored), HostLanded(MAC), NOW)
    assert raised.value.code == "inbox_bad_field"
