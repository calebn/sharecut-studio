"""Entitlement, reservation and capability-scope gates of the guest inbox engine (#5268)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, cast, get_args

import pytest
from tests.guest_inbox_fixtures import (
    LINK_SECRET,
    NOW,
    OTHER_TAKE_REF,
    TAKE_REF,
    WORKSPACE,
    FixedEntitlement,
    RecordingPresigner,
    decision,
    make_cap_state,
    make_capability,
    manifest_arrival,
    part_arrival,
    plain_header,
    run,
    staged_state,
    wav_sha,
)

from podcast_mcp.engines.guest_inbox import (
    LocalCopy,
    ManifestTarget,
    PartTarget,
    PresignGrant,
    decide_presign,
    request_intent,
    request_presign,
    start_envelope,
)
from podcast_mcp.engines.guest_inbox_capability import (
    CAPABILITY_TTL_NS,
    NS_PER_DAY,
    NS_PER_HOUR,
    IntentGrant,
    RefusalReason,
    Refused,
    Revocation,
    RevocationKind,
    add_revocation,
    close_attempt,
    register,
    release,
    renew,
    reservation,
    revocation_refusal,
)
from podcast_mcp.engines.guest_inbox_ports import (
    DenyAllEntitlement,
    EntitlementDecision,
    EntitlementReason,
    EntitlementUnavailable,
    PresignedPut,
)
from podcast_mcp.engines.guest_inbox_receipt import COPY_WAITING_HOST, GuestReceipt, refusal_receipt
from podcast_mcp.engines.guest_inbox_wire import (
    KeyId,
    Sha256,
    header_hash,
    manifest_max_len,
    sha256,
)

ALL_REASONS = [*get_args(EntitlementReason), "bogus"]


class RaisingEntitlement:
    def resolve(self, workspace_ref: object) -> EntitlementDecision:
        raise EntitlementUnavailable("lease store unreachable")


def _presign(
    entitlement: FixedEntitlement | DenyAllEntitlement | RaisingEntitlement,
    presigner: RecordingPresigner,
) -> PresignedPut | Refused:
    header = plain_header()
    cap = make_capability()
    arrival = part_arrival(header, 0)
    return request_presign(
        presigner,
        entitlement,
        cap,
        make_cap_state(header),
        start_envelope(header, NOW),
        PartTarget(0),
        arrival.ct_len,
        arrival.ct_sha256,
        NOW,
    )


def test_deny_all_is_the_default_and_fails_closed() -> None:
    answer = DenyAllEntitlement().resolve(WORKSPACE)
    assert (answer.allowed, answer.reason, answer.capacity_bytes) == (False, "unknown", 0)


@pytest.mark.parametrize("reason", ALL_REASONS)
def test_only_reason_ok_grants(reason: str) -> None:
    header, cap = plain_header(), make_capability()
    answer = EntitlementDecision(reason=cast(EntitlementReason, reason), capacity_bytes=10**12)
    assert answer.allowed is (reason == "ok")
    presigner = RecordingPresigner()
    intent = request_intent(FixedEntitlement(answer), cap, make_cap_state(), header, NOW)
    signed = _presign(FixedEntitlement(answer), presigner)
    if reason == "ok":
        assert isinstance(intent, IntentGrant)
        assert isinstance(signed, PresignedPut)
        return
    expected = "over_quota" if reason == "over_quota" else "no_entitlement"
    assert intent == Refused(cast(RefusalReason, expected))
    assert signed == Refused(cast(RefusalReason, expected))
    assert presigner.calls == []


def test_unavailable_entitlement_is_a_refusal() -> None:
    presigner = RecordingPresigner()
    header, cap = plain_header(), make_capability()
    refused = request_intent(RaisingEntitlement(), cap, make_cap_state(), header, NOW)
    assert refused == Refused("entitlement_unavailable")
    assert _presign(RaisingEntitlement(), presigner) == Refused("entitlement_unavailable")
    assert presigner.calls == []


def test_negative_capacity_is_refused() -> None:
    header, cap = plain_header(), make_capability()
    refused = request_intent(
        FixedEntitlement(decision(capacity=-1)), cap, make_cap_state(), header, NOW
    )
    assert refused == Refused("capacity")


def test_deny_all_never_reaches_the_presigner_and_guest_stays_on_the_free_path() -> None:
    presigner = RecordingPresigner()
    assert _presign(DenyAllEntitlement(), presigner) == Refused("no_entitlement")
    refused = request_intent(
        DenyAllEntitlement(), make_capability(), make_cap_state(), plain_header(), NOW
    )
    assert refused == Refused("no_entitlement")
    assert presigner.calls == []
    refused = Refused("no_entitlement")

    def shown(local: LocalCopy) -> GuestReceipt:
        return refusal_receipt(
            refused,
            None,
            link_secret=LINK_SECRET,
            envelope_id=plain_header().envelope_id,
            file_sha256=wav_sha(plain_header().wav_byte_length),
            local_copy=local,
            next_attempt=refused,
        )

    receipt = shown("present")
    assert receipt.text == COPY_WAITING_HOST
    assert receipt.offers_local_save
    assert not receipt.offers_retry
    assert not shown("absent").offers_local_save


def test_capacity_is_decided_at_open_not_halfway() -> None:
    header, cap = plain_header(), make_capability()
    need = reservation(header)
    first_part_only = 2_880_016
    assert first_part_only < need
    refused = request_intent(
        FixedEntitlement(decision(capacity=need - 1)), cap, make_cap_state(), header, NOW
    )
    assert refused == Refused("capacity")
    granted = request_intent(
        FixedEntitlement(decision(capacity=need)), cap, make_cap_state(), header, NOW
    )
    assert isinstance(granted, IntentGrant)
    assert (granted.reservation, granted.part_count) == (need, 3)
    assert granted.cap_state.reservations == {header_hash(header): need}


def test_reservation_counts_every_byte_that_will_be_staged() -> None:
    header = plain_header()
    pcm = header.wav_byte_length - 44
    assert reservation(header) == pcm + 3 * 16 + 2452 + manifest_max_len(3) + 48


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("expired", "expired"),
        ("wrong_take", "out_of_scope"),
        ("segment_cap", "out_of_scope"),
        ("key_mismatch", "key_mismatch"),
        ("over_budget", "over_budget"),
        ("revoked", "revoked"),
    ],
)
def test_capability_scope_refusals(label: str, expected: RefusalReason) -> None:
    header, cap = plain_header(), make_capability()
    state = make_cap_state()
    now = NOW
    if label == "expired":
        now = state.not_after_ns
    elif label == "wrong_take":
        header = plain_header(take_ref=OTHER_TAKE_REF)
    elif label == "segment_cap":
        header = plain_header(segment_index=cap.max_segments_per_take)
    elif label == "key_mismatch":
        cap = replace(cap, inbox_key_id=KeyId(b"\x00" * 8))
    elif label == "over_budget":
        cap = replace(cap, max_bytes=reservation(header) - 1)
    else:
        state = add_revocation(state, Revocation("link", NOW, 1))
    refused = request_intent(FixedEntitlement(decision()), cap, state, header, now)
    assert refused == Refused(expected, "link" if expected == "revoked" else None)


def test_replayed_intent_is_idempotent() -> None:
    header, cap = plain_header(), make_capability()
    need = reservation(header)
    cap = replace(cap, max_bytes=need)
    entitlement = FixedEntitlement(decision(capacity=need))
    first = request_intent(entitlement, cap, make_cap_state(), header, NOW)
    assert isinstance(first, IntentGrant)
    again = request_intent(entitlement, cap, first.cap_state, header, NOW + 1)
    assert isinstance(again, IntentGrant)
    assert again.cap_state == first.cap_state
    assert again.reservation == need
    tight = request_intent(
        FixedEntitlement(decision(capacity=0)), cap, first.cap_state, header, NOW + 1
    )
    assert isinstance(tight, IntentGrant)
    lost = request_intent(FixedEntitlement(decision("disabled")), cap, first.cap_state, header, NOW)
    assert lost == Refused("no_entitlement")


def test_release_returns_the_budget() -> None:
    header, cap = plain_header(), make_capability()
    need = reservation(header)
    cap = replace(cap, max_bytes=need)
    entitlement = FixedEntitlement(decision())
    first = request_intent(entitlement, cap, make_cap_state(), header, NOW)
    assert isinstance(first, IntentGrant)
    other = plain_header(segment_index=1)
    assert request_intent(entitlement, cap, first.cap_state, other, NOW) == Refused("over_budget")
    freed = release(first.cap_state, header_hash(header))
    assert freed.reservations == {}
    assert isinstance(request_intent(entitlement, cap, freed, other, NOW), IntentGrant)
    assert release(freed, header_hash(header)) == freed


def test_presign_needs_the_intent_reservation() -> None:
    header, cap = plain_header(), make_capability()
    arrival = part_arrival(header, 0)
    state = start_envelope(header, NOW)
    refused = decide_presign(
        decision(),
        cap,
        make_cap_state(),
        state,
        PartTarget(0),
        arrival.ct_len,
        arrival.ct_sha256,
        NOW,
    )
    assert refused == Refused("not_reserved")
    other = plain_header(segment_index=1)
    elsewhere = decide_presign(
        decision(),
        cap,
        make_cap_state(other),
        state,
        PartTarget(0),
        arrival.ct_len,
        arrival.ct_sha256,
        NOW,
    )
    assert elsewhere == Refused("not_reserved")
    over = replace(cap, max_bytes=reservation(header) - 1)
    budget = decide_presign(
        decision(),
        over,
        make_cap_state(header),
        state,
        PartTarget(0),
        arrival.ct_len,
        arrival.ct_sha256,
        NOW,
    )
    assert budget == Refused("over_budget")


def test_reserved_upload_finishes_at_zero_remaining_capacity() -> None:
    header, cap = plain_header(), make_capability()
    state = start_envelope(header, NOW)
    cap_state = make_cap_state(header)
    for seq in range(header.part_count):
        arrival = part_arrival(header, seq)
        grant = decide_presign(
            decision(capacity=0),
            cap,
            cap_state,
            state,
            PartTarget(seq),
            arrival.ct_len,
            arrival.ct_sha256,
            NOW,
        )
        assert isinstance(grant, PresignGrant)


def test_presign_refuses_a_second_digest_for_a_part() -> None:
    header, cap = plain_header(), make_capability()
    state = run(start_envelope(header, NOW), [part_arrival(header, 0)])
    other = part_arrival(header, 0, tag=b"b")
    refused = decide_presign(
        decision(),
        cap,
        make_cap_state(header),
        state,
        PartTarget(0),
        other.ct_len,
        other.ct_sha256,
        NOW,
    )
    assert refused == Refused("part_conflict")
    same = part_arrival(header, 0)
    retry = decide_presign(
        decision(),
        cap,
        make_cap_state(header),
        state,
        PartTarget(0),
        same.ct_len,
        same.ct_sha256,
        NOW,
    )
    assert isinstance(retry, PresignGrant)
    staged = run(state, [manifest_arrival()])
    other_manifest = manifest_arrival(b"b")
    clash = decide_presign(
        decision(),
        cap,
        make_cap_state(header),
        staged,
        ManifestTarget(),
        other_manifest.ct_len,
        other_manifest.ct_sha256,
        NOW,
    )
    assert clash == Refused("part_conflict")


def test_manifest_presign_is_bounded() -> None:
    header, cap = plain_header(), make_capability()
    state = start_envelope(header, NOW)
    bound = manifest_max_len(header.part_count) + 48
    args = (decision(), cap, make_cap_state(header), state, ManifestTarget())
    assert isinstance(decide_presign(*args, bound, sha256(b"m"), NOW), PresignGrant)
    assert decide_presign(*args, bound + 1, sha256(b"m"), NOW) == Refused("part_invalid")
    assert decide_presign(*args, 48, sha256(b"m"), NOW) == Refused("part_invalid")


def test_revocation_for_one_take_leaves_another_open() -> None:
    other = plain_header(take_ref=OTHER_TAKE_REF)
    cap = make_capability(take_refs=frozenset({TAKE_REF, OTHER_TAKE_REF}))
    state = add_revocation(make_cap_state(), Revocation("consent", NOW, 1, frozenset({TAKE_REF})))
    entitlement = FixedEntitlement(decision())
    assert request_intent(entitlement, cap, state, plain_header(), NOW) == Refused(
        "revoked", "consent"
    )
    assert isinstance(request_intent(entitlement, cap, state, other, NOW), IntentGrant)


def test_revocations_are_a_union() -> None:
    state = make_cap_state()
    first = Revocation("removed", NOW, 5)
    once = add_revocation(state, first)
    assert add_revocation(once, first) == once
    older = add_revocation(once, Revocation("link", NOW - 1, 2))
    assert [r.seq for r in older.revocations] == [2, 5]
    assert {r.kind for r in older.revocations} == {"link", "removed"}


def test_same_seq_different_fact_is_kept() -> None:
    state = make_cap_state()
    withdrew = Revocation("guest_withdrew", NOW, 1, frozenset({OTHER_TAKE_REF}))
    removed = Revocation("removed", NOW, 1, frozenset({TAKE_REF}))
    both = add_revocation(add_revocation(state, withdrew), removed)
    assert set(both.revocations) == {withdrew, removed}
    assert add_revocation(both, withdrew) == both
    refused = request_intent(
        FixedEntitlement(decision()), make_capability(), both, plain_header(), NOW
    )
    assert refused == Refused("revoked", "removed")


def test_renewal_is_bounded_by_now() -> None:
    assert CAPABILITY_TTL_NS == 168 * NS_PER_HOUR
    state = register(NOW, NOW + 90 * NS_PER_DAY)
    assert state.not_after_ns == NOW + CAPABILITY_TTL_NS
    later = NOW + 2 * NS_PER_DAY
    assert renew(state, later, 10**30).not_after_ns == later + CAPABILITY_TTL_NS
    assert renew(state, later, later + NS_PER_DAY).not_after_ns == state.not_after_ns
    expired = NOW + 30 * NS_PER_DAY
    assert renew(state, expired, 10**30).not_after_ns == expired + CAPABILITY_TTL_NS
    assert (
        renew(state, NOW - 30 * NS_PER_DAY, NOW + 90 * NS_PER_DAY).not_after_ns
        == state.not_after_ns
    )


def test_registration_is_bounded_by_168_hours() -> None:
    far = register(NOW, 10**30)
    assert far.not_after_ns == NOW + 168 * NS_PER_HOUR
    assert (far.revocations, far.reservations) == ((), {})
    short = register(NOW, NOW + NS_PER_HOUR)
    assert short.not_after_ns == NOW + NS_PER_HOUR


def test_presign_refused_when_not_uploading_and_for_malformed_parts() -> None:
    header, cap = plain_header(), make_capability()
    arrival = part_arrival(header, 1)
    done = decide_presign(
        decision(),
        cap,
        make_cap_state(header),
        staged_state(),
        PartTarget(1),
        arrival.ct_len,
        arrival.ct_sha256,
        NOW,
    )
    assert done == Refused("not_uploading")
    state = start_envelope(header, NOW)
    cap_state = make_cap_state(header)
    for seq, ct_len in [(3, 16), (0, 5), (1, 1016), (-1, 2_880_016)]:
        bad = decide_presign(
            decision(), cap, cap_state, state, PartTarget(seq), ct_len, sha256(b"x"), NOW
        )
        assert bad == Refused("part_invalid")
    short = decide_presign(
        decision(), cap, cap_state, state, PartTarget(0), 2_880_016, Sha256(b"short"), NOW
    )
    assert short == Refused("part_invalid")


def test_two_attempts_never_share_an_object_key() -> None:
    cap = make_capability()
    first, second = plain_header(), plain_header(wraps=b"\x09")
    assert first.envelope_id == second.envelope_id
    keys = []
    for header in (first, second):
        arrival = part_arrival(header, 0)
        grant = decide_presign(
            decision(),
            cap,
            make_cap_state(header),
            start_envelope(header, NOW),
            PartTarget(0),
            arrival.ct_len,
            arrival.ct_sha256,
            NOW,
        )
        assert isinstance(grant, PresignGrant)
        keys.append(grant.key)
    assert keys[0] != keys[1]
    assert keys[0].startswith(f"inbox/{WORKSPACE}/")
    assert keys[0].endswith(f"/{header_hash(first).hex()}/p00000.bin")


def test_presigner_answer_none_becomes_a_refusal_and_a_url_passes_through() -> None:
    entitlement = FixedEntitlement(decision())
    unavailable = RecordingPresigner(answer=None)
    assert _presign(entitlement, unavailable) == Refused("presign_unavailable")
    assert len(unavailable.calls) == 1
    ok = RecordingPresigner()
    assert isinstance(_presign(entitlement, ok), PresignedPut)
    key, ct_len, _digest, ttl = ok.calls[0]
    assert (ct_len, ttl) == (2_880_016, 900)
    assert key.endswith("/p00000.bin")


def test_presign_for_the_manifest_object() -> None:
    header, cap = plain_header(), make_capability()
    grant = decide_presign(
        decision(),
        cap,
        make_cap_state(header),
        start_envelope(header, NOW),
        ManifestTarget(),
        300,
        sha256(b"m"),
        NOW,
    )
    assert isinstance(grant, PresignGrant)
    assert grant.key.endswith("/m.bin")


def test_presign_is_refused_once_the_attempt_has_idled_out() -> None:
    header = plain_header()
    presigner = RecordingPresigner()
    arrival = part_arrival(header, 0)
    for later_days, expected in ((2, True), (4, False)):
        answer = request_presign(
            presigner,
            FixedEntitlement(decision()),
            make_capability(),
            make_cap_state(header),
            start_envelope(header, NOW),
            PartTarget(0),
            arrival.ct_len,
            arrival.ct_sha256,
            NOW + later_days * NS_PER_DAY,
        )
        assert isinstance(answer, PresignedPut) == expected
        if not expected:
            assert answer == Refused("not_uploading")
    assert len(presigner.calls) == 1


def test_a_closed_attempt_never_gets_its_header_granted_again() -> None:
    header, cap = plain_header(), make_capability()
    state = make_cap_state()
    first = request_intent(FixedEntitlement(decision()), cap, state, header, NOW)
    assert isinstance(first, IntentGrant)
    closed = close_attempt(first.cap_state, header_hash(header))
    again = request_intent(FixedEntitlement(decision()), cap, closed, header, NOW)
    assert again == Refused("attempt_closed")
    freed = release(closed, header_hash(header))
    assert request_intent(FixedEntitlement(decision()), cap, freed, header, NOW) == Refused(
        "attempt_closed"
    )
    other = plain_header(segment_index=1)
    assert isinstance(
        request_intent(FixedEntitlement(decision()), cap, freed, other, NOW), IntentGrant
    )


def test_a_removal_not_yet_in_effect_is_not_refused_or_named() -> None:
    header, cap = plain_header(), make_capability()
    entitlement = FixedEntitlement(decision())
    removed = add_revocation(make_cap_state(), Revocation("removed", NOW + 9, 1))
    granted = request_intent(entitlement, cap, removed, header, NOW + 8)
    assert isinstance(granted, IntentGrant)
    arrival = part_arrival(header, 0)
    signed = request_presign(
        RecordingPresigner(),
        entitlement,
        cap,
        granted.cap_state,
        start_envelope(header, NOW),
        PartTarget(0),
        arrival.ct_len,
        arrival.ct_sha256,
        NOW + 8,
    )
    assert not isinstance(signed, Refused)
    assert request_intent(entitlement, cap, removed, header, NOW + 9) == Refused(
        "revoked", "removed"
    )
    linked = add_revocation(removed, Revocation("link", NOW, 2))
    assert revocation_refusal(linked, header, NOW + 8) == Refused("revoked", "link")
    assert revocation_refusal(linked, header, NOW + 9) == Refused("revoked", "removed")


def test_revocation_is_checked_before_expiry_and_names_its_kind() -> None:
    header, cap = plain_header(), make_capability()
    state = add_revocation(make_cap_state(), Revocation("removed", NOW, 1))
    later = state.not_after_ns + 1
    refused = request_intent(FixedEntitlement(decision()), cap, state, header, later)
    assert refused == Refused("revoked", "removed")
    first = add_revocation(state, Revocation("guest_withdrew", NOW + 1, 2))
    again = request_intent(FixedEntitlement(decision()), cap, first, header, NOW + 2)
    assert again == Refused("revoked", "removed")


@pytest.mark.parametrize("lifted", ["link", "key_retired"])
def test_intent_and_presign_name_a_later_final_revocation_of_this_take_only(
    lifted: RevocationKind,
) -> None:
    header, cap = plain_header(), make_capability()
    arrival = part_arrival(header, 0)
    entitlement = FixedEntitlement(decision())
    earlier = add_revocation(make_cap_state(header), Revocation(lifted, NOW, 1))
    for scope, named in ((TAKE_REF, "consent"), (OTHER_TAKE_REF, lifted)):
        final = Revocation("consent", NOW + 1, 2, frozenset({scope}))
        state = add_revocation(earlier, final)
        wanted = Refused("revoked", cast(RevocationKind, named))
        assert request_intent(entitlement, cap, state, header, NOW + 2) == wanted
        presigned = request_presign(
            RecordingPresigner(),
            entitlement,
            cap,
            state,
            start_envelope(header, NOW),
            PartTarget(0),
            arrival.ct_len,
            arrival.ct_sha256,
            NOW + 2,
        )
        assert presigned == wanted


def test_presign_honours_closed_attempts_even_with_a_stale_state() -> None:
    header, cap = plain_header(), make_capability()
    state = close_attempt(make_cap_state(header), header_hash(header))
    arrival = part_arrival(header, 0)
    answer = request_presign(
        RecordingPresigner(),
        FixedEntitlement(decision()),
        cap,
        state,
        start_envelope(header, NOW),
        PartTarget(0),
        arrival.ct_len,
        arrival.ct_sha256,
        NOW,
    )
    assert answer == Refused("attempt_closed")


def test_registering_a_known_capability_keeps_revocations_and_closed_attempts() -> None:
    header = plain_header()
    state = add_revocation(make_cap_state(), Revocation("removed", NOW, 1))
    state = close_attempt(state, header_hash(header))
    again = register(NOW + 1, NOW + 2 * NS_PER_DAY, state)
    assert again.revocations == state.revocations
    assert again.closed_attempts == state.closed_attempts
    assert again.reservations == state.reservations
    assert again.not_after_ns == state.not_after_ns
    fresh = register(NOW, NOW + NS_PER_DAY)
    assert fresh.revocations == ()


@pytest.mark.parametrize("capacity", [float("nan"), float("inf"), 1.5e12, "10", None, True])
def test_a_capacity_that_is_not_an_integer_refuses(capacity: Any) -> None:
    answer = EntitlementDecision(reason="ok", capacity_bytes=capacity)
    header, cap = plain_header(), make_capability()
    refused = request_intent(FixedEntitlement(answer), cap, make_cap_state(), header, NOW)
    assert refused == Refused("capacity")
    assert _presign(FixedEntitlement(answer), RecordingPresigner()) == Refused("capacity")


@pytest.mark.parametrize(
    "entitlement",
    [RaisingEntitlement(), DenyAllEntitlement(), FixedEntitlement(decision())],
)
def test_a_revocation_is_answered_before_any_entitlement_problem(
    entitlement: FixedEntitlement | DenyAllEntitlement | RaisingEntitlement,
) -> None:
    header, cap = plain_header(), make_capability()
    state = add_revocation(make_cap_state(header), Revocation("removed", NOW, 1))
    expected = Refused("revoked", "removed")
    assert request_intent(entitlement, cap, state, header, NOW) == expected
    arrival = part_arrival(header, 0)
    presigner = RecordingPresigner()
    answer = request_presign(
        presigner,
        entitlement,
        cap,
        state,
        start_envelope(header, NOW),
        PartTarget(0),
        arrival.ct_len,
        arrival.ct_sha256,
        NOW,
    )
    assert answer == expected
    assert presigner.calls == []
