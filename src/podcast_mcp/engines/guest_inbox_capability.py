"""Capability scope, reservations, revocation union and entitlement gates (#5268)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Literal, get_args

from podcast_mcp.engines.guest_inbox_ports import EntitlementDecision
from podcast_mcp.engines.guest_inbox_suite2 import PublicKeys, encode_public_keys
from podcast_mcp.engines.guest_inbox_wire import (
    TAG_LEN,
    WAV_HEADER_LEN,
    CapabilityId,
    InboxHeader,
    KeyId,
    Sha256,
    SuiteId,
    TakeRef,
    WorkspaceRef,
    header_hash,
    header_len,
    is_int,
    key_id,
    known_suite,
    sealed_manifest_max_len,
)
from podcast_mcp.util.coded_error import CodedValueError

NS_PER_HOUR = 3_600 * 1_000_000_000
NS_PER_DAY = 24 * NS_PER_HOUR
STAGING_DAYS = 14
STAGING_TTL_NS = STAGING_DAYS * NS_PER_DAY
INCOMPLETE_DAYS = 3
INCOMPLETE_TTL_NS = INCOMPLETE_DAYS * NS_PER_DAY
CAPABILITY_TTL_NS = 168 * NS_PER_HOUR
PRESIGN_TTL_S = 900

RevocationKind = Literal["link", "removed", "consent", "tombstone", "guest_withdrew", "key_retired"]
# After these, no new link or Send again takes over the upload told of them.
FINAL_REVOCATIONS: frozenset[RevocationKind] = frozenset(
    {"removed", "consent", "tombstone", "guest_withdrew"}
)
KNOWN_REVOCATIONS: frozenset[RevocationKind] = frozenset(get_args(RevocationKind))
RefusalReason = Literal[
    "no_entitlement",
    "entitlement_unavailable",
    "over_quota",
    "capacity",
    "expired",
    "revoked",
    "out_of_scope",
    "key_mismatch",
    "over_budget",
    "unknown_suite",
    "not_uploading",
    "not_reserved",
    "attempt_closed",
    "part_invalid",
    "part_conflict",
    "presign_unavailable",
]


@dataclass(frozen=True)
class InboxCapability:
    capability_id: CapabilityId
    workspace_ref: WorkspaceRef
    take_refs: frozenset[TakeRef]
    max_segments_per_take: int
    max_bytes: int
    inbox_key_id: KeyId
    recovery_key_id: KeyId
    # The one suite its headers may use, with no default: a stored capability that lost it is
    # refused, not read as some suite. Suite 2 is the only suite; Studio registers it with both
    # X-Wing keys, which the broker hands to the guest.
    suite_id: SuiteId
    public_keys: PublicKeys


def checked_capability(cap: InboxCapability) -> InboxCapability:
    """What the broker accepts at registration: a known suite (suite 2, the only one) and both
    X-Wing public keys, whose key ids are the capability's."""
    known_suite(cap.suite_id)
    keys = cap.public_keys
    if not isinstance(keys, PublicKeys):
        raise CodedValueError("a capability needs its keys", code="inbox_bad_keys")
    encode_public_keys(keys)
    if (key_id(keys.inbox_pk), key_id(keys.recovery_pk)) != (
        cap.inbox_key_id,
        cap.recovery_key_id,
    ):
        raise CodedValueError("keys do not match the key ids", code="inbox_bad_keys")
    return cap


def capability_refusal(cap: InboxCapability) -> Refused | None:
    """Every decision checks the capability first and refuses a malformed one (fail closed)."""
    try:
        checked_capability(cap)
    except CodedValueError as exc:
        return Refused("unknown_suite" if exc.code == "inbox_unknown_suite" else "key_mismatch")
    return None


def capability_public_keys(cap: InboxCapability) -> bytes:
    """The broker's answer to a guest's key request (authenticated by `cap_token` like every
    other call): `inbox_pk || recovery_pk`."""
    return encode_public_keys(checked_capability(cap).public_keys)


@dataclass(frozen=True)
class Revocation:
    kind: RevocationKind
    at_ns: int
    """When it was made. A ``removed`` one instead says when it takes effect, which may be later."""
    seq: int
    take_refs: frozenset[TakeRef] | None = None


@dataclass(frozen=True)
class CapabilityState:
    revocations: tuple[Revocation, ...]
    not_after_ns: int
    reservations: Mapping[Sha256, int]
    closed_attempts: frozenset[Sha256] = frozenset()

    @property
    def reserved_bytes(self) -> int:
        return sum(self.reservations.values())


@dataclass(frozen=True)
class Refused:
    reason: RefusalReason
    kind: RevocationKind | None = None


@dataclass(frozen=True)
class IntentGrant:
    reservation: int
    part_count: int
    cap_state: CapabilityState


def register_capability(
    cap: InboxCapability,
    now_ns: int,
    requested_not_after_ns: int,
    existing: CapabilityState | None = None,
) -> CapabilityState:
    """How the broker registers (or re-registers) a capability: it is checked first, so a
    capability without a known suite, or without keys matching its key ids, never lands."""
    checked_capability(cap)
    return register(now_ns, requested_not_after_ns, existing)


def register(
    now_ns: int, requested_not_after_ns: int, existing: CapabilityState | None = None
) -> CapabilityState:
    if existing is not None:
        return renew(existing, now_ns, requested_not_after_ns)
    limit = now_ns + CAPABILITY_TTL_NS
    return CapabilityState((), min(requested_not_after_ns, limit), {})


