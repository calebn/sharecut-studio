"""Ports the guest inbox engine calls through; shells and later slices supply them (#5268)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol

from podcast_mcp.engines.guest_inbox_wire import Sha256, SuiteId, WorkspaceRef
from podcast_mcp.util.coded_error import CodedValueError

EntitlementReason = Literal[
    "ok", "not_paid", "disabled", "ineligible", "over_quota", "lease_expired", "unknown"
]


class InboxCipherError(CodedValueError):
    code = "inbox_cipher_failed"


class EntitlementUnavailable(CodedValueError):
    code = "inbox_entitlement_unavailable"


@dataclass(frozen=True)
class EntitlementDecision:
    reason: EntitlementReason
    capacity_bytes: int

    @property
    def allowed(self) -> bool:
        return self.reason == "ok"


class HostInboxEntitlement(Protocol):
    def resolve(self, workspace_ref: WorkspaceRef) -> EntitlementDecision: ...


class DenyAllEntitlement:
    def resolve(self, workspace_ref: WorkspaceRef) -> EntitlementDecision:
        return EntitlementDecision(reason="unknown", capacity_bytes=0)


@dataclass(frozen=True)
class PresignedPut:
    url: str
    headers: Mapping[str, str]
    expires_ns: int


class InboxPresigner(Protocol):
    def presign_part(
        self, key: str, ct_len: int, ct_sha256: Sha256, ttl_s: int
    ) -> PresignedPut | None: ...


class InboxCipher(Protocol):
    suite_id: SuiteId

    def public_key(self, recipient_sk: bytes) -> bytes:
        """The public key of a recipient secret of this suite: X25519 for suite 1, X-Wing (from
        its 32-byte seed) for suite 2. `unwrap_content_key` checks it against the header."""
        ...

    def wrap(self, public_key: bytes, info: bytes, ck: bytes) -> bytes: ...

    def unwrap(self, recipient_sk: bytes, info: bytes, wrapped: bytes) -> bytes: ...

    def seal(self, ck: bytes, nonce: bytes, context: bytes, pt: bytes) -> bytes: ...

    def open(self, ck: bytes, nonce: bytes, context: bytes, ct: bytes) -> bytes: ...
