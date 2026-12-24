"""Studio pickup verdicts for staged guest inbox envelopes (#5268). Pure: no I/O."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from podcast_mcp.engines.guest_inbox import NeedsReviewReason, RefusalKind
from podcast_mcp.engines.guest_inbox_capability import (
    InboxCapability,
    Revocation,
    RevocationKind,
    in_scope,
    link_revocation_spares,
    revocation_applies,
)
from podcast_mcp.engines.guest_inbox_wire import (
    ROOM_TONE_MAX_PCM_BYTES,
    ROOM_TONE_TAKE_INDEX,
    WAV_HEADER_LEN,
    CapabilityId,
    InboxEnvelope,
    InboxHeader,
    InboxManifest,
    KeyId,
    Sha256,
    envelope_id_for,
    link_secret_for,
    origin_mac_valid,
    saved_commit_for,
    saved_mac_for,
    take_ref_for,
)

SegmentKey = tuple[str, int, str, int]
"""One keeper segment: session, take, participant, segment."""


@dataclass(frozen=True)
class StoredSegment:
    """What the host's upload store holds for one segment."""

    file_sha256: Sha256 | None
    """None while only parts are here."""
    part_sha256: Mapping[int, Sha256]
    landed: bool


@dataclass(frozen=True)
class HostFacts:
    capability: InboxCapability | None
    known_sessions: frozenset[str]
    removed_participants: frozenset[str]
    tombstoned_takes: frozenset[tuple[str, int]]
    consented: frozenset[tuple[str, int, str]]
    revocations: tuple[Revocation, ...]
    stored: Mapping[SegmentKey, StoredSegment]


@dataclass(frozen=True)
class ObservedPlaintext:
    part_sha256: tuple[Sha256 | None, ...]
    """None for a part that did not decrypt."""
    file_sha256: Sha256 | None
    mismatched_fetches: int = 1


@dataclass(frozen=True)
class CapabilityScope:
    """A capability and the takes of the one participant it was made for."""

    capability: InboxCapability
    session_id: str
    participant_id: str
    takes: tuple[int, ...]

    @property
    def capability_id(self) -> CapabilityId:
        return self.capability.capability_id


@dataclass(frozen=True)
class HeldFile:
    """This envelope's exact file is in the host's upload store."""

    key: SegmentKey
    file_sha256: Sha256
    landed: bool
    saved_mac: bytes = field(repr=False)


MISMATCH_FETCHES_TO_REFUSE = 2


@dataclass(frozen=True)
class Accept:
    pass


@dataclass(frozen=True)
class AlreadyLanded:
    saved_mac: bytes = field(repr=False)


@dataclass(frozen=True)
class Refuse:
    kind: RefusalKind


@dataclass(frozen=True)
class Review:
    reason: NeedsReviewReason


PickupVerdict = Accept | AlreadyLanded | Refuse | Review

_FACT_REFUSAL: dict[RevocationKind, RefusalKind] = {
    "removed": "participant_removed",
    "consent": "consent_withdrawn",
    "tombstone": "take_discarded",
    "guest_withdrew": "guest_withdrew",
    "key_retired": "key_retired",
}


def cipher_failure_verdict(
    header: InboxHeader, facts: HostFacts, tried_key_ids: frozenset[KeyId], mismatched_fetches: int
) -> Review | Refuse:
    keys = {header.inbox_key_id, header.recovery_key_id}
    if not keys & tried_key_ids:
        return Review("no_key")
    if facts.capability is None:
        return Review("recovered_unverified")
    if not keys <= tried_key_ids:
        return Review("no_key")
    if mismatched_fetches < MISMATCH_FETCHES_TO_REFUSE:
        return Review("refetch")
    return Refuse("undecryptable")


def _origin_ok(envelope: InboxEnvelope, link_root: bytes) -> bool:
    header, manifest = envelope.header, envelope.manifest
    secret = link_secret_for(link_root, header.capability_id, manifest.participant_id)
    expected_id = envelope_id_for(
        secret, header.take_ref, header.segment_index, manifest.file_sha256
    )
    return (
        origin_mac_valid(secret, header, manifest)
        and expected_id == header.envelope_id
        and take_ref_for(secret, manifest.session_id, manifest.take_index) == header.take_ref
        and saved_commit_for(secret, header.envelope_id, manifest.file_sha256)
        == header.saved_commit
    )


def _scope_ok(header: InboxHeader, room_tone: bool, cap: InboxCapability) -> bool:
    if in_scope(cap, header) is not None:
        return False
    if not room_tone:
        return True
    pcm_bytes = header.wav_byte_length - WAV_HEADER_LEN
    return header.segment_index == 0 and pcm_bytes <= ROOM_TONE_MAX_PCM_BYTES


def _policy_refusal(
    header: InboxHeader, take: tuple[str, int], participant_id: str, facts: HostFacts
) -> Refuse | Review | None:
    if participant_id in facts.removed_participants:
        return Refuse("participant_removed")
    if take in facts.tombstoned_takes:
        return Refuse("take_discarded")
    unknown = False
    for revocation in facts.revocations:
        if revocation.kind == "link" or not revocation_applies(revocation, header.take_ref):
            continue
        if isinstance(revocation.kind, str) and revocation.kind in _FACT_REFUSAL:
            return Refuse(_FACT_REFUSAL[revocation.kind])
        unknown = True
    return Review("unknown_refusal") if unknown else None


