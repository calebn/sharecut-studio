"""Capability scope, reservations, revocation union and entitlement gates (#5268)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Literal

from podcast_mcp.engines.guest_inbox_ports import EntitlementDecision
from podcast_mcp.engines.guest_inbox_wire import (
    HEADER_LEN,
    SUITE_1,
    TAG_LEN,
    WAV_HEADER_LEN,
    CapabilityId,
    InboxHeader,
    KeyId,
    Sha256,
    TakeRef,
    WorkspaceRef,
    header_hash,
    is_int,
    sealed_manifest_max_len,
)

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


@dataclass(frozen=True)
class Revocation:
    kind: RevocationKind
    at_ns: int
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


def link_revocation_spares(completed_ns: int, revocation: Revocation) -> bool:
    return revocation.kind == "link" and completed_ns < revocation.at_ns


def add_revocation(state: CapabilityState, revocation: Revocation) -> CapabilityState:
    if revocation in state.revocations:
        return state
    merged = sorted((*state.revocations, revocation), key=lambda r: (r.at_ns, r.seq))
    return replace(state, revocations=tuple(merged))


def first_revocation(state: CapabilityState, take_ref: TakeRef) -> Revocation | None:
    """The earliest in scope, but a final one goes before any other."""
    applying = [r for r in state.revocations if revocation_applies(r, take_ref)]
    final = next((r for r in applying if r.kind in FINAL_REVOCATIONS), None)
    return final or next(iter(applying), None)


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
    return ciphertext + HEADER_LEN + sealed_manifest_max_len(parts)


def entitlement_refusal(decision: EntitlementDecision) -> Refused | None:
    if not decision.allowed:
        return Refused("over_quota" if decision.reason == "over_quota" else "no_entitlement")
    capacity = decision.capacity_bytes
    if not is_int(capacity) or capacity < 0:
        return Refused("capacity")
    return None


def in_scope(cap: InboxCapability, header: InboxHeader) -> Refused | None:
    if header.suite_id != SUITE_1:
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


def revocation_refusal(cap_state: CapabilityState, header: InboxHeader) -> Refused | None:
    revocation = first_revocation(cap_state, header.take_ref)
    return None if revocation is None else Refused("revoked", revocation.kind)


def scope_refusal(
    cap: InboxCapability, cap_state: CapabilityState, header: InboxHeader, now_ns: int
) -> Refused | None:
    if header.suite_id != SUITE_1:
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
        revocation_refusal(cap_state, header)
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
