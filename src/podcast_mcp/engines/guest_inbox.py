"""Per-envelope state machine, guest receipts and the intent and presign gates (#5268)."""

from __future__ import annotations

import hmac
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Literal

from podcast_mcp.engines.guest_inbox_capability import (
    INCOMPLETE_TTL_NS,
    PRESIGN_TTL_S,
    STAGING_TTL_NS,
    CapabilityState,
    InboxCapability,
    IntentGrant,
    Refused,
    Revocation,
    RevocationKind,
    capability_refusal,
    decide_intent,
    entitlement_refusal,
    first_revocation,
    revocation_applies,
    revocation_in_effect,
    revocation_refusal,
    revocation_spares,
    scope_refusal,
)
from podcast_mcp.engines.guest_inbox_ports import (
    EntitlementDecision,
    EntitlementUnavailable,
    HostInboxEntitlement,
    InboxPresigner,
    PresignedPut,
)
from podcast_mcp.engines.guest_inbox_wire import (
    MANIFEST_OBJECT,
    SALT_LEN,
    TAG_LEN,
    EnvelopeId,
    InboxHeader,
    KeyId,
    Sha256,
    fixed_bytes,
    header_hash,
    is_int,
    object_key,
    part_ciphertext_len,
    part_object_name,
    saved_mac_for,
    sealed_manifest_max_len,
    sha256,
)

NeedsReviewReason = Literal[
    "land_failed",
    "unknown_session",
    "no_key",
    "landed_different",
    "recovered",
    "recovered_unverified",
    "refetch",
    "unknown_refusal",
]
RefusalKind = Literal[
    "bad_origin",
    "scope_mismatch",
    "bad_digest",
    "undecryptable",
    "participant_removed",
    "take_discarded",
    "consent_withdrawn",
    "link_revoked",
    "guest_withdrew",
    "key_retired",
]
CloseCause = Literal[
    "expired", "abandoned", "refused", "damaged", "part_conflict", "withdrawn", "key_retired"
]
RejectReason = Literal[
    "part_invalid", "incomplete", "manifest_conflict", "bad_proof", "unknown_revocation"
]
LocalCopy = Literal["present", "absent", "unknown"]


@dataclass(frozen=True)
class PartStaged:
    ct_len: int
    ct_sha256: Sha256


@dataclass(frozen=True)
class Uploading:
    header: InboxHeader
    parts: Mapping[int, PartStaged]
    manifest: PartStaged | None
    last_part_ns: int


@dataclass(frozen=True)
class Staged:
    header: InboxHeader
    completed_ns: int
    expires_ns: int


@dataclass(frozen=True)
class PickedUp:
    header: InboxHeader
    completed_ns: int
    expires_ns: int


@dataclass(frozen=True)
class NeedsReview:
    header: InboxHeader
    completed_ns: int
    reason: NeedsReviewReason
    expires_ns: int


@dataclass(frozen=True)
class Saved:
    saved_mac: bytes


@dataclass(frozen=True)
class Closed:
    cause: CloseCause
    detail: str | None = None
    saved_commit: Sha256 | None = field(default=None, compare=False)


@dataclass(frozen=True)
class Rejected:
    reason: RejectReason


InboxState = Uploading | Staged | PickedUp | NeedsReview | Saved | Closed
LiveState = Uploading | Staged | PickedUp | NeedsReview


@dataclass(frozen=True)
class ManifestStaged:
    ct_len: int
    ct_sha256: Sha256


@dataclass(frozen=True)
class PartArrived:
    seq: int
    ct_len: int
    ct_sha256: Sha256


@dataclass(frozen=True)
class Completed:
    pass


@dataclass(frozen=True)
class Tick:
    pass


@dataclass(frozen=True)
class PresignConflicted:
    pass


@dataclass(frozen=True)
class HostFetched:
    pass


@dataclass(frozen=True)
class HostLanded:
    saved_mac: bytes


@dataclass(frozen=True)
class HostNeedsReview:
    reason: NeedsReviewReason


@dataclass(frozen=True)
class HostRefused:
    kind: RefusalKind


@dataclass(frozen=True)
class GuestWithdrew:
    pass


@dataclass(frozen=True)
class KeyRetired:
    key_id: KeyId


@dataclass(frozen=True)
class Revoked:
    revocation: Revocation


InboxEvent = (
    ManifestStaged
    | PartArrived
    | Completed
    | Tick
    | PresignConflicted
    | HostFetched
    | HostLanded
    | HostNeedsReview
    | HostRefused
    | GuestWithdrew
    | KeyRetired
    | Revoked
)

