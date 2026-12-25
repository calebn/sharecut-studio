"""Shared builders and doubles for the guest inbox engine tests."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, replace

from podcast_mcp.engines.guest_inbox import (
    Completed,
    InboxEvent,
    InboxState,
    ManifestStaged,
    PartArrived,
    Rejected,
    apply,
    start_envelope,
)
from podcast_mcp.engines.guest_inbox_capability import (
    NS_PER_DAY,
    CapabilityState,
    InboxCapability,
    register,
    reservation,
)
from podcast_mcp.engines.guest_inbox_pickup import HostFacts, ObservedPlaintext
from podcast_mcp.engines.guest_inbox_ports import (
    EntitlementDecision,
    EntitlementReason,
    InboxCipherError,
    PresignedPut,
)
from podcast_mcp.engines.guest_inbox_suite2 import PublicKeys
from podcast_mcp.engines.guest_inbox_wire import (
    PCM_PART_BYTES,
    SUITE_2,
    WAV_HEADER_LEN,
    WRAP_LEN_2,
    XWING_PK_LEN,
    CapabilityId,
    InboxEnvelope,
    InboxHeader,
    InboxManifest,
    KeyId,
    Kind,
    Sha256,
    SuiteId,
    TakeRef,
    WorkspaceRef,
    envelope_id_for,
    header_hash,
    key_id,
    link_root_for,
    link_secret_for,
    part_bounds,
    saved_commit_for,
    saved_mac_for,
    sha256,
    sign_manifest,
    take_ref_for,
)

RECOVERY_SEED = hashlib.sha256(b"fixture/recovery_seed").digest()
OTHER_SECRET = hashlib.sha256(b"fixture/other_secret").digest()
CAPABILITY_ID = CapabilityId(hashlib.sha256(b"fixture/cap").digest()[:16])
# Layout-only stand-ins for X-Wing public keys: the right length, never loaded as keys.
INBOX_PK = hashlib.shake_256(b"fixture/inbox_pk").digest(XWING_PK_LEN)
RECOVERY_PK = hashlib.shake_256(b"fixture/recovery_pk").digest(XWING_PK_LEN)
INBOX_KEY_ID = key_id(INBOX_PK)
LINK_ROOT = link_root_for(RECOVERY_SEED, INBOX_KEY_ID)
WORKSPACE = WorkspaceRef("ws_main")
WAV_THREE_PARTS = WAV_HEADER_LEN + 2 * PCM_PART_BYTES + 1
SESSION = "sess-1"
PARTICIPANT = "p_0a1b2c3d"
OTHER_PARTICIPANT = "p_deadbeef"
TAKE_INDEX = 2
LINK_SECRET = link_secret_for(LINK_ROOT, CAPABILITY_ID, PARTICIPANT)
TAKE_REF = take_ref_for(LINK_SECRET, SESSION, TAKE_INDEX)
OTHER_TAKE_REF = take_ref_for(LINK_SECRET, SESSION, TAKE_INDEX + 1)
NOW = 1_000 * NS_PER_DAY
MANIFEST_CT_LEN = 300


def secret_for(participant: str) -> bytes:
    return link_secret_for(LINK_ROOT, CAPABILITY_ID, participant)


def decision(reason: EntitlementReason = "ok", capacity: int = 10**12) -> EntitlementDecision:
    return EntitlementDecision(reason=reason, capacity_bytes=capacity)


def wav_sha(wav_len: int) -> Sha256:
    return sha256(b"fixture/wav/" + str(wav_len).encode())


def plain_header(
    wav_len: int = WAV_THREE_PARTS,
    segment_index: int = 0,
    take_ref: TakeRef = TAKE_REF,
    wraps: bytes = b"\x01",
) -> InboxHeader:
    envelope_id = envelope_id_for(LINK_SECRET, take_ref, segment_index, wav_sha(wav_len))
    return InboxHeader(
        envelope_id=envelope_id,
        capability_id=CAPABILITY_ID,
        take_ref=take_ref,
        segment_index=segment_index,
        wav_byte_length=wav_len,
        inbox_key_id=INBOX_KEY_ID,
        recovery_key_id=key_id(RECOVERY_PK),
        saved_commit=saved_commit_for(LINK_SECRET, envelope_id, wav_sha(wav_len)),
        wrap_inbox=wraps * WRAP_LEN_2,
        wrap_recovery=b"\x02" * WRAP_LEN_2,
        suite_id=SUITE_2,
    )


def make_manifest(
    header: InboxHeader,
    *,
    session: str = SESSION,
    take_index: int = TAKE_INDEX,
    participant: str = PARTICIPANT,
    secret: bytes | None = None,
    kind: Kind = "keeper",
) -> InboxManifest:
    unsigned = InboxManifest(
        kind=kind,
        take_index=take_index,
        file_sha256=wav_sha(header.wav_byte_length),
        join_offset_ms=None,
        session_id=session,
        participant_id=participant,
        input_device=None,
        clipping=None,
        clipping_truncated=False,
        part_sha256=tuple(sha256(b"fixture/part/%d" % i) for i in range(header.part_count)),
        origin_mac=b"\x00" * 32,
    )
    return sign_manifest(secret or secret_for(participant), header, unsigned)


def saved_mac(header: InboxHeader | None = None) -> bytes:
    header = header or plain_header()
    return saved_mac_for(LINK_SECRET, header.envelope_id, wav_sha(header.wav_byte_length))


def make_capability(
    *, take_refs: frozenset[TakeRef] | None = None, max_bytes: int = 10**10, max_segments: int = 4
) -> InboxCapability:
    return InboxCapability(
        capability_id=CAPABILITY_ID,
        workspace_ref=WORKSPACE,
        take_refs=take_refs if take_refs is not None else frozenset({TAKE_REF}),
        max_segments_per_take=max_segments,
        max_bytes=max_bytes,
        inbox_key_id=INBOX_KEY_ID,
        recovery_key_id=key_id(RECOVERY_PK),
        suite_id=SUITE_2,
        public_keys=PublicKeys(INBOX_PK, RECOVERY_PK),
    )


def make_cap_state(*headers: InboxHeader) -> CapabilityState:
    state = register(NOW, NOW + 7 * NS_PER_DAY)
    held = {header_hash(h): reservation(h) for h in headers}
    return replace(state, reservations=held)


def part_arrival(header: InboxHeader, seq: int, tag: bytes = b"") -> PartArrived:
    start, end = part_bounds(header.wav_byte_length, seq)
    return PartArrived(seq, end - start + 16, sha256(b"ct/%d/" % seq + tag))


def manifest_arrival(tag: bytes = b"") -> ManifestStaged:
    return ManifestStaged(MANIFEST_CT_LEN, sha256(b"manifest/" + tag))


def stage_events(header: InboxHeader) -> list[InboxEvent]:
    events: list[InboxEvent] = [manifest_arrival()]
    events += [part_arrival(header, seq) for seq in range(header.part_count)]
    return [*events, Completed()]


def run(state: InboxState, events: list[InboxEvent], now_ns: int = NOW) -> InboxState:
    for event in events:
        result = apply(state, event, now_ns)
        assert not isinstance(result, Rejected), result
        state = result
    return state


def staged_state(header: InboxHeader | None = None, now_ns: int = NOW) -> InboxState:
    header = header or plain_header()
    return run(start_envelope(header, now_ns), stage_events(header), now_ns)


@dataclass(frozen=True)
class PickupCase:
    envelope: InboxEnvelope
    facts: HostFacts
    observed: ObservedPlaintext
    completed_ns: int
    link_roots: dict[KeyId, bytes]

    @property
    def capability(self) -> InboxCapability:
        assert self.facts.capability is not None
        return self.facts.capability


def make_pickup_case(*, with_capability: bool = True) -> PickupCase:
    header = plain_header()
    manifest = make_manifest(header)
    take = (SESSION, TAKE_INDEX)
    facts = HostFacts(
        capability=make_capability() if with_capability else None,
        known_sessions=frozenset({SESSION}),
        removed_participants=frozenset(),
        tombstoned_takes=frozenset(),
        consented=frozenset({(*take, PARTICIPANT)}),
        revocations=(),
        stored={},
    )
    observed = ObservedPlaintext(manifest.part_sha256, manifest.file_sha256)
    roots = {INBOX_KEY_ID: LINK_ROOT}
    return PickupCase(InboxEnvelope(header, manifest), facts, observed, NOW, roots)


@dataclass
class RecordingPresigner:
    calls: list[tuple[str, int, Sha256, int]] = field(default_factory=list)
    answer: PresignedPut | None = field(
        default_factory=lambda: PresignedPut("https://store.test/put", {}, NOW + 1)
    )

    def presign_part(
        self, key: str, ct_len: int, ct_sha256: Sha256, ttl_s: int
    ) -> PresignedPut | None:
        self.calls.append((key, ct_len, ct_sha256, ttl_s))
        return self.answer


@dataclass(frozen=True)
class FixedEntitlement:
    answer: EntitlementDecision

    def resolve(self, workspace_ref: WorkspaceRef) -> EntitlementDecision:
        return self.answer


class BindingCipher:
    """A layout-only suite 2 cipher: wraps and keys have suite 2's sizes but no X-Wing in them."""

    suite_id: SuiteId = SUITE_2

    def __init__(self) -> None:
        self.nonces: list[bytes] = []
        self.keys: list[bytes] = []

    @staticmethod
    def _tag(ck: bytes, nonce: bytes, aad: bytes, body: bytes) -> bytes:
        return hashlib.sha256(ck + nonce + aad + body).digest()[:16]

    def wrap(self, public_key: bytes, info: bytes, ck: bytes) -> bytes:
        return hashlib.shake_256(public_key + info + ck).digest(WRAP_LEN_2)

    def public_key(self, recipient_sk: bytes) -> bytes:
        return hashlib.shake_256(b"public/" + recipient_sk).digest(XWING_PK_LEN)

    def unwrap(self, recipient_sk: bytes, info: bytes, wrapped: bytes) -> bytes:
        raise InboxCipherError("not used")

    def seal(self, ck: bytes, nonce: bytes, context: bytes, pt: bytes) -> bytes:
        self.nonces.append(nonce)
        self.keys.append(ck)
        return pt + self._tag(ck, nonce, context, pt)

    def open(self, ck: bytes, nonce: bytes, context: bytes, ct: bytes) -> bytes:
        body, tag = ct[:-16], ct[-16:]
        if tag != self._tag(ck, nonce, context, body):
            raise InboxCipherError("ciphertext did not open")
        return body
