#!/usr/bin/env python3
"""Write the guest inbox fixtures the Python and TypeScript suites share (#5268).

Usage:
  python3 scripts/export_guest_inbox_fixtures.py          # rewrite tests/fixtures/guest_inbox
  python3 scripts/export_guest_inbox_fixtures.py --check  # fail when a file is stale

The HPKE wraps in `suite1_vector.json` use a random ephemeral key, so the committed header is read
back and kept; every other value is recomputed from the golden inputs.
"""

from __future__ import annotations

import argparse
import json
import struct
import sys
from collections.abc import Callable, Sequence
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any, cast, get_args

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests import guest_inbox_fixtures as fx
from tests.guest_inbox_reference_cipher import (
    ReferenceCipher,
    golden_envelope_id,
    golden_inputs,
    golden_saved_commit,
    signed_golden_manifest,
)

from podcast_mcp.engines import guest_inbox as inbox
from podcast_mcp.engines import guest_inbox_capability as capability
from podcast_mcp.engines import guest_inbox_receipt as receipt
from podcast_mcp.engines import guest_inbox_seal as seal
from podcast_mcp.engines import guest_inbox_wire as wire
from podcast_mcp.engines.guest_inbox_ports import EntitlementReason, EntitlementUnavailable
from podcast_mcp.util.coded_error import CodedValueError

OUT = ROOT / "tests" / "fixtures" / "guest_inbox"
VECTOR_NAME = "suite1_vector.json"
NS_PER_MS = 1_000_000
NOW_MS = fx.NOW // NS_PER_MS
DAY_MS = capability.NS_PER_DAY // NS_PER_MS
PCM_SEED = "sharecut-guest-inbox-golden/pcm"
COPIES: tuple[inbox.LocalCopy, ...] = ("present", "absent", "unknown")