def renew(state: CapabilityState, now_ns: int, requested_not_after_ns: int) -> CapabilityState:
    limit = now_ns + CAPABILITY_TTL_NS
    return replace(state, not_after_ns=max(state.not_after_ns, min(requested_not_after_ns, limit)))


def revocation_applies(revocation: Revocation, take_ref: TakeRef) -> bool:
    return revocation.take_refs is None or take_ref in revocation.take_refs


def revocation_in_effect(revocation: Revocation, now_ns: int) -> bool:
    """Only ``removed`` is dated. Every other kind acts as soon as it is registered."""
    return revocation.kind != "removed" or now_ns >= revocation.at_ns


def revocation_spares(completed_ns: int, revocation: Revocation) -> bool:
    """A link revocation or a removal leaves alone what was complete before its ``at_ns``."""
    return revocation.kind in ("link", "removed") and completed_ns < revocation.at_ns


def add_revocation(state: CapabilityState, revocation: Revocation) -> CapabilityState:
    if revocation in state.revocations:
        return state
    merged = sorted((*state.revocations, revocation), key=lambda r: (r.at_ns, r.seq))
    return replace(state, revocations=tuple(merged))


def _rank(revocation: Revocation) -> int:
    """Final, then any other known kind, then one this broker does not know."""
    kind = revocation.kind
    if not isinstance(kind, str) or kind not in KNOWN_REVOCATIONS:
        return 2
    return 0 if kind in FINAL_REVOCATIONS else 1


def first_revocation(state: CapabilityState, take_ref: TakeRef, now_ns: int) -> Revocation | None:
    """The earliest in scope and in effect of the lowest rank."""
    applying = [
        r
        for r in state.revocations
        if revocation_applies(r, take_ref) and revocation_in_effect(r, now_ns)
    ]
    return min(applying, key=_rank, default=None)


def release(state: CapabilityState, attempt: Sha256) -> CapabilityState:
    if attempt not in state.reservations:
        return state
    kept = {key: size for key, size in state.reservations.items() if key != attempt}
    return replace(state, reservations=kept)


def close_attempt(state: CapabilityState, attempt: Sha256) -> CapabilityState:
    return replace(state, closed_attempts=state.closed_attempts | {attempt})


def reservation(header: InboxHeader) -> int:
    parts = header.part_count
    ciphertext = header.wav_byte_length - WAV_HEADER_LEN + TAG_LEN * parts
    return ciphertext + header_len(header.suite_id) + sealed_manifest_max_len(parts)


def entitlement_refusal(decision: EntitlementDecision) -> Refused | None:
    if not decision.allowed:
        return Refused("over_quota" if decision.reason == "over_quota" else "no_entitlement")
    capacity = decision.capacity_bytes
    if not is_int(capacity) or capacity < 0:
        return Refused("capacity")
    return None


def in_scope(cap: InboxCapability, header: InboxHeader) -> Refused | None:
    # No downgrade: a header of any suite but the capability's is refused (fail closed), so a
    # header that names a removed or unknown suite never stages.
    refusal = capability_refusal(cap)
    if refusal:
        return refusal
    if header.suite_id != cap.suite_id:
        return Refused("unknown_suite")
    if (
        header.capability_id != cap.capability_id
        or header.take_ref not in cap.take_refs
        or header.segment_index >= cap.max_segments_per_take
    ):
        return Refused("out_of_scope")
    if (header.inbox_key_id, header.recovery_key_id) != (cap.inbox_key_id, cap.recovery_key_id):
        return Refused("key_mismatch")
    return None


def revocation_refusal(
    cap_state: CapabilityState, header: InboxHeader, now_ns: int
) -> Refused | None:
    revocation = first_revocation(cap_state, header.take_ref, now_ns)
    return None if revocation is None else Refused("revoked", revocation.kind)


def scope_refusal(
    cap: InboxCapability, cap_state: CapabilityState, header: InboxHeader, now_ns: int
) -> Refused | None:
    refusal = capability_refusal(cap)
    if refusal:
        return refusal
    if header.suite_id != cap.suite_id:
        return Refused("unknown_suite")
    if now_ns >= cap_state.not_after_ns:
        return Refused("expired")
    return in_scope(cap, header)


def decide_intent(
    decision: EntitlementDecision,
    cap: InboxCapability,
    cap_state: CapabilityState,
    header: InboxHeader,
    now_ns: int,
) -> IntentGrant | Refused:
    refusal = (
        capability_refusal(cap)
        or revocation_refusal(cap_state, header, now_ns)
        or entitlement_refusal(decision)
        or scope_refusal(cap, cap_state, header, now_ns)
    )
    if refusal:
        return refusal
    attempt = header_hash(header)
    if attempt in cap_state.closed_attempts:
        return Refused("attempt_closed")
    held = cap_state.reservations.get(attempt)
    if held is not None:
        return IntentGrant(held, header.part_count, cap_state)
    needed = reservation(header)
    if needed > decision.capacity_bytes:
        return Refused("capacity")
    if cap_state.reserved_bytes + needed > cap.max_bytes:
        return Refused("over_budget")
    reserved = replace(cap_state, reservations={**cap_state.reservations, attempt: needed})
    return IntentGrant(needed, header.part_count, reserved)