REVOCATION_CLOSE: dict[RevocationKind, tuple[CloseCause, str | None]] = {
    "link": ("refused", "link_revoked"),
    "removed": ("refused", "participant_removed"),
    "consent": ("refused", "consent_withdrawn"),
    "tombstone": ("refused", "take_discarded"),
    "guest_withdrew": ("withdrawn", None),
    "key_retired": ("key_retired", None),
}


_REFUSAL_CLOSE: dict[RefusalKind, Closed] = {
    "scope_mismatch": Closed("refused", "scope_mismatch"),
    "participant_removed": Closed("refused", "participant_removed"),
    "take_discarded": Closed("refused", "take_discarded"),
    "consent_withdrawn": Closed("refused", "consent_withdrawn"),
    "link_revoked": Closed("refused", "link_revoked"),
    "guest_withdrew": Closed("withdrawn"),
    "key_retired": Closed("key_retired"),
    "bad_origin": Closed("damaged", "bad_origin"),
    "bad_digest": Closed("damaged", "bad_digest"),
    "undecryptable": Closed("damaged", "undecryptable"),
}


def start_envelope(header: InboxHeader, now_ns: int) -> Uploading:
    return Uploading(header, {}, None, now_ns)


def _proof_matches(saved_commit: Sha256 | None, saved_mac: bytes) -> bool:
    if saved_commit is None or not isinstance(saved_mac, bytes):
        return False
    fixed_bytes(saved_commit, 32, "saved_commit")
    return hmac.compare_digest(sha256(saved_mac), saved_commit)


def _after_revocation(
    state: LiveState, revocation: Revocation, now_ns: int
) -> InboxState | Rejected:
    if not isinstance(revocation.kind, str) or revocation.kind not in REVOCATION_CLOSE:
        return Rejected("unknown_revocation")
    if not revocation_applies(revocation, state.header.take_ref):
        return state
    if not revocation_in_effect(revocation, now_ns):
        return state
    if not isinstance(state, Uploading) and revocation_spares(state.completed_ns, revocation):
        return state
    cause, detail = REVOCATION_CLOSE[revocation.kind]
    return Closed(cause, detail)


def _after_tick(state: LiveState, now_ns: int) -> InboxState:
    if isinstance(state, Uploading):
        return Closed("abandoned") if now_ns - state.last_part_ns >= INCOMPLETE_TTL_NS else state
    return Closed("expired") if now_ns >= state.expires_ns else state


def _digest_ok(digest: Sha256) -> bool:
    return isinstance(digest, bytes) and len(digest) == 32


def _after_part(state: Uploading, event: PartArrived, now_ns: int) -> InboxState | Rejected:
    header = state.header
    if (
        not is_int(event.seq)
        or not is_int(event.ct_len)
        or not _digest_ok(event.ct_sha256)
        or not 0 <= event.seq < header.part_count
    ):
        return Rejected("part_invalid")
    if event.ct_len != part_ciphertext_len(header.wav_byte_length, event.seq):
        return Rejected("part_invalid")
    known = state.parts.get(event.seq)
    if known is None:
        parts = {**state.parts, event.seq: PartStaged(event.ct_len, event.ct_sha256)}
        return replace(state, parts=parts, last_part_ns=now_ns)
    if known.ct_sha256 == event.ct_sha256:
        return state
    return Closed("part_conflict")


def manifest_ct_len_ok(header: InboxHeader, ct_len: int) -> bool:
    return SALT_LEN + TAG_LEN < ct_len <= sealed_manifest_max_len(header.part_count)


def _after_manifest(state: Uploading, event: ManifestStaged) -> InboxState | Rejected:
    if (
        not is_int(event.ct_len)
        or not _digest_ok(event.ct_sha256)
        or not manifest_ct_len_ok(state.header, event.ct_len)
    ):
        return Rejected("part_invalid")
    if state.manifest is None:
        return replace(state, manifest=PartStaged(event.ct_len, event.ct_sha256))
    return state if state.manifest.ct_sha256 == event.ct_sha256 else Rejected("manifest_conflict")


def _after_completed(state: Uploading, now_ns: int) -> InboxState | Rejected:
    complete = state.manifest is not None and set(state.parts) == set(
        range(state.header.part_count)
    )
    if not complete:
        return Rejected("incomplete")
    return Staged(state.header, now_ns, now_ns + STAGING_TTL_NS)


