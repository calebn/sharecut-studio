"""What Studio asks of the guest inbox broker: the ACC-06 host contract (#5268). Types only."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

from podcast_mcp.engines.guest_inbox import (
    CloseCause,
    HostFetched,
    HostLanded,
    HostNeedsReview,
    HostRefused,
    NeedsReviewReason,
    PartStaged,
    Rejected,
)
from podcast_mcp.engines.guest_inbox_capability import InboxCapability, Revocation
from podcast_mcp.engines.guest_inbox_wire import CapabilityId, EnvelopeId, KeyId, Sha256
from podcast_mcp.util.coded_error import CodedError


class BrokerError(CodedError, RuntimeError):
    """A broker call that did not answer. It never becomes an envelope event."""

    code = "inbox_broker_failed"


class BrokerUnavailable(BrokerError):
    """Network, timeout, 5xx, 429 or an undecodable reply."""

    code = "inbox_broker_unavailable"


class BrokerDenied(BrokerError):
    code = "inbox_broker_denied"


class ObjectGone(BrokerError):
    code = "inbox_object_gone"


class CapabilityConflict(BrokerError):
    """The capability id is taken with another scope or by another workspace, or its inbox key is
    retired."""

    code = "inbox_capability_conflict"


class NotEntitled(BrokerDenied):
    """The workspace may not register a capability."""

    code = "inbox_not_entitled"


HostRevocationKind = Literal["link", "removed", "consent", "tombstone"]
"""The revocations a host may state; the broker records the others itself."""


@dataclass(frozen=True)
class AttemptRef:
    capability_id: CapabilityId
    envelope_id: EnvelopeId
    header_hash: Sha256


@dataclass(frozen=True)
class UploadingView:
    pass


@dataclass(frozen=True)
class StagedView:
    completed_ns: int
    expires_ns: int


@dataclass(frozen=True)
class PickedUpView:
    completed_ns: int
    expires_ns: int


@dataclass(frozen=True)
class NeedsReviewView:
    completed_ns: int
    expires_ns: int
    reason: NeedsReviewReason


@dataclass(frozen=True)
class SavedView:
    pass


@dataclass(frozen=True)
class ClosedView:
    cause: CloseCause
    detail: str | None = None


ListedStateView = UploadingView | StagedView | PickedUpView | NeedsReviewView | ClosedView
InboxStateView = ListedStateView | SavedView


@dataclass(frozen=True)
class ListedAttempt:
    ref: AttemptRef
    header: bytes = field(repr=False)
    """The raw 2452 bytes; Studio parses and hashes them itself."""
    state: ListedStateView
    objects: Mapping[str, PartStaged]
    """The broker's stored length and digest of each object, never a guest's claim."""


@dataclass(frozen=True)
class Page:
    attempts: tuple[ListedAttempt, ...]
    next_cursor: str | None


HostEvent = HostFetched | HostNeedsReview | HostRefused | HostLanded


class HostCredentials(Protocol):
    """The host's own credential for one request. Safe to call from several threads."""

    def __call__(self, method: str, url: str) -> Mapping[str, str]:
        """The headers for one ``method`` request to ``url``, which has no query, as DPoP's ``htu`` wants."""
        ...


class HostBroker(Protocol):
    def list_attempts(self, cursor: str | None = None) -> Page:
        """Every attempt that is not Saved, as it is after ``Tick``."""
        ...

    def fetch(self, ref: AttemptRef, name: str, max_bytes: int) -> bytes:
        """One object. Safe to call from several threads."""
        ...

    def report(self, ref: AttemptRef, event: HostEvent) -> InboxStateView | Rejected:
        """Idempotent by ``(ref, event)``; answers the resulting state."""
        ...


class HostCapabilities(Protocol):
    """The host's links at the broker. Every call may be repeated."""

    def register(self, cap: InboxCapability, token_hash: Sha256, not_after_ns: int) -> int:
        """Registers or renews the same scope; the stored expiry. The workspace is the
        credential's, never ``cap.workspace_ref``."""
        ...

    def renew(self, capability_id: CapabilityId, not_after_ns: int) -> int:
        """The stored expiry, which never moves earlier."""
        ...

    def revoke(self, capability_id: CapabilityId, revocations: Sequence[Revocation]) -> None:
        """Records facts of a ``HostRevocationKind``; nothing removes one. Every kind acts on
        receipt whatever its ``at_ns``, except ``removed``, which waits for it."""
        ...

    def retire_key(self, key: KeyId) -> None:
        """Closes every live upload whose inbox key is ``key``, which deletes its staged audio.
        The broker refuses a recovery key."""
        ...