def _compact(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _document(sections: dict[str, object]) -> str:
    lines = []
    for key, value in sections.items():
        if isinstance(value, list) and value:
            body = ",\n".join(f"    {_compact(row)}" for row in value)
            lines.append(f"  {_compact(key)}: [\n{body}\n  ]")
        else:
            lines.append(f"  {_compact(key)}: {_compact(value)}")
    return "{\n" + ",\n".join(lines) + "\n}\n"


def vector_fixture(committed: dict[str, Any]) -> str:
    cipher = ReferenceCipher()
    g = golden_inputs()
    header = wire.parse_header(bytes.fromhex(committed["header_hex"]))
    blank = b"\x00" * wire.WRAP_LEN
    expected_core = wire.InboxHeader(
        envelope_id=wire.EnvelopeId(golden_envelope_id(g)),
        capability_id=g.capability_id,
        take_ref=g.take_ref,
        segment_index=g.segment_index,
        wav_byte_length=len(g.wav),
        inbox_key_id=wire.key_id(g.inbox_pk),
        recovery_key_id=wire.key_id(g.recovery_pk),
        saved_commit=wire.Sha256(golden_saved_commit(g)),
        wrap_inbox=blank,
        wrap_recovery=blank,
    )
    if wire.encode_header_core(header) != wire.encode_header_core(expected_core):
        raise ValueError("the committed vector header no longer matches the golden inputs")
    manifest = signed_golden_manifest(g, header)
    digests = manifest.part_sha256
    sealed = [
        seal.seal_part(cipher, g.ck, header, i, part, digests) for i, part in enumerate(g.pcm_parts)
    ]
    envelope_id = header.envelope_id
    saved = wire.saved_mac_for(g.link_secret, envelope_id, manifest.file_sha256)
    inputs = {
        "recovery_seed_hex": g.recovery_seed.hex(),
        "link_secret_hex": g.link_secret.hex(),
        "inbox_sk_hex": g.inbox_sk.hex(),
        "inbox_pk_hex": g.inbox_pk.hex(),
        "recovery_sk_hex": g.recovery_sk.hex(),
        "recovery_pk_hex": g.recovery_pk.hex(),
        "ck_hex": g.ck.hex(),
        "capability_id_hex": g.capability_id.hex(),
        "take_ref_hex": g.take_ref.hex(),
        "cap_token_hex": wire.cap_token_for(g.link_secret).hex(),
        "segment_index": g.segment_index,
        "wav_byte_length": len(g.wav),
        "pcm": {"xof": "shake256", "seed": PCM_SEED, "length": len(g.wav) - wire.WAV_HEADER_LEN},
        "manifest": {
            "kind": manifest.kind,
            "take_index": manifest.take_index,
            "join_offset_ms": manifest.join_offset_ms,
            "session_id": manifest.session_id,
            "participant_id": manifest.participant_id,
            "input_device": manifest.input_device,
            "clipping": manifest.clipping,
            "clipping_truncated": manifest.clipping_truncated,
            "part_sha256_hex": [d.hex() for d in digests],
        },
    }
    out = {
        "suite_id": int(header.suite_id),
        "header_hex": wire.encode_header(header).hex(),
        "wrap_info_hex": wire.wrap_info(header).hex(),
        "envelope_id_hex": envelope_id.hex(),
        "origin_mac_hex": manifest.origin_mac.hex(),
        "saved_mac_hex": saved.hex(),
        "file_sha256_hex": manifest.file_sha256.hex(),
        "part_ciphertext_sha256_hex": [wire.sha256(c).hex() for c in sealed],
        "part_ciphertext_lengths": [len(c) for c in sealed],
        "manifest_ciphertext_hex": seal.seal_manifest(cipher, g.ck, header, manifest).hex(),
        "inputs": inputs,
    }
    return json.dumps(out, indent=2) + "\n"


def _next_attempts() -> dict[str, receipt.NextAttempt]:
    granted = capability.decide_intent(
        fx.decision(),
        fx.make_capability(),
        fx.make_cap_state(),
        fx.plain_header(segment_index=1),
        fx.NOW,
    )
    assert isinstance(granted, capability.IntentGrant)
    attempts: dict[str, receipt.NextAttempt] = {"grant": granted}
    for reason in get_args(capability.RefusalReason):
        attempts[f"refused:{reason}"] = capability.Refused(reason)
    for kind in get_args(capability.RevocationKind):
        attempts[f"revoked:{kind}"] = capability.Refused("revoked", kind)
    attempts["unreachable"] = receipt.Unreachable()
    return attempts


def _row(value: receipt.GuestReceipt) -> list[object]:
    return [
        value.phase,
        value.text,
        value.bytes_staged,
        value.offers_local_save,
        value.offers_retry,
        value.hint,
    ]


def _states() -> dict[str, tuple[dict[str, object], inbox.InboxState]]:
    header = fx.plain_header()
    live = inbox.start_envelope(header, fx.NOW)
    partly = fx.run(live, [fx.part_arrival(header, 0), fx.part_arrival(header, 2)])
    staged = fx.staged_state(header)
    mac = fx.saved_mac(header)
    wrong = b"\x00" * 32
    states: dict[str, tuple[dict[str, object], inbox.InboxState]] = {
        "uploading_empty": ({"kind": "uploading", "parts": [], "manifestStaged": False}, live),
        "uploading_two_parts": (
            {"kind": "uploading", "parts": [0, 2], "manifestStaged": False},
            partly,
        ),
        "staged": ({"kind": "staged"}, staged),
        "picked_up": ({"kind": "picked_up"}, fx.run(staged, [inbox.HostFetched()])),
        "needs_review": (
            {"kind": "needs_review"},
            fx.run(staged, [inbox.HostNeedsReview("no_key")]),
        ),
        "saved": ({"kind": "saved", "savedMac": mac.hex()}, inbox.Saved(mac)),
        "saved_bad_mac": ({"kind": "saved", "savedMac": wrong.hex()}, inbox.Saved(wrong)),
    }
    for name, closed in (
        ("abandoned", inbox.Closed("abandoned")),
        ("expired", inbox.Closed("expired")),
        ("damaged", inbox.Closed("damaged", "bad_digest")),
        ("part_conflict", inbox.Closed("part_conflict")),
        ("withdrawn", inbox.Closed("withdrawn")),
        ("key_retired", inbox.Closed("key_retired")),
        ("not_accepted", inbox.Closed("refused", "link_revoked")),
        ("not_agreed", inbox.Closed("refused", "consent_withdrawn")),
    ):
        states[name] = ({"kind": "closed", "cause": closed.cause, "detail": closed.detail}, closed)
    return states


def receipts_fixture() -> str:
    header = fx.plain_header()
    file_sha = fx.wav_sha(header.wav_byte_length)
    attempts = _next_attempts()
    rows = [
        [cause, local, name, *_row(receipt.receipt_for(cause, local, attempt))]
        for cause in get_args(receipt.ReceiptCause)
        for local in COPIES
        for name, attempt in attempts.items()
    ]
    states = _states()
    context: dict[str, Any] = {
        "link_secret": fx.LINK_SECRET,
        "envelope_id": header.envelope_id,
        "file_sha256": file_sha,
    }
    next_names = ("grant", "refused:capacity", "revoked:removed", "unreachable")
    guest = [
        [
            state_name,
            local,
            name,
            *_row(
                receipt.guest_receipt(
                    state, local_copy=local, next_attempt=attempts[name], **context
                )
            ),
        ]
        for state_name, (_, state) in states.items()
        for local in COPIES
        for name in next_names
    ]
    answers = [name for name in attempts if name != "grant"]
    refusal = []
    for answer in answers:
        value = attempts[answer]
        assert isinstance(value, capability.Refused | receipt.Unreachable)
        for state_name, state in [(None, None), *((n, s) for n, (_, s) in states.items())]:
            for local in COPIES:
                for name in ("grant", answer):
                    shown = receipt.refusal_receipt(
                        value, state, local_copy=local, next_attempt=attempts[name], **context
                    )
                    refusal.append([answer, state_name, local, name, *_row(shown)])
    return _document(
        {
            "disclosure": {
                "host_name": "Sam",
                "staging_days": capability.STAGING_DAYS,
                "text": receipt.disclosure_text("Sam"),
            },
            "context": {
                "link_secret_hex": fx.LINK_SECRET.hex(),
                "envelope_id_hex": header.envelope_id.hex(),
                "file_sha256_hex": file_sha.hex(),
                "wav_byte_length": header.wav_byte_length,
            },
            "states": {name: wire_state for name, (wire_state, _) in states.items()},
            "receipts": rows,
            "guest": guest,
            "refusal": refusal,
        }
    )


def constants_fixture() -> str:
    names = (
        "HEADER_LEN",
        "WRAP_LEN",
        "TAG_LEN",
        "SALT_LEN",
        "WAV_HEADER_LEN",
        "PCM_PART_BYTES",
        "MAX_PARTS",
        "MAX_WAV_BYTES",
        "MAX_JOIN_OFFSET_MS",
        "MAX_CLIPPING_CHARS",
        "MAX_CLIPPING_SPANS",
        "MAX_SESSION_ID",
        "MAX_PARTICIPANT_ID",
        "MAX_INPUT_DEVICE",
        "FRAGMENT_LEN",
        "FRAGMENT_VERSION",
        "FORMAT_VERSION",
        "MANIFEST_VERSION",
        "SUITE_1",
        "ROOM_TONE_TAKE_INDEX",
        "ROOM_TONE_MAX_PCM_BYTES",
    )
    labels = {
        name: getattr(wire, name).decode("ascii")
        for name in sorted(vars(wire))
        if name.startswith("LABEL_") or name == "WRAP_INFO_PREFIX"
    }
    lists = {
        "refusal_reasons": capability.RefusalReason,
        "revocation_kinds": capability.RevocationKind,
        "host_refusal_kinds": inbox.RefusalKind,
        "close_causes": inbox.CloseCause,
        "reject_reasons": inbox.RejectReason,
        "review_reasons": inbox.NeedsReviewReason,
        "receipt_causes": receipt.ReceiptCause,
        "receipt_phases": receipt.Phase,
    }
    return _document(
        {
            "sizes": {name: int(getattr(wire, name)) for name in names},
            "limits": {
                "incomplete_ttl_ms": capability.INCOMPLETE_TTL_NS // NS_PER_MS,
                "staging_ttl_ms": capability.STAGING_TTL_NS // NS_PER_MS,
                "capability_ttl_ms": capability.CAPABILITY_TTL_NS // NS_PER_MS,
                "presign_ttl_s": capability.PRESIGN_TTL_S,
            },
            "labels": labels,
            **{key: list(get_args(value)) for key, value in lists.items()},
        }
    )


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
    kinds: dict[type, str] = {
        inbox.Staged: "staged",
        inbox.PickedUp: "picked_up",
        inbox.NeedsReview: "needs_review",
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
        self, header: int = 0, day: float = 0, reason: str = "ok", capacity: int = 10**12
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

    t = trace("revocation for another take")
    t.intent()
    spec = t.revoke("tombstone", take_refs=[fx.OTHER_TAKE_REF.hex()])
    t.revoked_event(spec)
    t.intent()

    t = trace("host answers")
    t.intent()
    t.stage()
    t.event({"type": "host_refused", "kind": "made_up"})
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
    return _document({"traces": [t.json() for t in _traces()]})


def _code_of(run: Callable[[], object]) -> str:
    try:
        run()
    except CodedValueError as exc:
        return str(exc.code)
    raise ValueError("a reject fixture was accepted")


def _fragment_rejects() -> list[dict[str, str]]:
    good = wire.encode_fragment(
        wire.LinkFragment(b"\x01" * 32, wire.CapabilityId(b"\x02" * 16), b"\x03" * 32, b"\x04" * 32)
    )
    cases = {
        "empty": "",
        "short": good[:-4],
        "long": good + "AAAA",
        "padded": good + "=",
        "not base64url": "*" + good[1:],
        "non ascii": "é" + good[1:],
        "standard alphabet": "+" + good[1:],
        "non canonical last character": good[:-1] + ("B" if good[-1] != "B" else "C"),
        "unknown version": "Ag" + good[2:],
    }
    return [
        {"name": name, "text": text, "code": _code_of(partial(wire.parse_fragment, text))}
        for name, text in cases.items()
    ]


def _header_rejects() -> list[dict[str, str]]:
    good = wire.encode_header(fx.plain_header())

    def patch(offset: int, value: bytes) -> bytes:
        return good[:offset] + value + good[offset + len(value) :]

    cases = {
        "short": good[:-1],
        "long": good + b"\x00",
        "magic": patch(0, b"SCIC"),
        "version": patch(4, b"\x02"),
        "suite": patch(5, b"\x02"),
        "reserved": patch(6, b"\x00\x01"),
        "wav too short": patch(60, struct.pack(">Q", 44)),
        "wav too long": patch(60, struct.pack(">Q", wire.MAX_WAV_BYTES + 1)),
        "wav beyond u53": patch(60, b"\xff" * 8),
    }
    return [
        {"name": name, "hex": raw.hex(), "code": _code_of(partial(wire.parse_header, raw))}
        for name, raw in cases.items()
    ]


def _manifest_rejects() -> list[dict[str, object]]:
    header = fx.plain_header()
    good_manifest = replace(
        fx.make_manifest(header),
        join_offset_ms=5,
        input_device="mic",
        clipping="1-2,3-4",
    )
    good = wire.encode_manifest(good_manifest)
    parts = header.part_count

    def patch(offset: int, value: bytes) -> bytes:
        return good[:offset] + value + good[offset + len(value) :]

    session_at = 1 + 1 + 4 + 32 + 1 + 4
    cases = {
        "truncated": good[:-1],
        "trailing": good + b"\x00",
        "version": patch(0, b"\x02"),
        "kind": patch(1, b"\x07"),
        "room tone slot for a keeper": patch(2, struct.pack(">I", wire.ROOM_TONE_TAKE_INDEX)),
        "unknown flags": patch(38, b"\x0b"),
        "offset without flag": patch(38, b"\x02"),
        "join offset out of range": patch(39, struct.pack(">I", wire.MAX_JOIN_OFFSET_MS + 1)),
        "session slash": patch(session_at + 1, b"/"),
        "session not ascii": patch(session_at + 1, b"\xff"),
        "participant prefix": good.replace(fx.PARTICIPANT.encode(), b"x_0a1b2c3d"),
        "device alphabet": good.replace(b"\x03mic", b"\x03m c"),
        "clipping overlap": good.replace(b"1-2,3-4", b"1-4,3-5"),
        "clipping empty span": good.replace(b"1-2,3-4", b"2-2,3-4"),
        "clipping shape": good.replace(b"1-2,3-4", b"1-2;3-4"),
    }
    return [
        {
            "name": name,
            "hex": raw.hex(),
            "parts": parts,
            "code": _code_of(partial(wire.parse_manifest, raw, parts)),
        }
        for name, raw in cases.items()
    ]


def wire_rejects_fixture() -> str:
    return _document(
        {
            "fragments": _fragment_rejects(),
            "headers": _header_rejects(),
            "manifests": _manifest_rejects(),
        }
    )


def build_fixtures() -> dict[str, str]:
    committed = json.loads((OUT / VECTOR_NAME).read_text())
    return {
        VECTOR_NAME: vector_fixture(committed),
        "broker_traces.json": traces_fixture(),
        "constants.json": constants_fixture(),
        "receipts.json": receipts_fixture(),
        "wire_rejects.json": wire_rejects_fixture(),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail when a fixture is stale")
    args = parser.parse_args(argv)
    built = build_fixtures()
    stale = [
        name
        for name, text in built.items()
        if not (OUT / name).exists() or (OUT / name).read_text() != text
    ]
    if args.check:
        for name in stale:
            print(f"stale: tests/fixtures/guest_inbox/{name}", file=sys.stderr)
        return 1 if stale else 0
    OUT.mkdir(parents=True, exist_ok=True)
    for name in stale:
        (OUT / name).write_text(built[name])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
