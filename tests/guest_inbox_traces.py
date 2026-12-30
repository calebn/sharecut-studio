"""Scenarios the engine runs to make ``broker_traces.json``."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Any, cast

from tests import guest_inbox_fixtures as fx

from podcast_mcp.engines import guest_inbox as inbox
from podcast_mcp.engines import guest_inbox_capability as capability
from podcast_mcp.engines import guest_inbox_wire as wire
from podcast_mcp.engines.guest_inbox_ports import EntitlementReason, EntitlementUnavailable

NS_PER_MS = 1_000_000
NOW_MS = fx.NOW // NS_PER_MS
DAY_MS = capability.NS_PER_DAY // NS_PER_MS


def compact(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def document(sections: dict[str, object]) -> str:
    lines = []
    for key, value in sections.items():
        if isinstance(value, list) and value:
            body = ",\n".join(f"    {compact(row)}" for row in value)
            lines.append(f"  {compact(key)}: [\n{body}\n  ]")
        else:
            lines.append(f"  {compact(key)}: {compact(value)}")
    return "{\n" + ",\n".join(lines) + "\n}\n"


def _state_json(state: inbox.InboxState) -> dict[str, object]:
    if isinstance(state, inbox.Uploading):
        return {
            "kind": "uploading",
            "parts": sorted(state.parts),
            "manifestStaged": state.manifest is not None,
        }
    if isinstance(state, inbox.Saved):
        return {"kind": "saved", "savedMac": state.saved_mac.hex()}
    if isinstance(state, inbox.Closed):
        return {"kind": "closed", "cause": state.cause, "detail": state.detail}
    if isinstance(state, inbox.NeedsReview):
        return {"kind": "needs_review", "reason": state.reason}
    kinds: dict[type, str] = {
        inbox.Staged: "staged",
        inbox.PickedUp: "picked_up",
    }
    return {"kind": kinds[type(state)]}


def _event(spec: dict[str, Any]) -> inbox.InboxEvent:
    kind = spec["type"]
    builders: dict[str, Callable[[], inbox.InboxEvent]] = {
        "part_arrived": lambda: inbox.PartArrived(
            spec["seq"], spec["ct_len"], wire.Sha256(bytes.fromhex(spec["ct_sha256"]))
        ),
        "manifest_staged": lambda: inbox.ManifestStaged(
            spec["ct_len"], wire.Sha256(bytes.fromhex(spec["ct_sha256"]))
        ),
        "completed": inbox.Completed,
        "tick": inbox.Tick,
        "presign_conflicted": inbox.PresignConflicted,
        "host_fetched": inbox.HostFetched,
        "host_landed": lambda: inbox.HostLanded(bytes.fromhex(spec["saved_mac"])),
        "host_needs_review": lambda: inbox.HostNeedsReview(spec["reason"]),
        "host_refused": lambda: inbox.HostRefused(spec["kind"]),
        "guest_withdrew": inbox.GuestWithdrew,
        "key_retired": lambda: inbox.KeyRetired(wire.KeyId(bytes.fromhex(spec["key_id"]))),
        "revoked": lambda: inbox.Revoked(_revocation(spec)),
    }
    return builders[kind]()


def _revocation(spec: dict[str, Any]) -> capability.Revocation:
    refs = spec["take_refs"]
    return capability.Revocation(
        spec["kind"],
        spec["at_ms"] * NS_PER_MS,
        spec["seq"],
        None if refs is None else frozenset(wire.TakeRef(bytes.fromhex(r)) for r in refs),
    )


def _capability_json(cap: capability.InboxCapability) -> dict[str, object]:
    return {
        "capability_id": cap.capability_id.hex(),
        "workspace_ref": cap.workspace_ref,
        "take_refs": sorted(ref.hex() for ref in cap.take_refs),
        "max_segments_per_take": cap.max_segments_per_take,
        "max_bytes": cap.max_bytes,
        "inbox_key_id": cap.inbox_key_id.hex(),
        "recovery_key_id": cap.recovery_key_id.hex(),
        "suite_id": int(cap.suite_id),
    }


class _Trace:
    """Runs one scripted broker conversation through the engine and records each answer."""

    def __init__(
        self,
        name: str,
        headers: Sequence[wire.InboxHeader],
        cap: capability.InboxCapability | None = None,
    ) -> None:
        self.name = name
        self.headers = list(headers)
        self.cap = cap or fx.make_capability()
        self.cap_state = capability.register(fx.NOW, fx.NOW + 7 * capability.NS_PER_DAY)
        self.states: dict[int, inbox.InboxState] = {}
        self.steps: list[dict[str, Any]] = []

    def json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "capability": _capability_json(self.cap),
            "registered_at_ms": NOW_MS,
            "not_after_ms": NOW_MS + 7 * DAY_MS,
            "headers": [wire.encode_header(h).hex() for h in self.headers],
            "steps": self.steps,
        }

    def _record(self, step: dict[str, Any], expect: dict[str, Any]) -> None:
        self.steps.append({**step, "expect": expect})

    def intent(
        self, header: int = 0, day: float = 0, reason: str = "ok", capacity: Any = 10**12
    ) -> None:
        at_ms = NOW_MS + int(day * DAY_MS)
        now = at_ms * NS_PER_MS
        entitlement = (
            None if reason == "unavailable" else {"reason": reason, "capacity_bytes": capacity}
        )
        port = _Entitlement(reason, capacity)
        answer = inbox.request_intent(port, self.cap, self.cap_state, self.headers[header], now)
        if isinstance(answer, capability.IntentGrant):
            self.cap_state = answer.cap_state
            self.states.setdefault(header, inbox.start_envelope(self.headers[header], now))
            expect: dict[str, Any] = {
                "reservation": answer.reservation,
                "part_count": answer.part_count,
            }
        else:
            expect = {"refused": answer.reason, "kind": answer.kind}
        self._record(
            {"op": "intent", "header": header, "at_ms": at_ms, "entitlement": entitlement}, expect
        )

    def presign(
        self,
        header: int = 0,
        seq: int | None = 0,
        day: float = 0,
        tag: bytes = b"",
        ct_len: int | None = None,
    ) -> None:
        at_ms = NOW_MS + int(day * DAY_MS)
        h = self.headers[header]
        if seq is None:
            arrival: Any = fx.manifest_arrival(tag)
            target: inbox.PartTarget | inbox.ManifestTarget = inbox.ManifestTarget()
            spec: dict[str, object] = {"kind": "manifest"}
        else:
            arrival = fx.part_arrival(h, seq if 0 <= seq < h.part_count else 0, tag)
            target = inbox.PartTarget(seq)
            spec = {"kind": "part", "seq": seq}
        length = arrival.ct_len if ct_len is None else ct_len
        grant = inbox.decide_presign(
            fx.decision(),
            self.cap,
            self.cap_state,
            self.states[header],
            target,
            length,
            arrival.ct_sha256,
            at_ms * NS_PER_MS,
        )
        expect = (
            {"refused": grant.reason, "kind": grant.kind}
            if isinstance(grant, capability.Refused)
            else {"key": grant.key, "ttl_s": grant.ttl_s}
        )
        self._record(
            {
                "op": "presign",
                "header": header,
                "at_ms": at_ms,
                "target": spec,
                "ct_len": length,
                "ct_sha256": arrival.ct_sha256.hex(),
            },
            expect,
        )

    def event(self, spec: dict[str, Any], header: int = 0, day: float = 0) -> None:
        at_ms = NOW_MS + int(day * DAY_MS)
        result = inbox.apply(self.states[header], _event(spec), at_ms * NS_PER_MS)
        if isinstance(result, inbox.Rejected):
            expect: dict[str, Any] = {
                "rejected": result.reason,
                "state": _state_json(self.states[header]),
            }
        else:
            self.states[header] = result
            expect = {"state": _state_json(result)}
        self._record({"op": "event", "header": header, "at_ms": at_ms, "event": spec}, expect)

    def complete(self, header: int = 0, day: float = 0) -> None:
        at_ms = NOW_MS + int(day * DAY_MS)
        result = inbox.request_complete(self.cap_state, self.states[header], at_ms * NS_PER_MS)
        assert not isinstance(result, inbox.Rejected)
        self.states[header] = result
        self._record(
            {"op": "complete", "header": header, "at_ms": at_ms}, {"state": _state_json(result)}
        )

    def status(self, header: int = 0, day: float = 0) -> None:
        at_ms = NOW_MS + int(day * DAY_MS)
        state = inbox.settle(self.cap_state, self.states[header], at_ms * NS_PER_MS)
        self.states[header] = state
        self._record(
            {"op": "status", "header": header, "at_ms": at_ms}, {"state": _state_json(state)}
        )

    def part(self, seq: int, header: int = 0, day: float = 0, tag: bytes = b"") -> None:
        arrival = fx.part_arrival(self.headers[header], seq, tag)
        self.event(
            {
                "type": "part_arrived",
                "seq": seq,
                "ct_len": arrival.ct_len,
                "ct_sha256": arrival.ct_sha256.hex(),
            },
            header,
            day,
        )

    def manifest(self, header: int = 0, tag: bytes = b"") -> None:
        arrival = fx.manifest_arrival(tag)
        self.event(
            {
                "type": "manifest_staged",
                "ct_len": arrival.ct_len,
                "ct_sha256": arrival.ct_sha256.hex(),
            },
            header,
        )

    def stage(self, header: int = 0, day: float = 0) -> None:
        for seq in range(self.headers[header].part_count):
            self.part(seq, header, day)
        self.manifest(header)
        self.event({"type": "completed"}, header, day)

    def landed(self, header: int = 0, day: float = 0, good: bool = True) -> None:
        mac = fx.saved_mac(self.headers[header]) if good else b"\x00" * 32
        self.event({"type": "host_landed", "saved_mac": mac.hex()}, header, day)

    def revoke(
        self,
        kind: str,
        day: float = 0,
        seq: int = 1,
        take_refs: list[str] | None = None,
    ) -> dict[str, Any]:
        spec = {
            "kind": kind,
            "at_ms": NOW_MS + int(day * DAY_MS),
            "seq": seq,
            "take_refs": take_refs,
        }
        self.cap_state = capability.add_revocation(self.cap_state, _revocation(spec))
        self._record({"op": "revoke", "revocation": spec}, {})
        return spec

    def revoked_event(self, spec: dict[str, Any], header: int = 0, day: float = 0) -> None:
        self.event({"type": "revoked", **spec}, header, day)

    def close_attempt(self, header: int = 0) -> None:
        digest = wire.header_hash(self.headers[header])
        self.cap_state = capability.close_attempt(self.cap_state, digest)
        self._record({"op": "close_attempt", "header": header}, {})

    def release(self, header: int = 0) -> None:
        digest = wire.header_hash(self.headers[header])
        self.cap_state = capability.release(self.cap_state, digest)
        self._record({"op": "release", "header": header}, {})

    def renew(self, day: float, until_day: float) -> None:
        at_ms = NOW_MS + int(day * DAY_MS)
        until_ms = NOW_MS + int(until_day * DAY_MS)
        self.cap_state = capability.renew(self.cap_state, at_ms * NS_PER_MS, until_ms * NS_PER_MS)
        self._record(
            {"op": "renew", "at_ms": at_ms, "not_after_ms": until_ms},
            {"not_after_ms": self.cap_state.not_after_ns // NS_PER_MS},
        )


class _Entitlement:
    def __init__(self, reason: str, capacity: int) -> None:
        self._reason, self._capacity = reason, capacity

    def resolve(self, workspace_ref: wire.WorkspaceRef) -> Any:
        if self._reason == "unavailable":
            raise EntitlementUnavailable("unavailable")
        return fx.decision(cast(EntitlementReason, self._reason), self._capacity)


def _traces() -> list[_Trace]:
    h = fx.plain_header()
    other = fx.plain_header(wraps=b"\x09")
    traces: list[_Trace] = []

    def trace(name: str, *headers: wire.InboxHeader, **kwargs: Any) -> _Trace:
        made = _Trace(name, headers or (h,), **kwargs)
        traces.append(made)
        return made

    t = trace("happy path")
    t.intent()
    t.intent()
    t.presign(seq=0)
    t.part(0)
    t.part(0)
    t.event({"type": "completed"})
    t.presign(seq=None)
    t.stage()
    t.presign(seq=0)
    t.event({"type": "host_fetched"})
    t.event({"type": "host_needs_review", "reason": "no_key"})
    t.landed()
    t.event({"type": "tick"}, day=99)

    t = trace("direct landing proves an unfinished upload")
    t.intent()
    t.part(0)
    t.landed()

    t = trace("bad proof")
    t.intent()
    t.landed(good=False)
    t.stage()
    t.landed(good=False)
    t.landed()

    t = trace("day three abandonment")
    t.intent()
    t.part(0)
    t.part(0, day=2.9)
    t.event({"type": "tick"}, day=2.9)
    t.event({"type": "tick"}, day=3)
    t.presign(seq=1, day=3)
    t.close_attempt()
    t.intent(day=3)
    t.landed(day=3)

    t = trace("staged envelope expires")
    t.intent()
    t.stage()
    t.event({"type": "tick"}, day=13.9)
    t.event({"type": "tick"}, day=14)

    t = trace("part conflict", h, other)
    t.intent()
    t.part(0)
    t.presign(seq=0, tag=b"other")
    t.event({"type": "presign_conflicted"})
    t.close_attempt()
    t.intent()
    t.intent(header=1)
    t.part(1, header=1)
    t.part(1, header=1, tag=b"other")

    t = trace("manifest conflict and bad parts")
    t.intent()
    t.manifest()
    t.manifest(tag=b"other")
    t.presign(seq=None, tag=b"other")
    t.presign(seq=5)
    t.presign(seq=0, ct_len=17)
    t.presign(seq=None, ct_len=17)
    t.event({"type": "part_arrived", "seq": 9, "ct_len": 17, "ct_sha256": "00" * 32})
    t.event({"type": "completed"})

    t = trace("link revoked after completion")
    t.intent()
    t.stage()
    late = t.revoke("link", day=1)
    t.revoked_event(late, day=1)
    t.intent(day=1)

    t = trace("link revoked while uploading")
    t.intent()
    t.part(0)
    spec = t.revoke("link")
    t.revoked_event(spec)
    t.presign(seq=1)

    for kind in ("removed", "consent", "tombstone", "guest_withdrew", "key_retired"):
        t = trace(f"revocation {kind}")
        t.intent()
        t.stage()
        spec = t.revoke(kind)
        t.revoked_event(spec)
        t.intent()

    def upload(t: _Trace, header: int = 0) -> None:
        for seq in range(h.part_count):
            t.part(seq, header)
        t.manifest(header)

    t = trace("removal takes effect at its date")
    t.intent()
    t.stage()
    removal = t.revoke("removed", day=1)
    t.revoked_event(removal)
    t.intent()
    t.revoked_event(removal, day=2)
    t.event({"type": "host_fetched"}, day=2)
    t.event({"type": "host_needs_review", "reason": "land_failed"}, day=2)
    t.revoked_event(removal, day=2)
    t.intent(day=1)

    t = trace("upload finished before a removal takes effect", h, other)
    t.intent()
    t.part(0)
    removal = t.revoke("removed", day=1)
    t.revoked_event(removal)
    t.intent(day=0.5)
    t.presign(seq=1, day=0.5)
    upload(t)
    t.complete(day=0.5)
    t.revoked_event(removal, day=1)
    t.intent(header=1, day=0.5)
    t.presign(seq=0, day=1)

    t = trace("upload not finished when a removal takes effect", h, other)
    t.intent()
    t.intent(header=1)
    removal = t.revoke("removed", day=1)
    upload(t)
    t.presign(seq=0, day=1)
    t.intent(day=1)
    t.complete(day=1)
    upload(t, header=1)
    t.revoked_event(removal, header=1, day=1)

    t = trace("removal told after its date closes what finished later")
    t.intent()
    upload(t)
    t.complete(day=2)
    removal = t.revoke("removed", day=1)
    t.revoked_event(removal, day=2)

    t = trace("link revocation holds before a removal takes effect")
    t.intent()
    t.revoke("removed", day=1)
    t.revoke("link", seq=2)
    t.intent(day=0.5)
    t.intent(day=1)

    for kind in ("link", "consent", "tombstone", "guest_withdrew", "key_retired"):
        t = trace(f"{kind} dated ahead acts at once", h, other)
        t.intent()
        t.intent(header=1)
        t.part(0)
        t.part(0, header=1)
        upload(t, header=1)
        t.complete(header=1)
        ahead = t.revoke(kind, day=1)
        t.intent()
        t.presign(seq=1)
        t.revoked_event(ahead)
        t.revoked_event(ahead, header=1)

    t = trace("consent withdrawn before a removal takes effect")
    t.revoke("removed", day=1)
    t.revoke("consent", day=0.5, seq=2)
    t.intent(day=0.5)
    t.intent(day=1)

    t = trace("removal takes effect before a later consent withdrawal")
    t.revoke("removed", day=0.5)
    t.revoke("consent", day=1, seq=2)
    t.intent(day=1)

    t = trace("removal in effect closes an unfinished upload when asked")
    t.intent()
    t.part(0)
    t.revoke("removed", day=1)
    t.status(day=0.5)
    t.part(1, day=1)
    t.status(day=1)
    t.presign(seq=0, day=1)
    t.complete(day=1)

    t = trace("removal in effect leaves a staged upload staged when asked")
    t.intent()
    upload(t)
    t.complete()
    t.revoke("removed", day=1)
    t.status(day=2)

    t = trace("upload abandoned before anyone asks after a removal")
    t.intent()
    t.part(0)
    t.revoke("removed", day=1)
    t.status(day=4)

    t = trace("unknown revocation kind")
    t.intent()
    upload(t)
    unknown = t.revoke("new_kind")
    t.revoked_event(unknown)
    t.intent()
    t.complete()
    t.revoke("link", day=1, seq=2)
    t.intent()
    t.complete()

    for kind in ("link", "consent", "tombstone", "removed"):
        t = trace(f"a {kind} dated later, mid upload and after completion", h, other)
        t.intent()
        t.intent(header=1)
        upload(t)
        t.complete()
        t.revoke(kind, day=1)
        t.status()
        t.status(header=1)

    t = trace("revocation for another take")
    t.intent()
    spec = t.revoke("tombstone", take_refs=[fx.OTHER_TAKE_REF.hex()])
    t.revoked_event(spec)
    t.intent()

    t = trace("host answers")
    t.intent()
    t.stage()
    t.event({"type": "host_refused", "kind": "made_up"})
    t.event({"type": "host_needs_review", "reason": "refetch"})
    t.event({"type": "host_refused", "kind": "bad_digest"})
    t.landed()

    t = trace("guest withdrew and key retired events")
    t.intent()
    t.event({"type": "key_retired", "key_id": "00" * 8})
    t.event({"type": "guest_withdrew"})

    t = trace("key retired event")
    t.intent()
    t.event({"type": "key_retired", "key_id": h.inbox_key_id.hex()})

    t = trace("entitlement refusals")
    t.intent(reason="not_paid")
    t.intent(reason="over_quota")
    t.intent(reason="unavailable")
    t.intent(capacity=10)
    t.intent(capacity=None)
    t.intent(capacity=10**9 + 0.5)
    t.intent()

    t = trace("over budget", h, cap=fx.make_capability(max_bytes=10))
    t.intent()

    t = trace(
        "scope",
        fx.plain_header(segment_index=9),
        fx.plain_header(take_ref=fx.OTHER_TAKE_REF),
        replace(h, inbox_key_id=wire.KeyId(b"\x00" * 8)),
    )
    for index in range(3):
        t.intent(header=index)

    t = trace("expired link and renewal")
    t.intent(day=8)
    t.renew(day=8, until_day=30)
    t.intent(day=8)

    t = trace("released reservation")
    t.intent()
    t.release()
    t.presign(seq=0)
    return traces


def traces_fixture() -> str:
    return document({"traces": [t.json() for t in _traces()]})
