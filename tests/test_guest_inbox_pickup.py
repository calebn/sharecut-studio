"""Pickup verdicts of the guest inbox engine (#5268)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, cast

import pytest
from tests.guest_inbox_fixtures import (
    CAPABILITY_ID,
    INBOX_KEY_ID,
    LINK_ROOT,
    LINK_SECRET,
    NOW,
    OTHER_PARTICIPANT,
    OTHER_TAKE_REF,
    PARTICIPANT,
    RECOVERY_SEED,
    SESSION,
    TAKE_INDEX,
    TAKE_REF,
    PickupCase,
    make_capability,
    make_manifest,
    make_pickup_case,
    plain_header,
    run,
    secret_for,
    staged_state,
    wav_sha,
)

from podcast_mcp.engines.guest_inbox import (
    HostLanded,
    HostNeedsReview,
    may_delete_remote,
    may_release_local_copy,
)
from podcast_mcp.engines.guest_inbox_capability import Revocation
from podcast_mcp.engines.guest_inbox_pickup import (
    Accept,
    AlreadyLanded,
    CapabilityScope,
    HeldFile,
    HostFacts,
    ObservedPlaintext,
    PickupVerdict,
    Refuse,
    Removal,
    Review,
    StoredSegment,
    cipher_failure_verdict,
    held_file,
    pickup_verdict,
)
from podcast_mcp.engines.guest_inbox_wire import (
    ROOM_TONE_MAX_PCM_BYTES,
    ROOM_TONE_TAKE_INDEX,
    InboxEnvelope,
    KeyId,
    Sha256,
    link_root_for,
    link_secret_for,
    saved_mac_for,
    sha256,
    sign_manifest,
    take_ref_for,
)

LONG_GONE = Removal(0, 1, None)
"""Removed so long before the upload finished that nothing of it may still be sent."""


def _verdict(
    case: PickupCase,
    *,
    envelope: InboxEnvelope | None = None,
    facts: HostFacts | None = None,
    observed: ObservedPlaintext | None = None,
    roots: dict[KeyId, bytes] | None = None,
    completed_ns: int | None = None,
) -> PickupVerdict:
    return pickup_verdict(
        envelope or case.envelope,
        facts or case.facts,
        observed or case.observed,
        case.link_roots if roots is None else roots,
        case.completed_ns if completed_ns is None else completed_ns,
    )


def _landed_key(case: PickupCase) -> tuple[str, int, str, int]:
    return (SESSION, TAKE_INDEX, PARTICIPANT, case.envelope.header.segment_index)


def _stored(
    file_sha256: Sha256 | None, *, landed: bool = True, parts: dict[int, Sha256] | None = None
) -> StoredSegment:
    return StoredSegment(file_sha256, parts or {}, landed)


def test_a_clean_envelope_is_accepted() -> None:
    assert _verdict(make_pickup_case()) == Accept()


def test_guest_cannot_sign_as_another_participant() -> None:
    case = make_pickup_case()
    header = case.envelope.header
    take = (SESSION, TAKE_INDEX)
    victim_consented = replace(
        case.facts,
        consented=frozenset({(*take, PARTICIPANT), (*take, OTHER_PARTICIPANT), (*take, "p_host")}),
    )
    for claimed in (OTHER_PARTICIPANT, "p_host"):
        forged = make_manifest(header, participant=claimed, secret=LINK_SECRET)
        envelope = InboxEnvelope(header, forged)
        assert _verdict(case, envelope=envelope, facts=victim_consented) == Refuse("bad_origin")
    removed = replace(victim_consented, removal=LONG_GONE)
    swapped = InboxEnvelope(
        header, make_manifest(header, participant=OTHER_PARTICIPANT, secret=LINK_SECRET)
    )
    assert _verdict(case, envelope=swapped, facts=removed) == Refuse("bad_origin")
    honest = InboxEnvelope(header, make_manifest(header, participant=OTHER_PARTICIPANT))
    assert _verdict(case, envelope=honest, facts=victim_consented) == Refuse("bad_origin")


def test_recovery_seed_alone_verifies_origin() -> None:
    case = make_pickup_case(with_capability=False)
    roots = {INBOX_KEY_ID: link_root_for(RECOVERY_SEED, INBOX_KEY_ID)}
    assert roots[INBOX_KEY_ID] == LINK_ROOT
    verdict = _verdict(case, roots=roots)
    assert verdict == Review("recovered")
    header, manifest = case.envelope.header, case.envelope.manifest
    unverified = ObservedPlaintext((sha256(b"x"), *manifest.part_sha256[1:]), manifest.file_sha256)
    assert _verdict(case, roots=roots, observed=unverified) == Review("recovered_unverified")
    forged = InboxEnvelope(header, replace(manifest, take_index=9))
    assert _verdict(case, roots=roots, envelope=forged) == Review("recovered_unverified")
    staged = staged_state(header)
    held = run(staged, [HostNeedsReview("recovered")])
    assert not may_delete_remote(held)
    secret = link_secret_for(roots[INBOX_KEY_ID], CAPABILITY_ID, manifest.participant_id)
    minted = saved_mac_for(secret, header.envelope_id, manifest.file_sha256)
    saved = run(held, [HostLanded(minted)])
    assert may_release_local_copy(saved, header.envelope_id, manifest.file_sha256, LINK_SECRET)


def test_pickup_refuses_corrupt_or_foreign_envelopes() -> None:
    case = make_pickup_case()
    header, manifest, observed = case.envelope.header, case.envelope.manifest, case.observed
    forged = replace(manifest, take_index=99)
    assert _verdict(case, envelope=InboxEnvelope(header, forged)) == Refuse("bad_origin")
    wrong_commit = replace(header, saved_commit=sha256(b"nope"))
    resigned = sign_manifest(LINK_SECRET, wrong_commit, manifest)
    assert _verdict(case, envelope=InboxEnvelope(wrong_commit, resigned)) == Refuse("bad_origin")
    wrong_take = replace(header, take_ref=OTHER_TAKE_REF)
    resigned = sign_manifest(LINK_SECRET, wrong_take, manifest)
    assert _verdict(case, envelope=InboxEnvelope(wrong_take, resigned)) == Refuse("bad_origin")
    bad_part = ObservedPlaintext(
        (sha256(b"nope"), *observed.part_sha256[1:]), observed.file_sha256, mismatched_fetches=2
    )
    assert _verdict(case, observed=bad_part) == Refuse("bad_digest")
    bad_file = ObservedPlaintext(observed.part_sha256, sha256(b"nope"), mismatched_fetches=2)
    assert _verdict(case, observed=bad_file) == Refuse("bad_digest")
    other_cap = replace(case.capability, take_refs=frozenset({OTHER_TAKE_REF}))
    assert _verdict(case, facts=replace(case.facts, capability=other_cap)) == Refuse(
        "scope_mismatch"
    )


def test_pickup_applies_host_policy() -> None:
    case = make_pickup_case()
    take = (SESSION, TAKE_INDEX)
    base = case.facts
    assert _verdict(case, facts=replace(base, removal=LONG_GONE)) == Refuse("participant_removed")
    assert _verdict(case, facts=replace(base, tombstoned_takes=frozenset({take}))) == Refuse(
        "take_discarded"
    )
    assert _verdict(case, facts=replace(base, consented=frozenset())) == Refuse("consent_withdrawn")
    before = Revocation("link", NOW - 1, 1)
    after = Revocation("link", NOW + 1, 2)
    assert _verdict(case, facts=replace(base, revocations=(before,))) == Refuse("link_revoked")
    assert _verdict(case, facts=replace(base, revocations=(after,))) == Accept()
    elsewhere = Revocation("removed", NOW, 3, frozenset({OTHER_TAKE_REF}))
    assert _verdict(case, facts=replace(base, revocations=(elsewhere,))) == Accept()
    scoped = Revocation("consent", NOW, 4, frozenset({TAKE_REF}))
    assert _verdict(case, facts=replace(base, revocations=(scoped,))) == Refuse("consent_withdrawn")


def test_pickup_verdict_precedence() -> None:
    case = make_pickup_case()
    header, manifest, observed = case.envelope.header, case.envelope.manifest, case.observed
    base = case.facts
    forged = InboxEnvelope(header, replace(manifest, take_index=99))
    bad_digest = ObservedPlaintext(observed.part_sha256, sha256(b"nope"), mismatched_fetches=2)
    foreign = replace(
        base, capability=replace(case.capability, take_refs=frozenset({OTHER_TAKE_REF}))
    )
    landed_same = {_landed_key(case): _stored(manifest.file_sha256)}
    landed_other = {_landed_key(case): _stored(sha256(b"other file"))}
    link_before = (Revocation("link", NOW - 1, 1),)
    rows: list[tuple[str, PickupVerdict, PickupVerdict]] = [
        ("no key beats bad origin", _verdict(case, envelope=forged, roots={}), Review("no_key")),
        (
            "bad origin beats bad digest",
            _verdict(case, envelope=forged, observed=bad_digest),
            Refuse("bad_origin"),
        ),
        (
            "bad digest beats scope",
            _verdict(case, observed=bad_digest, facts=foreign),
            Refuse("bad_digest"),
        ),
        (
            "scope beats policy",
            _verdict(case, facts=replace(foreign, removal=LONG_GONE, stored=landed_same)),
            Refuse("scope_mismatch"),
        ),
        (
            "policy beats recovery",
            _verdict(case, facts=replace(base, capability=None, removal=LONG_GONE)),
            Refuse("participant_removed"),
        ),
        (
            "recovery beats unknown session",
            _verdict(case, facts=replace(base, capability=None, known_sessions=frozenset())),
            Review("recovered"),
        ),
        (
            "unknown session beats consent",
            _verdict(case, facts=replace(base, known_sessions=frozenset(), consented=frozenset())),
            Review("unknown_session"),
        ),
        (
            "consent beats already landed",
            _verdict(case, facts=replace(base, consented=frozenset(), stored=landed_same)),
            Refuse("consent_withdrawn"),
        ),
        (
            "already landed outlives a removal",
            _verdict(case, facts=replace(base, removal=LONG_GONE, stored=landed_same)),
            AlreadyLanded(saved_mac_for(LINK_SECRET, header.envelope_id, manifest.file_sha256)),
        ),
        (
            "consent beats already landed after a removal",
            _verdict(
                case,
                facts=replace(base, removal=LONG_GONE, consented=frozenset(), stored=landed_same),
            ),
            Refuse("consent_withdrawn"),
        ),
        (
            "already landed outlives a removal that kept no time",
            _verdict(
                case,
                facts=replace(
                    base,
                    removal=Removal(None, None, None),
                    consented=frozenset(),
                    stored=landed_same,
                ),
            ),
            AlreadyLanded(saved_mac_for(LINK_SECRET, header.envelope_id, manifest.file_sha256)),
        ),
        (
            "already landed beats link revoked",
            _verdict(case, facts=replace(base, revocations=link_before, stored=landed_same)),
            AlreadyLanded(saved_mac_for(LINK_SECRET, header.envelope_id, manifest.file_sha256)),
        ),
        (
            "link revoked beats landed different",
            _verdict(case, facts=replace(base, revocations=link_before, stored=landed_other)),
            Refuse("link_revoked"),
        ),
        (
            "landed different beats accept",
            _verdict(case, facts=replace(base, stored=landed_other)),
            Review("landed_different"),
        ),
    ]
    for label, got, want in rows:
        assert got == want, label


def test_pickup_rechecks_segment_cap_and_key_ids() -> None:
    case = make_pickup_case()
    cap = case.capability
    header = plain_header(segment_index=cap.max_segments_per_take + 5)
    manifest = make_manifest(header)
    far = InboxEnvelope(header, manifest)
    assert _verdict(case, envelope=far) == Refuse("scope_mismatch")
    other_keys = replace(cap, recovery_key_id=KeyId(b"\x00" * 8))
    assert _verdict(case, facts=replace(case.facts, capability=other_keys)) == Refuse(
        "scope_mismatch"
    )
    other_inbox = replace(cap, inbox_key_id=KeyId(b"\x01" * 8))
    assert _verdict(case, facts=replace(case.facts, capability=other_inbox)) == Refuse(
        "scope_mismatch"
    )
    other_id = replace(cap, capability_id=type(cap.capability_id)(b"\x02" * 16))
    assert _verdict(case, facts=replace(case.facts, capability=other_id)) == Refuse(
        "scope_mismatch"
    )


def test_cipher_failure_has_a_verdict() -> None:
    header = plain_header()
    facts = make_pickup_case().facts
    both = frozenset({header.inbox_key_id, header.recovery_key_id})
    assert cipher_failure_verdict(header, facts, frozenset(), 2) == Review("no_key")
    assert cipher_failure_verdict(header, facts, both, 1) == Review("refetch")
    assert cipher_failure_verdict(header, facts, both, 2) == Refuse("undecryptable")


def test_recovered_envelope_that_cannot_decrypt_waits_for_review() -> None:
    header = plain_header()
    facts = replace(make_pickup_case().facts, capability=None)
    tried = frozenset({header.inbox_key_id})
    assert cipher_failure_verdict(header, facts, tried, 2) == Review("recovered_unverified")
    assert cipher_failure_verdict(header, facts, frozenset(), 2) == Review("no_key")


def test_room_tone_over_the_ingest_limit_is_refused() -> None:
    take_ref = take_ref_for(LINK_SECRET, SESSION, ROOM_TONE_TAKE_INDEX)
    cap = make_capability(take_refs=frozenset({take_ref}))
    take = (SESSION, ROOM_TONE_TAKE_INDEX)
    case = make_pickup_case()
    facts = replace(case.facts, capability=cap, consented=frozenset({(*take, PARTICIPANT)}))
    for pcm, expected in ((ROOM_TONE_MAX_PCM_BYTES, Accept()), (ROOM_TONE_MAX_PCM_BYTES + 2, None)):
        header = plain_header(take_ref=take_ref, wav_len=44 + pcm)
        manifest = make_manifest(header, take_index=ROOM_TONE_TAKE_INDEX, kind="room_tone")
        observed = ObservedPlaintext(manifest.part_sha256, manifest.file_sha256)
        verdict = _verdict(
            case, envelope=InboxEnvelope(header, manifest), facts=facts, observed=observed
        )
        assert verdict == (expected or Refuse("scope_mismatch"))


def test_room_tone_only_lands_in_segment_zero() -> None:
    take_ref = take_ref_for(LINK_SECRET, SESSION, ROOM_TONE_TAKE_INDEX)
    cap = make_capability(take_refs=frozenset({take_ref}))
    take = (SESSION, ROOM_TONE_TAKE_INDEX)
    case = make_pickup_case()
    facts = replace(case.facts, capability=cap, consented=frozenset({(*take, PARTICIPANT)}))
    for segment, expected in ((0, Accept()), (1, Refuse("scope_mismatch"))):
        header = plain_header(segment_index=segment, take_ref=take_ref)
        manifest = make_manifest(header, take_index=ROOM_TONE_TAKE_INDEX, kind="room_tone")
        observed = ObservedPlaintext(manifest.part_sha256, manifest.file_sha256)
        verdict = _verdict(
            case, envelope=InboxEnvelope(header, manifest), facts=facts, observed=observed
        )
        assert verdict == expected
    assert wav_sha(header.wav_byte_length) == manifest.file_sha256


def test_route_switch_returns_the_saved_proof_or_review() -> None:
    case = make_pickup_case()
    manifest = case.envelope.manifest
    key = _landed_key(case)
    same = replace(case.facts, stored={key: _stored(manifest.file_sha256)})
    proof = saved_mac_for(LINK_SECRET, case.envelope.header.envelope_id, manifest.file_sha256)
    assert _verdict(case, facts=same) == AlreadyLanded(proof)
    differ = replace(case.facts, stored={key: _stored(sha256(b"another file"))})
    assert _verdict(case, facts=differ) == Review("landed_different")


def test_unknown_session_goes_to_review_not_refuse() -> None:
    case = make_pickup_case()
    facts = replace(case.facts, known_sessions=frozenset())
    assert _verdict(case, facts=facts) == Review("unknown_session")
    held = run(staged_state(case.envelope.header), [HostNeedsReview("unknown_session")])
    assert not may_delete_remote(held)


def test_link_secret_is_per_participant_so_a_swap_is_caught() -> None:
    assert secret_for(PARTICIPANT) == LINK_SECRET
    assert secret_for(OTHER_PARTICIPANT) != LINK_SECRET


def test_a_key_that_was_not_tried_keeps_the_remote_copy() -> None:
    header = plain_header()
    facts = make_pickup_case().facts
    stranger = KeyId(b"\x00" * 8)
    for key in (header.inbox_key_id, header.recovery_key_id):
        for tried in (frozenset({key}), frozenset({key, stranger})):
            for fetches in (1, 2, 9):
                assert cipher_failure_verdict(header, facts, tried, fetches) == Review("no_key")


def test_a_single_failed_download_is_refetched_before_the_copy_is_deletable() -> None:
    case = make_pickup_case()
    header, manifest = case.envelope.header, case.envelope.manifest
    attempt = frozenset({header.inbox_key_id, header.recovery_key_id})
    assert cipher_failure_verdict(header, case.facts, attempt, 1) == Review("refetch")
    assert cipher_failure_verdict(header, case.facts, attempt, 2) == Refuse("undecryptable")
    bad = ObservedPlaintext(manifest.part_sha256, sha256(b"nope"))
    assert _verdict(case, observed=bad) == Review("refetch")
    twice = ObservedPlaintext(manifest.part_sha256, sha256(b"nope"), mismatched_fetches=2)
    assert _verdict(case, observed=twice) == Refuse("bad_digest")
    unverified = make_pickup_case(with_capability=False)
    assert _verdict(unverified, observed=twice) == Review("recovered_unverified")


def test_an_unknown_revocation_kind_goes_to_review_at_pickup() -> None:
    case = make_pickup_case()
    kinds: tuple[Any, ...] = ("new_kind", None, ["removed"])
    for kind in kinds:
        facts = replace(case.facts, revocations=(Revocation(kind, NOW - 1, 1),))
        assert _verdict(case, facts=facts) == Review("unknown_refusal")


def test_an_unknown_revocation_never_hides_a_known_refusing_one() -> None:
    case = make_pickup_case()
    unknown: Any = "new_kind"
    early = Revocation(unknown, NOW - 2, 1)
    removed = Revocation("removed", NOW - 1, 2)
    for order in ((early, removed), (removed, early)):
        facts = replace(case.facts, revocations=order)
        assert _verdict(case, facts=facts) == Refuse("participant_removed")


@pytest.mark.parametrize("landed", [False, True])
def test_another_stored_file_goes_to_review_landed_or_not(landed: bool) -> None:
    case = make_pickup_case()
    stored = {_landed_key(case): _stored(sha256(b"other"), landed=landed)}
    assert _verdict(case, facts=replace(case.facts, stored=stored)) == Review("landed_different")


@pytest.mark.parametrize("seq", [0, 3])
def test_a_stored_part_that_differs_goes_to_review(seq: int) -> None:
    case = make_pickup_case()
    stored = {_landed_key(case): _stored(None, landed=False, parts={seq: sha256(b"other")})}
    assert _verdict(case, facts=replace(case.facts, stored=stored)) == Review("landed_different")


def test_the_same_file_not_yet_landed_is_accepted_so_the_host_only_lands_it() -> None:
    case = make_pickup_case()
    manifest = case.envelope.manifest
    parts = dict(enumerate(manifest.part_sha256))
    stored = {_landed_key(case): _stored(manifest.file_sha256, landed=False, parts=parts)}
    assert _verdict(case, facts=replace(case.facts, stored=stored)) == Accept()


def test_a_part_that_never_opens_is_refused_on_the_second_fetch() -> None:
    case = make_pickup_case()
    parts = (None, *case.observed.part_sha256[1:])
    once = ObservedPlaintext(parts, None)
    assert _verdict(case, observed=once) == Review("refetch")
    assert _verdict(case, observed=replace(once, mismatched_fetches=2)) == Refuse("bad_digest")


def _scope(case: PickupCase, **changes: object) -> CapabilityScope:
    made = CapabilityScope(case.capability, SESSION, PARTICIPANT, (TAKE_INDEX - 1, TAKE_INDEX))
    return replace(made, **changes)


def _held(case: PickupCase, facts: HostFacts, completed_ns: int = NOW, **scope: object):
    return held_file(case.envelope.header, _scope(case, **scope), facts, LINK_ROOT, completed_ns)


def _with_stored(case: PickupCase, stored: StoredSegment) -> HostFacts:
    return replace(case.facts, stored={_landed_key(case): stored})


@pytest.mark.parametrize("landed", [False, True])
def test_held_file_proves_the_exact_file_from_the_header_alone(landed: bool) -> None:
    case = make_pickup_case()
    header, digest = case.envelope.header, case.envelope.manifest.file_sha256
    held = _held(case, _with_stored(case, _stored(digest, landed=landed)))
    proof = saved_mac_for(LINK_SECRET, header.envelope_id, digest)
    assert held == HeldFile(_landed_key(case), digest, landed, proof)
    assert proof.hex() not in repr(held) and repr(proof) not in repr(held)


def test_held_file_proves_nothing_for_other_or_absent_audio() -> None:
    case = make_pickup_case()
    digest = case.envelope.manifest.file_sha256
    assert _held(case, case.facts) is None
    assert _held(case, _with_stored(case, _stored(None))) is None
    assert _held(case, _with_stored(case, _stored(sha256(b"other")))) is None
    here = _with_stored(case, _stored(digest))
    assert _held(case, here, takes=(TAKE_INDEX + 1,)) is None
    assert _held(case, here, participant_id=OTHER_PARTICIPANT) is None


def test_held_file_applies_scope_policy_consent_and_link_revocation_first() -> None:
    case = make_pickup_case()
    digest = case.envelope.manifest.file_sha256
    landed = _with_stored(case, _stored(digest))
    pending = _with_stored(case, _stored(digest, landed=False))
    narrow = replace(case.capability, take_refs=frozenset({OTHER_TAKE_REF}))
    assert _held(case, landed, capability=narrow) == Refuse("scope_mismatch")
    assert isinstance(_held(case, replace(landed, removal=LONG_GONE)), HeldFile)
    assert _held(case, replace(pending, removal=LONG_GONE)) == Refuse("participant_removed")
    assert _held(case, replace(landed, consented=frozenset())) == Refuse("consent_withdrawn")
    assert _held(case, replace(landed, known_sessions=frozenset())) == Review("unknown_session")
    revoked = (Revocation("link", NOW - 1, 1),)
    assert isinstance(_held(case, replace(landed, revocations=revoked)), HeldFile)
    assert _held(case, replace(pending, revocations=revoked)) == Refuse("link_revoked")


REMOVED_MS = NOW // 1_000_000
UNTIL_MS = REMOVED_MS + 24 * 60 * 60 * 1_000
CUT = (60_000, 60_500)
GRANT = Removal(REMOVED_MS, UNTIL_MS, CUT)
NO_GRANT = Removal(REMOVED_MS, UNTIL_MS, None)


def _ns(ms: int) -> int:
    return ms * 1_000_000


BEFORE, AT, LAST, OVER = (_ns(ms) for ms in (REMOVED_MS - 1, REMOVED_MS, UNTIL_MS - 1, UNTIL_MS))
REMOVED = Refuse("participant_removed")


@pytest.mark.parametrize(
    ("removal", "completed_ns", "expected"),
    [
        pytest.param(GRANT, BEFORE, Accept(), id="whole_before_the_removal"),
        pytest.param(GRANT, AT - 1, Accept(), id="within_the_last_millisecond_before"),
        pytest.param(GRANT, AT, Accept(CUT), id="at_the_removal"),
        pytest.param(GRANT, LAST, Accept(CUT), id="last_millisecond"),
        pytest.param(GRANT, OVER, REMOVED, id="time_is_up"),
        pytest.param(NO_GRANT, BEFORE, Accept(), id="no_grant_before"),
        pytest.param(NO_GRANT, AT, REMOVED, id="no_grant_after"),
        pytest.param(Removal(None, None, None), BEFORE, Review("unknown_refusal"), id="no_time"),
    ],
)
def test_a_removed_persons_file_by_when_the_broker_had_it(
    removal: Removal, completed_ns: int, expected: PickupVerdict
) -> None:
    case = make_pickup_case()
    facts = replace(case.facts, removal=removal)
    assert _verdict(case, facts=facts, completed_ns=completed_ns) == expected


@pytest.mark.parametrize("completed_ns", [BEFORE, AT, OVER])
def test_a_file_already_in_the_episode_is_proved_whenever_it_finished(completed_ns: int) -> None:
    case = make_pickup_case()
    manifest, header = case.envelope.manifest, case.envelope.header
    stored = {_landed_key(case): _stored(manifest.file_sha256)}
    proof = AlreadyLanded(saved_mac_for(LINK_SECRET, header.envelope_id, manifest.file_sha256))
    for removal in (GRANT, NO_GRANT, Removal(None, None, None)):
        facts = replace(case.facts, removal=removal, stored=stored)
        assert _verdict(case, facts=facts, completed_ns=completed_ns) == proof


@pytest.mark.parametrize(("completed_ns", "after"), [(BEFORE, False), (AT, True)])
def test_a_removed_person_who_had_not_agreed_to_the_take(completed_ns: int, after: bool) -> None:
    case = make_pickup_case()
    facts = replace(case.facts, removal=NO_GRANT, consented=frozenset())
    expected = REMOVED if after else Refuse("consent_withdrawn")
    assert _verdict(case, facts=facts, completed_ns=completed_ns) == expected


@pytest.mark.parametrize(("completed_ns", "has_grant"), [(BEFORE, True), (AT, True), (AT, False)])
def test_a_recovered_envelope_of_a_removed_person(completed_ns: int, has_grant: bool) -> None:
    case = make_pickup_case()
    facts = replace(case.facts, capability=None, removal=GRANT if has_grant else NO_GRANT)
    refused = completed_ns == AT and not has_grant
    expected = REMOVED if refused else Review("recovered")
    assert _verdict(case, facts=facts, completed_ns=completed_ns) == expected


def test_a_discarded_take_beats_a_grant() -> None:
    case = make_pickup_case()
    facts = replace(case.facts, removal=GRANT, tombstoned_takes=frozenset({(SESSION, TAKE_INDEX)}))
    assert _verdict(case, facts=facts, completed_ns=BEFORE) == Refuse("take_discarded")


REFUSED_PERSON = replace(GRANT, refused=True)


@pytest.mark.parametrize(
    ("changes", "completed_ns", "expected"),
    [
        pytest.param({}, AT - 1, REMOVED, id="whole_before_the_removal"),
        pytest.param({}, AT, REMOVED, id="at_the_removal"),
        pytest.param({"removal": Removal(None, None, None, True)}, AT, REMOVED, id="no_time"),
        pytest.param(
            {"revocations": (Revocation(cast(Any, "new_kind"), 0, 1),)},
            AT,
            REMOVED,
            id="beats_an_unknown_revocation",
        ),
        pytest.param({"capability": None}, AT, REMOVED, id="no_capability_row"),
        pytest.param(
            {"tombstoned_takes": frozenset({(SESSION, TAKE_INDEX)})},
            AT,
            Refuse("take_discarded"),
            id="a_discarded_take_says_so",
        ),
    ],
)
def test_a_refused_persons_file_that_is_not_in_the_episode(
    changes: dict[str, Any], completed_ns: int, expected: PickupVerdict
) -> None:
    case = make_pickup_case()
    facts = replace(case.facts, **{"removal": REFUSED_PERSON, **changes})
    assert _verdict(case, facts=facts, completed_ns=completed_ns) == expected


def test_a_refused_persons_file_in_the_episode_is_still_proved() -> None:
    case = make_pickup_case()
    manifest, header = case.envelope.manifest, case.envelope.header
    stored = {_landed_key(case): _stored(manifest.file_sha256)}
    facts = replace(case.facts, removal=REFUSED_PERSON, stored=stored)
    proof = saved_mac_for(LINK_SECRET, header.envelope_id, manifest.file_sha256)
    assert _verdict(case, facts=facts, completed_ns=AT) == AlreadyLanded(proof)


def test_a_dated_removal_revocation_spares_what_was_complete_before_it() -> None:
    case = make_pickup_case()
    dated = (Revocation("removed", OVER, 1),)
    facts = replace(case.facts, removal=GRANT, revocations=dated)
    assert _verdict(case, facts=facts, completed_ns=AT) == Accept(CUT)
    assert _verdict(case, facts=facts, completed_ns=OVER) == REMOVED
    # A spared removal does not hide an unknown kind beside it.
    unknown: Any = "new_kind"
    both = replace(facts, revocations=(*dated, Revocation(unknown, 0, 2)))
    assert _verdict(case, facts=both, completed_ns=AT) == Review("unknown_refusal")


@pytest.mark.parametrize(("completed_ns", "expected"), [(BEFORE, Accept()), (AT, REMOVED)])
def test_a_removed_persons_room_tone(completed_ns: int, expected: PickupVerdict) -> None:
    take_ref = take_ref_for(LINK_SECRET, SESSION, ROOM_TONE_TAKE_INDEX)
    cap = make_capability(take_refs=frozenset({take_ref}))
    case = make_pickup_case()
    header = plain_header(take_ref=take_ref)
    manifest = make_manifest(header, take_index=ROOM_TONE_TAKE_INDEX, kind="room_tone")
    facts = replace(
        case.facts,
        capability=cap,
        removal=GRANT,
        consented=frozenset({(SESSION, ROOM_TONE_TAKE_INDEX, PARTICIPANT)}),
    )
    verdict = _verdict(
        case,
        envelope=InboxEnvelope(header, manifest),
        facts=facts,
        observed=ObservedPlaintext(manifest.part_sha256, manifest.file_sha256),
        completed_ns=completed_ns,
    )
    assert verdict == expected