def _after_host_event(state: LiveState, event: InboxEvent, now_ns: int) -> InboxState:
    if isinstance(state, Uploading):
        return state
    if isinstance(event, HostRefused):
        closed = _REFUSAL_CLOSE.get(event.kind) if isinstance(event.kind, str) else None
        if closed is None:
            return NeedsReview(
                state.header, state.completed_ns, "unknown_refusal", state.expires_ns
            )
        return closed
    if isinstance(event, HostFetched) and isinstance(state, Staged):
        return PickedUp(state.header, state.completed_ns, state.expires_ns)
    if isinstance(event, HostNeedsReview):
        return NeedsReview(state.header, state.completed_ns, event.reason, state.expires_ns)
    return state


def apply(state: InboxState, event: InboxEvent, now_ns: int) -> InboxState | Rejected:
    if isinstance(state, Saved):
        return state
    commit = state.saved_commit if isinstance(state, Closed) else state.header.saved_commit
    if isinstance(event, HostLanded) and _proof_matches(commit, event.saved_mac):
        return Saved(event.saved_mac)
    if isinstance(state, Closed):
        return state
    result = _apply_live(state, event, now_ns)
    if isinstance(result, Closed):
        return replace(result, saved_commit=commit)
    return result


def _apply_live(state: LiveState, event: InboxEvent, now_ns: int) -> InboxState | Rejected:
    lapsed = _after_tick(state, now_ns)
    if isinstance(lapsed, Closed):
        return lapsed
    if isinstance(event, HostLanded):
        return Rejected("bad_proof")
    if isinstance(event, Revoked):
        return _after_revocation(state, event.revocation, now_ns)
    if isinstance(event, GuestWithdrew):
        return Closed("withdrawn")
    if isinstance(event, KeyRetired):
        keys = (state.header.inbox_key_id, state.header.recovery_key_id)
        return Closed("key_retired") if event.key_id in keys else state
    if isinstance(event, Tick):
        return state
    if isinstance(event, PresignConflicted):
        return Closed("part_conflict") if isinstance(state, Uploading) else state
    if isinstance(state, Uploading):
        if isinstance(event, ManifestStaged):
            return _after_manifest(state, event)
        if isinstance(event, PartArrived):
            return _after_part(state, event, now_ns)
        if isinstance(event, Completed):
            return _after_completed(state, now_ns)
        return state
    return _after_host_event(state, event, now_ns)


def staged_bytes(state: Uploading) -> int:
    return sum(part.ct_len - TAG_LEN for part in state.parts.values())


def may_release_local_copy(
    state: InboxState, envelope_id: EnvelopeId, file_sha256: Sha256, link_secret: bytes
) -> bool:
    if not isinstance(state, Saved):
        return False
    expected = saved_mac_for(link_secret, envelope_id, file_sha256)
    return hmac.compare_digest(state.saved_mac, expected)


def may_delete_remote(state: InboxState) -> bool:
    return isinstance(state, Saved | Closed)


@dataclass(frozen=True)
class InboxExpiry:
    envelope_id: EnvelopeId
    expires_ns: int
    cause: Literal["staging_ttl", "incomplete_ttl"]


def expiry_of(state: InboxState) -> InboxExpiry | None:
    if isinstance(state, Saved | Closed):
        return None
    envelope_id = state.header.envelope_id
    if isinstance(state, Uploading):
        return InboxExpiry(envelope_id, state.last_part_ns + INCOMPLETE_TTL_NS, "incomplete_ttl")
    return InboxExpiry(envelope_id, state.expires_ns, "staging_ttl")


@dataclass(frozen=True)
class PartTarget:
    seq: int


@dataclass(frozen=True)
class ManifestTarget:
    pass


@dataclass(frozen=True)
class PresignGrant:
    key: str
    ttl_s: int
    ct_len: int
    ct_sha256: Sha256


def _target_refusal(
    state: Uploading, target: PartTarget | ManifestTarget, ct_len: int, digest: Sha256
) -> Refused | None:
    header = state.header
    if not _digest_ok(digest) or not is_int(ct_len):
        return Refused("part_invalid")
    if isinstance(target, ManifestTarget):
        if not manifest_ct_len_ok(header, ct_len):
            return Refused("part_invalid")
        known = state.manifest
    else:
        if not is_int(target.seq) or not 0 <= target.seq < header.part_count:
            return Refused("part_invalid")
        if ct_len != part_ciphertext_len(header.wav_byte_length, target.seq):
            return Refused("part_invalid")
        known = state.parts.get(target.seq)
    return Refused("part_conflict") if known and known.ct_sha256 != digest else None