def _admission(
    header: InboxHeader,
    session_id: str,
    take_index: int,
    participant_id: str,
    cap: InboxCapability | None,
    facts: HostFacts,
) -> Refuse | Review | None:
    """Scope, host policy, recovery, session and consent, in that order."""
    room_tone = take_index == ROOM_TONE_TAKE_INDEX
    if cap is not None and not _scope_ok(header, room_tone, cap):
        return Refuse("scope_mismatch")
    refusal = _policy_refusal(header, (session_id, take_index), participant_id, facts)
    if refusal:
        return refusal
    if cap is None:
        return Review("recovered")
    if session_id not in facts.known_sessions:
        return Review("unknown_session")
    if (session_id, take_index, participant_id) not in facts.consented:
        return Refuse("consent_withdrawn")
    return None


def _link_revoked(header: InboxHeader, facts: HostFacts, completed_ns: int) -> bool:
    return any(
        r.kind == "link"
        and revocation_applies(r, header.take_ref)
        and not link_revocation_spares(completed_ns, r)
        for r in facts.revocations
    )


def scope_take_index(header: InboxHeader, scope: CapabilityScope, link_root: bytes) -> int | None:
    """The take of *scope* that the header's ``take_ref`` names."""
    secret = link_secret_for(link_root, header.capability_id, scope.participant_id)
    return next(
        (
            take
            for take in scope.takes
            if take_ref_for(secret, scope.session_id, take) == header.take_ref
        ),
        None,
    )


def held_file(
    header: InboxHeader,
    scope: CapabilityScope,
    facts: HostFacts,
    link_root: bytes,
    completed_ns: int,
) -> HeldFile | Refuse | Review | None:
    """Prove from the header, the capability row and stored digests that the file is here.

    None when the stored audio does not prove this envelope. ``completed_ns`` is 0 for an
    envelope the broker lists without one, which no link revocation can then revoke.
    """
    take_index = scope_take_index(header, scope, link_root)
    if take_index is None:
        return None
    secret = link_secret_for(link_root, header.capability_id, scope.participant_id)
    refusal = _admission(
        header, scope.session_id, take_index, scope.participant_id, scope.capability, facts
    )
    if refusal:
        return refusal
    key = (scope.session_id, take_index, scope.participant_id, header.segment_index)
    stored = facts.stored.get(key)
    if stored is None or stored.file_sha256 is None:
        return None
    digest = stored.file_sha256
    if (
        envelope_id_for(secret, header.take_ref, header.segment_index, digest) != header.envelope_id
        or saved_commit_for(secret, header.envelope_id, digest) != header.saved_commit
    ):
        return None
    if not stored.landed and _link_revoked(header, facts, completed_ns):
        return Refuse("link_revoked")
    return HeldFile(key, digest, stored.landed, saved_mac_for(secret, header.envelope_id, digest))


def _differs(stored: StoredSegment, manifest: InboxManifest) -> bool:
    if stored.file_sha256 is not None and stored.file_sha256 != manifest.file_sha256:
        return True
    return any(
        seq >= len(manifest.part_sha256) or manifest.part_sha256[seq] != digest
        for seq, digest in stored.part_sha256.items()
    )


def pickup_verdict(
    envelope: InboxEnvelope,
    facts: HostFacts,
    observed: ObservedPlaintext,
    link_roots: Mapping[KeyId, bytes],
    completed_ns: int,
) -> PickupVerdict:
    header, manifest = envelope.header, envelope.manifest
    root = link_roots.get(header.inbox_key_id)
    if root is None:
        return Review("no_key")
    cap = facts.capability
    if not _origin_ok(envelope, root):
        return Review("recovered_unverified") if cap is None else Refuse("bad_origin")
    if observed.file_sha256 != manifest.file_sha256 or observed.part_sha256 != manifest.part_sha256:
        if cap is None:
            return Review("recovered_unverified")
        if observed.mismatched_fetches < MISMATCH_FETCHES_TO_REFUSE:
            return Review("refetch")
        return Refuse("bad_digest")
    refusal = _admission(
        header,
        manifest.session_id,
        manifest.take_index,
        manifest.participant_id,
        cap,
        facts,
    )
    if refusal:
        return refusal
    secret = link_secret_for(root, header.capability_id, manifest.participant_id)
    key = (manifest.session_id, manifest.take_index, manifest.participant_id, header.segment_index)
    stored = facts.stored.get(key)
    if stored is not None and stored.landed and stored.file_sha256 == manifest.file_sha256:
        return AlreadyLanded(saved_mac_for(secret, header.envelope_id, manifest.file_sha256))
    if _link_revoked(header, facts, completed_ns):
        return Refuse("link_revoked")
    if stored is not None and _differs(stored, manifest):
        return Review("landed_different")
    return Accept()
