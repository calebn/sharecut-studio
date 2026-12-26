"""An in-memory broker over the engine's state machine, with a fake clock and fault hooks."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from tests import guest_inbox_fixtures as fx

from podcast_mcp.engines import guest_inbox as inbox
from podcast_mcp.engines import guest_inbox_capability as capability
from podcast_mcp.engines.guest_inbox_host_port import (
    AttemptRef,
    ClosedView,
    HostEvent,
    InboxStateView,
    ListedAttempt,
    ListedStateView,
    NeedsReviewView,
    ObjectGone,
    Page,
    PickedUpView,
    SavedView,
    StagedView,
    UploadingView,
)
from podcast_mcp.engines.guest_inbox_wire import (
    MANIFEST_OBJECT,
    CapabilityId,
    encode_header,
    header_hash,
    parse_header,
    part_object_name,
    sha256,
)

Fault = Callable[[str, "AttemptRef | None", "object | None"], None]


def view_of(state: inbox.InboxState) -> InboxStateView:
    if isinstance(state, inbox.Uploading):
        return UploadingView()
    if isinstance(state, inbox.Staged):
        return StagedView(state.completed_ns, state.expires_ns)
    if isinstance(state, inbox.PickedUp):
        return PickedUpView(state.completed_ns, state.expires_ns)
    if isinstance(state, inbox.NeedsReview):
        return NeedsReviewView(state.completed_ns, state.expires_ns, state.reason)
    if isinstance(state, inbox.Saved):
        return SavedView()
    return ClosedView(state.cause, state.detail)


@dataclass
class _Attempt:
    header: bytes
    state: inbox.InboxState
    created: int
    """The listing's cursor: an immutable creation order, never an offset."""
    objects: dict[str, bytes] = field(default_factory=dict)
    digests: dict[str, inbox.PartStaged] = field(default_factory=dict)


class FakeBroker:
    """``before`` runs ahead of every host call and ``after`` once it has taken effect."""

    def __init__(self, *, page_size: int = 2) -> None:
        self.now_ns = fx.NOW
        self.page_size = page_size
        self.attempts: dict[AttemptRef, _Attempt] = {}
        self.capabilities: dict[CapabilityId, capability.CapabilityState] = {}
        self.fetched: list[tuple[AttemptRef, str]] = []
        self.reports: list[tuple[AttemptRef, HostEvent]] = []
        self.before: Fault | None = None
        self.after: Fault | None = None
        self._lock = threading.RLock()
        self._created = 0

    def start(self, header: bytes) -> AttemptRef:
        parsed = parse_header(header)
        ref = AttemptRef(parsed.capability_id, parsed.envelope_id, header_hash(parsed))
        known = self.attempts.get(ref)
        self._created += known is None
        order = known.created if known else self._created
        self.attempts[ref] = _Attempt(header, inbox.start_envelope(parsed, self.now_ns), order)
        return ref

    def put(self, ref: AttemptRef, name: str, data: bytes) -> None:
        attempt = self.attempts[ref]
        digest = inbox.PartStaged(len(data), sha256(data))
        event: inbox.InboxEvent = (
            inbox.ManifestStaged(digest.ct_len, digest.ct_sha256)
            if name == MANIFEST_OBJECT
            else inbox.PartArrived(int(name[1:6]), digest.ct_len, digest.ct_sha256)
        )
        attempt.objects[name] = data
        attempt.digests[name] = digest
        self.apply(ref, event)

    def stage(self, header: Any, manifest: bytes, parts: list[bytes]) -> AttemptRef:
        ref = self.start(encode_header(header))
        self.put(ref, MANIFEST_OBJECT, manifest)
        for seq, data in enumerate(parts):
            self.put(ref, part_object_name(seq), data)
        self.complete(ref)
        return ref

    def register_revocation(
        self, capability_id: CapabilityId, revocation: capability.Revocation
    ) -> None:
        self.capabilities[capability_id] = capability.add_revocation(
            self._capability(capability_id), revocation
        )

    def revoke(self, capability_id: CapabilityId, revocation: capability.Revocation) -> None:
        self.register_revocation(capability_id, revocation)
        for ref in [ref for ref in self.attempts if ref.capability_id == capability_id]:
            self.apply(ref, inbox.Revoked(revocation))

    def complete(self, ref: AttemptRef) -> InboxStateView | inbox.Rejected:
        cap_state = self._capability(ref.capability_id)
        result = inbox.request_complete(cap_state, self.attempts[ref].state, self.now_ns)
        return self._keep(ref, result)

    def _capability(self, capability_id: CapabilityId) -> capability.CapabilityState:
        return self.capabilities.get(capability_id, capability.CapabilityState((), 0, {}))

    def apply(self, ref: AttemptRef, event: inbox.InboxEvent) -> InboxStateView | inbox.Rejected:
        return self._keep(ref, inbox.apply(self.attempts[ref].state, event, self.now_ns))

    def _keep(
        self, ref: AttemptRef, result: inbox.InboxState | inbox.Rejected
    ) -> InboxStateView | inbox.Rejected:
        attempt = self.attempts[ref]
        if isinstance(result, inbox.Rejected):
            return result
        attempt.state = result
        if isinstance(result, inbox.Saved | inbox.Closed):
            self.capabilities[ref.capability_id] = capability.close_attempt(
                self._capability(ref.capability_id), ref.header_hash
            )
        if inbox.may_delete_remote(result):
            attempt.objects.clear()
        return view_of(result)

    def state(self, ref: AttemptRef) -> inbox.InboxState:
        """What ``status``, the host's list and every other answer show."""
        cap_state = self._capability(ref.capability_id)
        self._keep(ref, inbox.settle(cap_state, self.attempts[ref].state, self.now_ns))
        return self.attempts[ref].state

    def list_attempts(self, cursor: str | None = None) -> Page:
        self._hook(self.before, "list", None, cursor)
        after = int(cursor or 0)
        with self._lock:
            listed: list[tuple[int, ListedAttempt]] = []
            for ref, attempt in sorted(self.attempts.items(), key=lambda item: item[1].created):
                if attempt.created <= after:
                    continue
                view = view_of(self.state(ref))
                if isinstance(view, SavedView):
                    continue
                item = ListedAttempt(ref, attempt.header, view, dict(attempt.digests))
                listed.append((attempt.created, item))
        shown = listed[: self.page_size]
        more = len(listed) > len(shown)
        page = Page(tuple(item for _, item in shown), str(shown[-1][0]) if more else None)
        self._hook(self.after, "list", None, cursor)
        return page

    def fetch(self, ref: AttemptRef, name: str, max_bytes: int) -> bytes:
        self._hook(self.before, "fetch", ref, name)
        with self._lock:
            data = self.attempts[ref].objects.get(name)
            if data is None:
                raise ObjectGone(f"no object {name}")
            self.fetched.append((ref, name))
        self._hook(self.after, "fetch", ref, name)
        return data[: max_bytes + 1]

    def report(self, ref: AttemptRef, event: HostEvent) -> InboxStateView | inbox.Rejected:
        self._hook(self.before, "report", ref, event)
        with self._lock:
            answer: ListedStateView | SavedView | inbox.Rejected = self.apply(ref, event)
            self.reports.append((ref, event))
        self._hook(self.after, "report", ref, event)
        return answer

    def _hook(
        self, hook: Fault | None, call: str, ref: AttemptRef | None, detail: object | None
    ) -> None:
        if hook is not None:
            hook(call, ref, detail)