def decide_presign(
    decision: EntitlementDecision,
    cap: InboxCapability,
    cap_state: CapabilityState,
    state: InboxState,
    target: PartTarget | ManifestTarget,
    ct_len: int,
    ct_sha256: Sha256,
    now_ns: int,
) -> PresignGrant | Refused:
    if not isinstance(state, Uploading):
        return Refused("not_uploading")
    header = state.header
    refusal = (
        capability_refusal(cap)
        or revocation_refusal(cap_state, header, now_ns)
        or entitlement_refusal(decision)
        or scope_refusal(cap, cap_state, header, now_ns)
    )
    if refusal:
        return refusal
    if isinstance(_after_tick(state, now_ns), Closed):
        return Refused("not_uploading")
    attempt = header_hash(header)
    if attempt in cap_state.closed_attempts:
        return Refused("attempt_closed")
    if attempt not in cap_state.reservations:
        return Refused("not_reserved")
    if cap_state.reserved_bytes > cap.max_bytes:
        return Refused("over_budget")
    refusal = _target_refusal(state, target, ct_len, ct_sha256)
    if refusal:
        return refusal
    name = MANIFEST_OBJECT if isinstance(target, ManifestTarget) else part_object_name(target.seq)
    key = object_key(cap.workspace_ref, header.capability_id, header.envelope_id, attempt, name)
    return PresignGrant(key, PRESIGN_TTL_S, ct_len, ct_sha256)


def _resolve(
    entitlement: HostInboxEntitlement, cap: InboxCapability
) -> EntitlementDecision | Refused:
    try:
        return entitlement.resolve(cap.workspace_ref)
    except EntitlementUnavailable:
        return Refused("entitlement_unavailable")


def request_intent(
    entitlement: HostInboxEntitlement,
    cap: InboxCapability,
    cap_state: CapabilityState,
    header: InboxHeader,
    now_ns: int,
) -> IntentGrant | Refused:
    revoked = revocation_refusal(cap_state, header, now_ns)
    if revoked:
        return revoked
    decision = _resolve(entitlement, cap)
    if isinstance(decision, Refused):
        return decision
    return decide_intent(decision, cap, cap_state, header, now_ns)


def settle(cap_state: CapabilityState, state: InboxState, now_ns: int) -> InboxState:
    """The state an answer shows: after ``Tick`` and any revocation now in effect."""
    ticked = apply(state, Tick(), now_ns)
    assert not isinstance(ticked, Rejected)
    if not isinstance(ticked, Uploading):
        return ticked
    revocation = first_revocation(cap_state, ticked.header.take_ref, now_ns)
    if revocation is None:
        return ticked
    revoked = apply(ticked, Revoked(revocation), now_ns)
    return ticked if isinstance(revoked, Rejected) else revoked


def request_complete(
    cap_state: CapabilityState, state: InboxState, now_ns: int
) -> InboxState | Rejected:
    """A guest's ``complete``: ``settle``, then ``Completed``. A revocation still in scope after
    ``settle`` is of an unknown kind: the upload stays ``uploading``, never ``Staged``."""
    settled = settle(cap_state, state, now_ns)
    if isinstance(settled, Uploading) and first_revocation(
        cap_state, settled.header.take_ref, now_ns
    ):
        return settled
    return apply(settled, Completed(), now_ns)


def request_presign(
    presigner: InboxPresigner,
    entitlement: HostInboxEntitlement,
    cap: InboxCapability,
    cap_state: CapabilityState,
    state: InboxState,
    target: PartTarget | ManifestTarget,
    ct_len: int,
    ct_sha256: Sha256,
    now_ns: int,
) -> PresignedPut | Refused:
    if isinstance(state, Uploading):
        revoked = revocation_refusal(cap_state, state.header, now_ns)
        if revoked:
            return revoked
    decision = _resolve(entitlement, cap)
    if isinstance(decision, Refused):
        return decision
    grant = decide_presign(decision, cap, cap_state, state, target, ct_len, ct_sha256, now_ns)
    if isinstance(grant, Refused):
        return grant
    signed = presigner.presign_part(grant.key, grant.ct_len, grant.ct_sha256, grant.ttl_s)
    return signed if signed is not None else Refused("presign_unavailable")
