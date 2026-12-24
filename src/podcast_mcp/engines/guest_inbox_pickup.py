"""Studio pickup verdicts for staged guest inbox envelopes (#5268)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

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
    WAV_HEADER_LEN,
    InboxEnvelope,
    InboxHeader,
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
    landed: Mapping[SegmentKey, Sha256]


@dataclass(frozen=True)
class ObservedPlaintext:
    part_sha256: tuple[Sha256, ...]
    file_sha256: Sha256
    mismatched_fetches: int = 1


MISMATCH_FETCHES_TO_REFUSE = 2


@dataclass(frozen=True)
class Accept:
    pass


@dataclass(frozen=True)
class AlreadyLanded:
    saved_mac: bytes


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


def _scope_ok(envelope: InboxEnvelope, cap: InboxCapability) -> bool:
    header, manifest = envelope.header, envelope.manifest
    if in_scope(cap, header) is not None:
        return False
    if manifest.kind != "room_tone":
        return True
    pcm_bytes = header.wav_byte_length - WAV_HEADER_LEN
    return header.segment_index == 0 and pcm_bytes <= ROOM_TONE_MAX_PCM_BYTES


def _policy_refusal(envelope: InboxEnvelope, facts: HostFacts) -> Refuse | Review | None:
    manifest = envelope.manifest
    take = (manifest.session_id, manifest.take_index)
    if manifest.participant_id in facts.removed_participants:
        return Refuse("participant_removed")
    if take in facts.tombstoned_takes:
        return Refuse("take_discarded")
    unknown = False
    for revocation in facts.revocations:
        if revocation.kind == "link" or not revocation_applies(
            revocation, envelope.header.take_ref
        ):
            continue
        if isinstance(revocation.kind, str) and revocation.kind in _FACT_REFUSAL:
            return Refuse(_FACT_REFUSAL[revocation.kind])
        unknown = True
    return Review("unknown_refusal") if unknown else None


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
    if cap is not None and not _scope_ok(envelope, cap):
        return Refuse("scope_mismatch")
    refusal = _policy_refusal(envelope, facts)
    if refusal:
        return refusal
    if cap is None:
        return Review("recovered")
    if manifest.session_id not in facts.known_sessions:
        return Review("unknown_session")
    take = (manifest.session_id, manifest.take_index)
    if (*take, manifest.participant_id) not in facts.consented:
        return Refuse("consent_withdrawn")
    secret = link_secret_for(root, header.capability_id, manifest.participant_id)
    landed = facts.landed.get((*take, manifest.participant_id, header.segment_index))
    if landed == manifest.file_sha256:
        return AlreadyLanded(saved_mac_for(secret, header.envelope_id, manifest.file_sha256))
    revoked = any(
        r.kind == "link"
        and revocation_applies(r, header.take_ref)
        and not link_revocation_spares(completed_ns, r)
        for r in facts.revocations
    )
    if revoked:
        return Refuse("link_revoked")
    return Review("landed_different") if landed is not None else Accept()
