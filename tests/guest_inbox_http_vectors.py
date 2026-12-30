"""The inbox wire protocol as rows, for both adapters, both fake servers and the broker (#5268).

``docs/guest-inbox.md`` § Wire protocol is the contract; ``http_protocol.json`` is this module's
output. A string that is exactly ``$name`` stands for ``values[name]``. A row whose ``given`` is
null has no broker setup, so only an adapter runs it. ``challenge`` marks a row
whose request is the resend after a first 403 ``turnstile_required``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, get_args

from tests.guest_inbox_traces import NS_PER_MS, document

from podcast_mcp.engines import guest_inbox as inbox
from podcast_mcp.engines import guest_inbox_capability as capability
from podcast_mcp.engines import guest_inbox_wire as wire

SUITE2 = Path(__file__).resolve().parent / "fixtures" / "guest_inbox" / "suite2_vector.json"
ORIGIN = "https://broker.test"
CLOCK_MS = 1_000 * capability.NS_PER_DAY // NS_PER_MS
STAGING_MS = capability.STAGING_TTL_NS // NS_PER_MS
SESSION = "sess-1"
HOST_AUTH = "Bearer golden-host-credential"
TURNSTILE_PASS = "turnstile-pass"
WAV_LEN = wire.WAV_HEADER_LEN + 100
PART_LEN = 100 + wire.TAG_LEN
MANIFEST_LEN = 200
PART_FILL = 0x11
MANIFEST_FILL = 0x22
PRESIGN_URL = "https://bucket.test/object"
REMOVAL_WAIT_MS = capability.NS_PER_DAY // NS_PER_MS
HOUR_MS = capability.NS_PER_HOUR // NS_PER_MS
LINK_MS = capability.CAPABILITY_TTL_NS // NS_PER_MS
GOLDEN_NOT_AFTER_MS = CLOCK_MS + 72 * HOUR_MS

Row = dict[str, Any]


class _Golden:
    """The golden link and the envelopes the rows talk about."""

    def __init__(self) -> None:
        vector = json.loads(SUITE2.read_text())
        inputs = vector["inputs"]
        self.link_secret = bytes.fromhex(inputs["link_secret_hex"])
        self.capability_id = wire.CapabilityId(bytes.fromhex(inputs["capability_id_hex"]))
        self.public_keys = bytes.fromhex(vector["public_keys_hex"])
        self.cap_token = wire.cap_token_for(self.link_secret).hex()
        self.take_ref = wire.take_ref_for(self.link_secret, SESSION, 0)
        self.other_take_ref = wire.take_ref_for(b"\x07" * 32, SESSION, 0)
        self.file_sha256 = wire.sha256(b"fixture/http/wav")
        self.header = self._header(0)
        self.header_b = self._header(1)
        other = wire.CapabilityId(b"\x09" * 16)
        self.foreign = wire.encode_header(replace(self.header, capability_id=other))
        self.raw = wire.encode_header(self.header)
        self.raw_b = wire.encode_header(self.header_b)
        self.attempt = wire.sha256(self.raw).hex()
        self.attempt_b = wire.sha256(self.raw_b).hex()
        self.mac = wire.saved_mac_for(
            self.link_secret, self.header.envelope_id, self.file_sha256
        ).hex()
        half = len(self.public_keys) // 2
        self.inbox_key_id = wire.key_id(self.public_keys[:half]).hex()
        self.recovery_key_id = wire.key_id(self.public_keys[half:]).hex()
        second_take = wire.take_ref_for(self.link_secret, SESSION, 1)
        self.take_refs = sorted([self.take_ref.hex(), second_take.hex()])

    def registration(self) -> Row:
        """The register request of the golden link, which every setup but ``empty`` starts from."""
        return {
            "tokenHash": wire.sha256(bytes.fromhex(self.cap_token)).hex(),
            "suiteId": int(wire.SUITE_2),
            "inboxPk": "$inboxPk",
            "recoveryPk": "$recoveryPk",
            "takeRefs": self.take_refs,
            "maxSegmentsPerTake": 4,
            "maxBytes": 1_000_000_000,
            "notAfterMs": GOLDEN_NOT_AFTER_MS,
        }

    def _header(self, segment: int) -> wire.InboxHeader:
        half = len(self.public_keys) // 2
        envelope_id = wire.EnvelopeId(
            wire.envelope_id_for(self.link_secret, self.take_ref, segment, self.file_sha256)
        )
        return wire.InboxHeader(
            envelope_id=envelope_id,
            capability_id=self.capability_id,
            take_ref=self.take_ref,
            segment_index=segment,
            wav_byte_length=WAV_LEN,
            inbox_key_id=wire.key_id(self.public_keys[:half]),
            recovery_key_id=wire.key_id(self.public_keys[half:]),
            saved_commit=wire.saved_commit_for(self.link_secret, envelope_id, self.file_sha256),
            wrap_inbox=b"\x01" * wire.WRAP_LEN_2,
            wrap_recovery=b"\x02" * wire.WRAP_LEN_2,
            suite_id=wire.SUITE_2,
        )

    def values(self) -> dict[str, str]:
        suite1 = self.raw[:5] + b"\x01" + self.raw[6:]
        broken = b"XXXX" + self.raw[4:]
        return {
            "header": self.raw.hex(),
            "headerB": self.raw_b.hex(),
            "foreignHeader": self.foreign.hex(),
            "suite1Header": suite1.hex(),
            "badHeader": broken.hex(),
            "publicKeys": self.public_keys.hex(),
            "inboxPk": self.public_keys[: len(self.public_keys) // 2].hex(),
            "recoveryPk": self.public_keys[len(self.public_keys) // 2 :].hex(),
        }


def _digest(fill: int, length: int) -> str:
    return hashlib.sha256(bytes([fill]) * length).hexdigest()


PART_SHA = _digest(PART_FILL, PART_LEN)
MANIFEST_SHA = _digest(MANIFEST_FILL, MANIFEST_LEN)


def _givens(mac: str, inbox_key_id: str) -> dict[str, dict[str, object]]:
    """Each broker setup: another setup, then the steps on top of it."""

    def given(base: str | None, *steps: Mapping[str, object]) -> dict[str, object]:
        return {"from": base, "steps": list(steps)}

    intent = {"op": "intent", "header": "$header"}
    part = {"op": "store", "name": "p00000.bin", "fill": PART_FILL, "len": PART_LEN}
    manifest = {"op": "store", "name": "m.bin", "fill": MANIFEST_FILL, "len": MANIFEST_LEN}
    return {
        "empty": given(None, {"op": "empty"}),
        "registered": given(None),
        "no_plan": given("registered", {"op": "no_plan"}),
        "held_elsewhere": given("empty", {"op": "held_elsewhere"}),
        "key_retired": given("registered", {"op": "retire_key", "keyId": inbox_key_id}),
        "passed": given("registered", {"op": "pass"}),
        "reserved": given("passed", intent),
        "landed": given("reserved", part, manifest),
        "staged": given("landed", {"op": "complete"}),
        "picked_up": given("staged", {"op": "event", "event": {"type": "host_fetched"}}),
        "saved": given(
            "staged", {"op": "event", "event": {"type": "host_landed", "savedMac": mac}}
        ),
        "closed": given("reserved", {"op": "withdraw"}),
        "two_attempts": given("reserved", {"op": "intent", "header": "$headerB"}),
        "expired_link": given("reserved", {"op": "expire"}),
        "revoked": given("reserved", {"op": "revoke"}),
        "revoked_without_a_pass": given("registered", {"op": "revoke"}),
        "removal_pending": given(
            "reserved", {"op": "revoke", "kind": "removed", "inMs": REMOVAL_WAIT_MS}
        ),
        "removal_in_effect": given(
            "landed",
            {"op": "revoke", "kind": "removed", "inMs": REMOVAL_WAIT_MS},
            {"op": "wait", "ms": REMOVAL_WAIT_MS},
        ),
        "over_quota": given("reserved", {"op": "entitlement", "reason": "over_quota"}),
        "landed_over_quota": given("landed", {"op": "entitlement", "reason": "over_quota"}),
        "no_entitlement": given("reserved", {"op": "entitlement", "reason": "unavailable"}),
    }


def _response(
    status: int,
    body: object = None,
    *,
    headers: dict[str, str] | None = None,
    text: str | None = None,
    hex_body: str | None = None,
) -> Row:
    out: Row = {
        "status": status,
        "headers": {"content-type": "application/json", **(headers or {})},
    }
    if text is not None:
        out["bodyText"] = text
    elif hex_body is not None:
        out["headers"]["content-type"] = "application/octet-stream"
        out["bodyHex"] = hex_body
    else:
        out["body"] = body
    return out


def _error(status: int, code: str, *, retry_after: str | None = None) -> Row:
    headers = None if retry_after is None else {"retry-after": retry_after}
    return _response(status, {"kind": "error", "code": code}, headers=headers)


def _unreachable(retry_ms: int | None = None) -> Row:
    return {"kind": "unreachable", "retryAfterMs": retry_ms}


def _uploading(parts: list[int] | None = None, manifest: bool = False) -> Row:
    return {"kind": "uploading", "parts": parts or [], "manifestStaged": manifest}


def _closed(cause: str, detail: str | None = None) -> Row:
    return {"kind": "closed", "cause": cause, "detail": detail}


def _next(reason: str | None = None, revocation: str | None = None) -> Row:
    if reason is None:
        return {"kind": "grant"}
    return {"kind": "refused", "reason": reason, "revocation": revocation}


def _snapshot(attempt: str, state: Row | None, nxt: Row | None = None) -> Row:
    return {"attempt": attempt, "state": state, "next": nxt or _next()}


def _ok(snapshot: Row, value: object = None) -> Row:
    return {"kind": "ok", "value": value, "snapshot": snapshot}


def _refused(snapshot: Row, reason: str, revocation: str | None = None) -> Row:
    refused = {"reason": reason, "revocation": revocation}
    return {"kind": "refused", "refused": refused, "snapshot": snapshot}


def _read(reply: Row) -> Row:
    """What the guest port makes of a reply body: a refusal carries its kind."""
    if reply["kind"] != "refused":
        return reply
    return {**reply, "refused": {"kind": "refused", **reply["refused"]}}


class _Guest:
    def __init__(self, golden: _Golden) -> None:
        self.golden = golden
        self.rows: list[Row] = []

    def add(
        self,
        name: str,
        op: str,
        input_: Row,
        body: Row,
        response: Row,
        result: object,
        *,
        given: str | None = None,
        challenge: bool = False,
        token: str | None = None,
    ) -> None:
        request = {
            "method": "POST",
            "path": f"/inbox/v1/guest/{self.golden.capability_id.hex()}/{op}",
            "headers": {
                "authorization": f"Bearer {token or self.golden.cap_token}",
                "content-type": "application/json",
            },
            "body": body,
        }
        row: Row = {"name": name, "side": "guest", "op": op, "given": given}
        if challenge:
            row["challenge"] = True
        if token:
            input_ = {**input_, "capToken": token}
        self.rows.append(
            {**row, "input": input_, "request": request, "response": response, "result": result}
        )

    def keys(
        self,
        name: str,
        response: Row,
        result: Row,
        *,
        given: str | None = None,
        turnstile: str | None = None,
        challenge: bool = False,
        token: str | None = None,
    ) -> None:
        body = {"turnstile": turnstile} if challenge else {}
        self.add(
            f"keys: {name}",
            "keys",
            {"turnstile": turnstile},
            body,
            response,
            result,
            given=given,
            challenge=challenge,
            token=token,
        )

    def intent(
        self,
        name: str,
        response: Row,
        result: Row,
        *,
        given: str | None = None,
        header: str = "$header",
        token: str | None = None,
        server_only: bool = False,
    ) -> None:
        body = {"header": header}
        self.add(
            f"intent: {name}",
            "intent",
            body,
            body,
            response,
            result,
            given=given,
            token=token,
        )
        if server_only:
            # Not hex: no adapter can send it.
            self.rows[-1]["serverOnly"] = True

    def presign(
        self,
        name: str,
        response: Row,
        result: Row,
        *,
        given: str | None = None,
        target: Row | None = None,
        ct_len: int = PART_LEN,
        sha: str = PART_SHA,
        attempt: str | None = None,
    ) -> None:
        body = {
            "attempt": attempt or self.golden.attempt,
            "target": target or {"kind": "part", "seq": 0},
            "ctLen": ct_len,
            "ctSha256": sha,
        }
        self.add(
            f"presign: {name}",
            "presign",
            {**body, "partCount": 1},
            body,
            response,
            result,
            given=given,
        )

    def complete(
        self,
        name: str,
        response: Row,
        result: Row,
        *,
        given: str | None = None,
        attempt: str | None = None,
    ) -> None:
        body = {"attempt": attempt or self.golden.attempt}
        self.add(
            f"complete: {name}",
            "complete",
            {**body, "partCount": 1},
            body,
            response,
            result,
            given=given,
        )

    def status(
        self,
        name: str,
        response: Row,
        result: list[Row],
        *,
        given: str | None = None,
        headers: list[str] | None = None,
    ) -> None:
        body = {"headers": headers or ["$header"]}
        self.add(f"status: {name}", "status", body, body, response, result, given=given)

    def one(self, name: str, state: Row | None, nxt: Row | None = None, **kwargs: Any) -> None:
        """A status of the one golden attempt that answers ``state`` and ``next``."""
        reply = _ok(_snapshot(self.golden.attempt, state, nxt))
        self.status(name, _response(200, {"replies": [reply]}), [reply], **kwargs)

    def withdraw(
        self, name: str, response: Row, result: Row, *, given: str | None = None, take: str = ""
    ) -> None:
        body = {"takeRef": take or self.golden.take_ref.hex()}
        self.add(f"withdraw: {name}", "withdraw", body, body, response, result, given=given)


def _guest_rows(golden: _Golden) -> list[Row]:
    g = _Guest(golden)
    attempt = golden.attempt
    keys_ok = _response(200, {"kind": "ok", "publicKeys": "$publicKeys"})
    keys = {"kind": "ok", "publicKeys": "$publicKeys"}
    required = _error(403, "turnstile_required")

    g.keys("passed", keys_ok, keys, given="passed")
    g.keys("no challenge provider", required, _unreachable(), given="registered")
    g.keys(
        "one challenge, one resend",
        keys_ok,
        keys,
        given="registered",
        turnstile=TURNSTILE_PASS,
        challenge=True,
    )
    g.keys(
        "failed challenge",
        _error(403, "turnstile_failed"),
        _unreachable(),
        given="registered",
        turnstile="turnstile-wrong",
        challenge=True,
    )
    g.keys(
        "asked twice",
        required,
        _unreachable(),
        turnstile=TURNSTILE_PASS,
        challenge=True,
    )
    g.keys(
        "wrong token",
        _error(401, "unauthorized"),
        _unreachable(),
        given="passed",
        token="00" * 32,
    )
    # A lost first reply: the pass is recorded, so the spent token is not looked at.
    g.keys(
        "a token after a pass",
        keys_ok,
        keys,
        given="passed",
        turnstile="turnstile-spent",
        challenge=True,
    )
    g.keys("short keys", _response(200, {"kind": "ok", "publicKeys": "00"}), _unreachable())
    g.keys("forbidden", _error(403, "forbidden"), _unreachable())

    reserved = _ok(_snapshot(attempt, _uploading()))
    g.intent("granted", _response(200, reserved), reserved, given="passed")
    g.intent("replayed", _response(200, reserved), reserved, given="reserved")
    g.intent(
        "removal not yet in effect", _response(200, reserved), reserved, given="removal_pending"
    )
    g.intent("no pass", _error(403, "turnstile_required"), _unreachable(), given="registered")

    def refused_intent(
        name: str,
        state: Row | None,
        reason: str,
        revocation: str | None = None,
        *,
        given: str | None = None,
        header: str = "$header",
        of: str = attempt,
        nxt: Row | None = None,
    ) -> None:
        snapshot = _snapshot(of, state, nxt or _next(reason, revocation))
        reply = _refused(snapshot, reason, revocation)
        g.intent(name, _response(409, reply), _read(reply), given=given, header=header)

    refused_intent("expired link", _uploading(), "expired", given="expired_link")
    refused_intent(
        "revoked link",
        _closed("refused", "link_revoked"),
        "revoked",
        "link",
        given="revoked",
    )
    refused_intent("over quota", _uploading(), "over_quota", given="over_quota")
    suite1 = bytes.fromhex(golden.values()["suite1Header"])
    refused_intent(
        "another suite",
        None,
        "unknown_suite",
        given="passed",
        header="$suite1Header",
        of=wire.sha256(suite1).hex(),
    )
    refused_intent(
        "another capability",
        None,
        "out_of_scope",
        given="passed",
        header="$foreignHeader",
        of=wire.sha256(golden.foreign).hex(),
    )
    for reason in get_args(capability.RefusalReason):
        refused_intent(f"reason {reason}", None, reason)
    for kind in get_args(capability.RevocationKind):
        refused_intent(f"revocation {kind}", None, "revoked", kind)
    g.intent(
        "unparsable header",
        _error(400, "bad_request"),
        _unreachable(),
        given="passed",
        header="$badHeader",
    )
    bad_request = _error(400, "bad_request")
    g.intent(
        "malformed without a pass",
        bad_request,
        _unreachable(),
        given="registered",
        header="zz" * wire.HEADER_LEN_2,
        server_only=True,
    )
    g.intent(
        "short header without a pass",
        bad_request,
        _unreachable(),
        given="registered",
        header="00",
    )
    g.intent(
        "revoked without a pass",
        _error(403, "turnstile_required"),
        _unreachable(),
        given="revoked_without_a_pass",
    )
    g.intent(
        "wrong token", _error(401, "unauthorized"), _unreachable(), given="passed", token="00" * 32
    )
    wrong = _ok(_snapshot("00" * 32, _uploading()))
    g.intent("wrong attempt", _response(200, wrong), _unreachable())
    refusal = _refused(_snapshot(attempt, None), "capacity")
    g.intent("200 with a refusal", _response(200, refusal), _unreachable())
    g.intent("409 with ok", _response(409, reserved), _unreachable())
    unknown = _refused(_snapshot(attempt, None), "because")
    g.intent("unknown reason", _response(409, unknown), _unreachable())
    g.intent("too large", _error(413, "too_large"), _unreachable())
    g.intent("internal", _error(500, "internal"), _unreachable())
    g.intent("redirect", _response(302, None, headers={"location": ORIGIN}), _unreachable())
    g.intent("not JSON", _response(200, text="<html>"), _unreachable())
    for status, code in ((429, "rate_limited"), (503, "unavailable")):
        g.intent(
            f"{status} with seconds",
            _error(status, code, retry_after="5"),
            _unreachable(5000),
        )
    for name, header, wait in (
        ("a date", "Fri, 25 Dec 2026 00:00:00 GMT", None),
        ("nothing", None, None),
        ("a huge number", "999999999", 900_000),
    ):
        g.intent(
            f"503 with {name}",
            _error(503, "unavailable", retry_after=header),
            _unreachable(wait),
        )

    put = {
        "url": PRESIGN_URL,
        "headers": {"if-none-match": "*"},
        "expiresInMs": capability.PRESIGN_TTL_S * 1000,
    }
    read_put = {"url": PRESIGN_URL, "headers": put["headers"], "expiresMs": CLOCK_MS + 900_000}
    granted = _ok(_snapshot(attempt, _uploading()), put)
    g.presign("part", _response(200, granted), {**granted, "value": read_put}, given="reserved")
    g.presign(
        "manifest",
        _response(200, granted),
        {**granted, "value": read_put},
        given="reserved",
        target={"kind": "manifest"},
        ct_len=MANIFEST_LEN,
        sha=MANIFEST_SHA,
    )

    def refused_presign(name: str, state: Row, reason: str, **kwargs: Any) -> None:
        nxt = kwargs.pop("nxt", None) or _next(reason)
        reply = _refused(_snapshot(attempt, state, nxt), reason)
        g.presign(name, _response(409, reply), _read(reply), **kwargs)

    refused_presign(
        "wrong length",
        _uploading(),
        "part_invalid",
        given="reserved",
        ct_len=PART_LEN - 1,
        nxt=_next(),
    )
    # A presign does not reconcile the bucket, so no setup makes this: an adapter row only.
    refused_presign(
        "another digest", _closed("part_conflict"), "part_conflict", sha="ab" * 32, nxt=_next()
    )
    refused_presign("expired link", _uploading(), "expired", given="expired_link")
    refused_presign("over quota", _uploading(), "over_quota", given="over_quota")
    refused_presign(
        "closed",
        _closed("withdrawn"),
        "not_uploading",
        given="closed",
        nxt=_next("revoked", "guest_withdrew"),
    )
    g.presign(
        "unknown attempt",
        _error(404, "not_found"),
        _unreachable(),
        given="reserved",
        attempt="00" * 32,
    )
    g.presign(
        "over 16 MiB",
        _error(400, "bad_request"),
        _unreachable(),
        given="reserved",
        ct_len=16 * 1024 * 1024 + 1,
    )
    for name, patch in (
        ("plain http", {"url": "http://bucket.test/object"}),
        ("no lifetime", {"expiresInMs": 0}),
        ("too long a lifetime", {"expiresInMs": 900_001}),
        ("no if-none-match", {"headers": {}}),
        ("a forbidden header", {"headers": {"if-none-match": "*", "authorization": "x"}}),
    ):
        bad = _ok(_snapshot(attempt, _uploading()), {**put, **patch})
        g.presign(name, _response(200, bad), _unreachable())

    gap = _ok(_snapshot(attempt, _uploading()))
    staged = _ok(_snapshot(attempt, {"kind": "staged"}))
    g.complete("gap", _response(200, gap), gap, given="reserved")
    g.complete("staged", _response(200, staged), staged, given="landed")
    g.complete("again", _response(200, staged), staged, given="staged")
    g.complete(
        "unknown attempt",
        _error(404, "not_found"),
        _unreachable(),
        given="reserved",
        attempt="00" * 32,
    )
    g.complete(
        "short attempt",
        _error(400, "bad_request"),
        _unreachable(),
        given="reserved",
        attempt="00" * 16,
    )
    refused_next = _ok(_snapshot(attempt, {"kind": "staged"}, _next("over_quota")))
    g.complete("over quota", _response(200, refused_next), refused_next, given="landed_over_quota")
    g.complete("refusal", _response(409, refusal), _unreachable())

    g.one("never reserved", None, given="passed")
    g.one("uploading", _uploading(), given="reserved")
    g.one("landed parts", _uploading([0], True), given="landed")
    g.one("staged", {"kind": "staged"}, given="staged")
    g.one("picked up", {"kind": "picked_up"}, given="picked_up")
    g.one("saved", {"kind": "saved", "savedMac": golden.mac}, given="saved")
    g.one("closed", _closed("withdrawn"), _next("revoked", "guest_withdrew"), given="closed")
    g.one("expired link", _uploading(), _next("expired"), given="expired_link")
    g.one(
        "revoked link",
        _closed("refused", "link_revoked"),
        _next("revoked", "link"),
        given="revoked",
    )
    g.one("over quota", _uploading(), _next("over_quota"), given="over_quota")
    g.one(
        "entitlement unavailable",
        _uploading(),
        _next("entitlement_unavailable"),
        given="no_entitlement",
    )
    g.one("needs review", {"kind": "needs_review"})
    for cause in get_args(inbox.CloseCause):
        g.one(f"closed by {cause}", _closed(cause, "why" if cause == "damaged" else None))
    # The date has passed and nothing has asked yet: whichever call asks first closes it.
    removed = _closed("refused", "participant_removed")
    removed_next = _next("revoked", "removed")
    ok_removed = _ok(_snapshot(attempt, removed, removed_next))
    refused_removed = _refused(_snapshot(attempt, removed, removed_next), "revoked", "removed")
    g.complete(
        "removal in effect", _response(200, ok_removed), ok_removed, given="removal_in_effect"
    )
    g.one("removal in effect", removed, removed_next, given="removal_in_effect")
    g.presign(
        "removal in effect",
        _response(409, refused_removed),
        _read(refused_removed),
        given="removal_in_effect",
    )
    refused_intent("removal in effect", removed, "revoked", "removed", given="removal_in_effect")
    foreign = _ok(_snapshot(wire.sha256(golden.foreign).hex(), None, _next("out_of_scope")))
    both = [_ok(_snapshot(attempt, _uploading())), _ok(_snapshot(golden.attempt_b, _uploading()))]
    g.status(
        "two headers",
        _response(200, {"replies": both}),
        both,
        given="two_attempts",
        headers=["$header", "$headerB"],
    )
    g.status(
        "another capability",
        _response(200, {"replies": [foreign]}),
        [foreign],
        given="passed",
        headers=["$foreignHeader"],
    )
    older = _ok(_snapshot(wire.sha256(suite1).hex(), None, _next("unknown_suite")))
    g.status(
        "another suite",
        _response(200, {"replies": [older]}),
        [older],
        given="passed",
        headers=["$suite1Header"],
    )
    pair = [older, _ok(_snapshot(attempt, _uploading()))]
    g.status(
        "another suite beside a good one",
        _response(200, {"replies": pair}),
        pair,
        given="reserved",
        headers=["$suite1Header", "$header"],
    )
    g.status(
        "unparsable header",
        _error(400, "bad_request"),
        [_unreachable()],
        given="passed",
        headers=["$badHeader"],
    )
    g.status("wrong count", _response(200, {"replies": both}), [_unreachable()])
    mixed = [_ok(_snapshot(attempt, {"kind": "vanished"})), both[1]]
    g.status(
        "one undecodable item",
        _response(200, {"replies": mixed}),
        [_unreachable(), both[1]],
        headers=["$header", "$headerB"],
    )
    for name, state in (
        ("seq out of range", _uploading([1])),
        ("short proof", {"kind": "saved", "savedMac": "ab"}),
        ("unknown cause", _closed("gone")),
    ):
        reply = _ok(_snapshot(attempt, state))
        g.status(name, _response(200, {"replies": [reply]}), [_unreachable()])
    no_next = _ok({"attempt": attempt, "state": None})
    g.status("no next", _response(200, {"replies": [no_next]}), [_unreachable()])

    ok = {"kind": "ok"}
    g.withdraw("recorded", _response(200, ok), ok, given="reserved")
    g.withdraw("again", _response(200, ok), ok, given="closed")
    g.withdraw(
        "take outside the link",
        _response(200, ok),
        ok,
        given="reserved",
        take=golden.other_take_ref.hex(),
    )
    g.withdraw("rate limited", _error(429, "rate_limited", retry_after="1"), _unreachable(1000))
    return g.rows


class _Host:
    def __init__(self, golden: _Golden) -> None:
        self.golden = golden
        self.rows: list[Row] = []
        self.cap = golden.capability_id.hex()

    def ref(self, attempt: str | None = None, *, envelope: str | None = None) -> Row:
        return {
            "capabilityId": self.cap,
            "envelopeId": envelope or self.golden.header.envelope_id.hex(),
            "headerHash": attempt or self.golden.attempt,
        }

    def _path(self, ref: Row) -> str:
        ids = "/".join(ref[key] for key in ("capabilityId", "envelopeId", "headerHash"))
        return f"/inbox/v1/host/attempts/{ids}"

    def add(
        self,
        name: str,
        op: str,
        input_: Row,
        method: str,
        path: str,
        response: Row,
        result: object,
        *,
        given: str | None = None,
        body: Row | None = None,
        auth: str = HOST_AUTH,
    ) -> None:
        request: Row = {"method": method, "path": path, "headers": {"authorization": auth}}
        if body is not None:
            request["headers"]["content-type"] = "application/json"
            request["body"] = body
        if auth != HOST_AUTH:
            input_ = {**input_, "authorization": auth}
        self.rows.append(
            {
                "name": name,
                "side": "host",
                "op": op,
                "given": given,
                "input": input_,
                "request": request,
                "response": response,
                "result": result,
            }
        )

    def list(
        self,
        name: str,
        response: Row,
        result: Row,
        *,
        given: str | None = None,
        cursor: str | None = None,
        auth: str = HOST_AUTH,
    ) -> None:
        query = "" if cursor is None else f"?cursor={cursor}"
        self.add(
            f"list: {name}",
            "list",
            {"cursor": cursor},
            "GET",
            f"/inbox/v1/host/attempts{query}",
            response,
            result,
            given=given,
            auth=auth,
        )

    def fetch(
        self,
        name: str,
        response: Row,
        result: Row,
        *,
        given: str | None = None,
        object_name: str = "p00000.bin",
        max_bytes: int = PART_LEN,
        attempt: str | None = None,
    ) -> None:
        ref = self.ref(attempt)
        self.add(
            f"fetch: {name}",
            "fetch",
            {"ref": ref, "name": object_name, "maxBytes": max_bytes},
            "GET",
            f"{self._path(ref)}/objects/{object_name}",
            response,
            result,
            given=given,
        )

    def report(
        self,
        name: str,
        event: Row,
        response: Row,
        result: Row,
        *,
        given: str | None = None,
        attempt: str | None = None,
    ) -> None:
        ref = self.ref(attempt)
        self.add(
            f"events: {name}",
            "report",
            {"ref": ref, "event": event},
            "POST",
            f"{self._path(ref)}/events",
            response,
            result,
            given=given,
            body=event,
        )


def _host_rows(golden: _Golden) -> list[Row]:
    h = _Host(golden)
    times = {"completedMs": CLOCK_MS, "expiresMs": CLOCK_MS + STAGING_MS}
    objects = {
        "m.bin": {"ctLen": MANIFEST_LEN, "ctSha256": MANIFEST_SHA},
        "p00000.bin": {"ctLen": PART_LEN, "ctSha256": PART_SHA},
    }

    def item(state: Row, held: Row, **patch: object) -> Row:
        return {**h.ref(), "header": "$header", "state": state, "objects": held, **patch}

    def read(state: Row, held: Row, header: str = "$header") -> Row:
        return {"ref": h.ref(), "header": header, "state": state, "objects": held}

    def page(items: list[Row], cursor: str | None = None) -> Row:
        return _response(200, {"attempts": items, "nextCursor": cursor})

    def listed(name: str, state: Row, held: Row, *, given: str | None = None) -> None:
        h.list(
            name,
            page([item(state, held)]),
            {"attempts": [read(state, held)], "nextCursor": None},
            given=given,
        )

    unavailable = {"error": "BrokerUnavailable"}
    denied = {"error": "BrokerDenied"}

    h.list("nothing", page([]), {"attempts": [], "nextCursor": None}, given="registered")
    listed("uploading", {"kind": "uploading"}, {}, given="reserved")
    listed("landed objects", {"kind": "uploading"}, objects, given="landed")
    listed("staged", {"kind": "staged", **times}, objects, given="staged")
    listed("picked up", {"kind": "picked_up", **times}, objects, given="picked_up")
    listed("a tombstone", _closed("withdrawn"), {}, given="closed")
    h.list("saved is left out", page([]), {"attempts": [], "nextCursor": None}, given="saved")
    for reason in get_args(inbox.NeedsReviewReason):
        listed(f"review {reason}", {"kind": "needs_review", **times, "reason": reason}, objects)
    for cause in get_args(inbox.CloseCause):
        listed(f"closed {cause}", _closed(cause, "why"), {})
    h.list(
        "next page",
        page([], "c1.2~x-_"),
        {"attempts": [], "nextCursor": "c1.2~x-_"},
        cursor="c0",
    )
    garbled = "00" * wire.HEADER_LEN_2
    h.list(
        "an unparsable header is passed on",
        page([item({"kind": "uploading"}, {}, header=garbled)]),
        {"attempts": [read({"kind": "uploading"}, {}, garbled)], "nextCursor": None},
    )
    for name, patch in (
        ("saved state", {"state": {"kind": "saved"}}),
        ("unknown state", {"state": {"kind": "vanished"}}),
        ("unknown cause", {"state": _closed("gone")}),
        ("unknown review reason", {"state": {"kind": "needs_review", **times, "reason": "x"}}),
        ("a bool time", {"state": {"kind": "staged", **times, "completedMs": True}}),
        ("a float time", {"state": {"kind": "staged", **times, "completedMs": 1.5}}),
        ("uppercase hex", {"headerHash": golden.attempt.upper()}),
        ("a short header", {"header": "00"}),
        ("a bad object name", {"objects": {"a/m.bin": {"ctLen": 1, "ctSha256": PART_SHA}}}),
        ("no length", {"objects": {"m.bin": {"ctLen": 0, "ctSha256": PART_SHA}}}),
        ("over 16 MiB", {"objects": {"m.bin": {"ctLen": 16777217, "ctSha256": PART_SHA}}}),
    ):
        bad = {**item({"kind": "uploading"}, {}), **patch}
        h.list(name, page([item({"kind": "uploading"}, {}), bad]), unavailable)
    h.list("no cursor field", _response(200, {"attempts": []}), unavailable)
    h.list(
        "wrong credential",
        _error(401, "unauthorized"),
        denied,
        given="registered",
        auth="Bearer wrong",
    )
    h.list("forbidden", _error(403, "forbidden"), denied)
    h.list("rate limited", _error(429, "rate_limited", retry_after="2"), unavailable)
    h.list("unavailable", _error(503, "unavailable", retry_after="2"), unavailable)
    h.list("internal", _error(500, "internal"), unavailable)
    h.list("bad request", _error(400, "bad_request"), unavailable)
    h.list("too large", _error(413, "too_large"), unavailable)
    h.list("redirect", _response(302, None, headers={"location": ORIGIN}), unavailable)
    h.list("not JSON", _response(200, text="<html>"), unavailable)

    part_hex = f"{PART_FILL:02x}" * PART_LEN
    manifest_hex = f"{MANIFEST_FILL:02x}" * MANIFEST_LEN
    h.fetch("a part", _response(200, hex_body=part_hex), {"hex": part_hex}, given="staged")
    h.fetch(
        "the manifest",
        _response(200, hex_body=manifest_hex),
        {"hex": manifest_hex},
        given="staged",
        object_name="m.bin",
        max_bytes=MANIFEST_LEN,
    )
    h.fetch(
        "over the limit",
        _response(200, hex_body=part_hex),
        {"hex": part_hex[:22]},
        given="staged",
        max_bytes=10,
    )
    gone = {"error": "ObjectGone"}
    h.fetch("deleted", _error(404, "object_gone"), gone, given="closed")
    h.fetch("gone, small object", _error(404, "object_gone"), gone, given="closed", max_bytes=18)
    h.fetch("never stored", _error(404, "object_gone"), gone, given="reserved")
    h.fetch(
        "unknown attempt",
        _error(404, "not_found"),
        unavailable,
        given="reserved",
        attempt="00" * 32,
    )

    fetched = {"type": "host_fetched"}

    def state(name: str, event: Row, answer: Row, *, given: str | None = None) -> None:
        h.report(name, event, _response(200, {"state": answer}), {"state": answer}, given=given)

    def rejected(name: str, event: Row, reason: str, *, given: str | None = None) -> None:
        h.report(
            name,
            event,
            _response(409, {"kind": "rejected", "reason": reason}),
            {"rejected": reason},
            given=given,
        )

    landed = {"type": "host_landed", "savedMac": golden.mac}
    state("fetched", fetched, {"kind": "picked_up", **times}, given="staged")
    state("fetched again", fetched, {"kind": "picked_up", **times}, given="picked_up")
    state("landed", landed, {"kind": "saved"}, given="staged")
    state("fetched while uploading", fetched, {"kind": "uploading"}, given="reserved")
    state("fetched when closed", fetched, _closed("withdrawn"), given="closed")
    rejected("wrong proof", {**landed, "savedMac": "00" * 32}, "bad_proof", given="staged")
    for reason in get_args(inbox.NeedsReviewReason):
        state(
            f"review {reason}",
            {"type": "host_needs_review", "reason": reason},
            {"kind": "needs_review", **times, "reason": reason},
            given="staged",
        )
    for kind in get_args(inbox.RefusalKind):
        closed = inbox.apply(
            inbox.NeedsReview(golden.header, 0, "no_key", 1), inbox.HostRefused(kind), 0
        )
        assert isinstance(closed, inbox.Closed)
        state(
            f"refused {kind}",
            {"type": "host_refused", "kind": kind},
            _closed(closed.cause, closed.detail),
            given="staged",
        )
    for reason in get_args(inbox.RejectReason):
        rejected(f"rejected {reason}", fetched, reason)
    h.report(
        "unknown attempt",
        fetched,
        _error(404, "not_found"),
        unavailable,
        given="reserved",
        attempt="00" * 32,
    )
    h.report(
        "malformed for an unknown attempt",
        {"type": "host_landed", "savedMac": "ab"},
        _error(400, "bad_request"),
        unavailable,
        given="reserved",
        attempt="00" * 32,
    )
    unknown = {"kind": "rejected", "reason": "because"}
    h.report("unknown rejection", fetched, _response(409, unknown), unavailable)
    h.report("409 with a state", fetched, _response(409, {"state": fetched}), unavailable)
    h.report("unknown state", fetched, _response(200, {"state": {"kind": "x"}}), unavailable)
    return h.rows


def _staged() -> Row:
    return {"kind": "staged", "completedMs": CLOCK_MS, "expiresMs": CLOCK_MS + STAGING_MS}


def _effect(nxt: Row, *states: Row) -> Row:
    """What the broker shows after the call: the host's listed states, and what a fresh
    ``intent`` for ``$header`` would be answered."""
    return {"states": list(states), "next": nxt}


def _capability_rows(golden: _Golden) -> list[Row]:
    rows_: list[Row] = []
    cap = golden.capability_id.hex()
    base = golden.registration()
    ok = {"kind": "ok"}
    done = {"ok": True}
    unavailable = {"error": "BrokerUnavailable"}
    conflict = {"error": "CapabilityConflict"}

    def add(
        name: str,
        op: str,
        input_: Row,
        body: Row,
        response: Row,
        result: object,
        *,
        given: str | None,
        server_only: bool = False,
        effect: Row | None = None,
    ) -> None:
        path = "retire-key" if op == "retire_key" else f"{input_['capabilityId']}/{op}"
        row: Row = {
            "name": f"{op}: {name}",
            "side": "host",
            "op": op,
            "given": given,
            "input": input_,
            "request": {
                "method": "POST",
                "path": f"/inbox/v1/host/capabilities/{path}",
                "headers": {"authorization": HOST_AUTH, "content-type": "application/json"},
                "body": body,
            },
            "response": response,
            "result": result,
        }
        if server_only:
            row["serverOnly"] = True
        if effect is not None:
            row["effect"] = effect
        rows_.append(row)

    def register(
        name: str, response: Row, result: object, *, given: str | None = None, **kw: Any
    ) -> None:
        body = {**base, **kw.pop("patch", {})}
        input_ = {"capabilityId": cap, **body}
        add(name, "register", input_, body, response, result, given=given, **kw)

    def renew(
        name: str, until: int, response: Row, result: object, *, given: str | None = None
    ) -> None:
        body = {"notAfterMs": until}
        add(name, "renew", {"capabilityId": cap, **body}, body, response, result, given=given)

    def revoke(name: str, facts: list[Row], response: Row, result: object, **kw: Any) -> None:
        body = {"revocations": facts}
        add(name, "revoke", {"capabilityId": cap, **body}, body, response, result, **kw)

    def retire(
        name: str,
        key: str,
        response: Row,
        result: object,
        *,
        given: str | None = None,
        effect: Row | None = None,
    ) -> None:
        body = {"keyId": key}
        add(name, "retire_key", body, body, response, result, given=given, effect=effect)

    def stored(until: int) -> tuple[Row, Row]:
        return _response(200, {**ok, "notAfterMs": until}), {"notAfterMs": until}

    not_found = _error(404, "not_found")
    bad = _error(400, "bad_request")
    taken = _error(409, "conflict")
    golden_stored = stored(GOLDEN_NOT_AFTER_MS)

    register("new", *golden_stored, given="empty")
    register("repeated", *golden_stored, given="registered")
    register(
        "limited to 168 h",
        *stored(CLOCK_MS + LINK_MS),
        given="empty",
        patch={"notAfterMs": CLOCK_MS + 30 * 24 * HOUR_MS},
    )
    register(
        "does not shorten",
        *golden_stored,
        given="registered",
        patch={"notAfterMs": CLOCK_MS + HOUR_MS},
    )
    register("other scope", taken, conflict, given="registered", patch={"maxBytes": 5})
    register(
        "fewer takes",
        taken,
        conflict,
        given="registered",
        patch={"takeRefs": golden.take_refs[:1]},
    )
    register("held elsewhere", taken, conflict, given="held_elsewhere")
    register("retired key", taken, conflict, given="key_retired")
    register(
        "not entitled",
        _error(403, "not_entitled"),
        {"error": "NotEntitled"},
        given="no_plan",
    )
    register("lookup failed", _error(503, "unavailable", retry_after="2"), unavailable)
    register(
        "unknown field", bad, unavailable, given="empty", patch={"plan": "x"}, server_only=True
    )
    takes = sorted(f"{n:032x}" for n in range(513))
    register("too many takes", bad, unavailable, given="empty", patch={"takeRefs": takes})
    register(
        "over the byte cap",
        bad,
        unavailable,
        given="empty",
        patch={"maxBytes": 60_000_000_001},
    )
    register("unreadable", _response(200, ok), unavailable)

    later = CLOCK_MS + 96 * HOUR_MS
    renew("extends", later, *stored(later), given="registered")
    renew("after expiry", later, *stored(later), given="expired_link")
    renew("without a plan", later, *stored(later), given="no_plan")
    renew("unknown id", later, not_found, unavailable, given="empty")
    renew("unreadable", later, _response(200, ok), unavailable)

    def fact(kind: str, at: int = CLOCK_MS, takes_: list[str] | None = None) -> Row:
        return {"kind": kind, "atMs": at, "seq": 1, "takeRefs": takes_}

    recorded = _response(200, ok)
    unreadable = _response(200, {"kind": "done"})
    closed = {
        "link": _closed("refused", "link_revoked"),
        "removed": _closed("refused", "participant_removed"),
        "consent": _closed("refused", "consent_withdrawn"),
        "tombstone": _closed("refused", "take_discarded"),
    }
    for kind, state in closed.items():
        effect = _effect(_next("revoked", kind), state)
        revoke(kind, [fact(kind)], recorded, done, given="staged", effect=effect)
    revoke(
        "replay",
        [fact("link")],
        recorded,
        done,
        given="revoked",
        effect=_effect(_next("revoked", "link"), closed["link"]),
    )
    revoke(
        "one take, and a later removal",
        [fact("tombstone", takes_=[golden.take_ref.hex()]), fact("removed", CLOCK_MS + HOUR_MS)],
        recorded,
        done,
        given="staged",
        effect=_effect(_next("revoked", "tombstone"), closed["tombstone"]),
    )
    # A host's clock may run ahead. Only a removal waits for its ``atMs``.
    ahead = CLOCK_MS + HOUR_MS
    for kind in ("link", "consent", "tombstone"):
        effect = _effect(_next("revoked", kind), closed[kind])
        revoke(
            f"future {kind} closes an upload",
            [fact(kind, ahead)],
            recorded,
            done,
            given="landed",
            effect=effect,
        )
    revoke(
        "future link spares what is complete",
        [fact("link", ahead)],
        recorded,
        done,
        given="staged",
        effect=_effect(_next("revoked", "link"), _staged()),
    )
    revoke(
        "future removal waits",
        [fact("removed", ahead)],
        recorded,
        done,
        given="landed",
        effect=_effect(_next(), {"kind": "uploading"}),
    )
    for name, kind in (
        ("a guest's withdrawal", "guest_withdrew"),
        ("a retired key", "key_retired"),
    ):
        revoke(name, [fact(kind)], bad, unavailable, given="registered", server_only=True)
    revoke(
        "unknown kind beside a good one",
        [fact("link"), fact("new_kind")],
        bad,
        unavailable,
        given="staged",
        server_only=True,
    )
    revoke(
        "take outside the link",
        [fact("tombstone", takes_=[golden.other_take_ref.hex()])],
        bad,
        unavailable,
        given="registered",
    )
    revoke("no takes", [fact("tombstone", takes_=[])], bad, unavailable, given="registered")
    revoke("nothing", [], bad, unavailable, given="registered")
    revoke("unknown id", [fact("link")], not_found, unavailable, given="empty")
    revoke("unreadable", [fact("link")], unreadable, unavailable, given=None)

    retired = _next("revoked", "key_retired")
    retire(
        "closes a staged upload",
        golden.inbox_key_id,
        recorded,
        done,
        given="staged",
        effect=_effect(retired, _closed("key_retired")),
    )
    retire(
        "unknown key",
        "00" * 8,
        recorded,
        done,
        given="staged",
        effect=_effect(_next(), _staged()),
    )
    retire(
        "replay",
        golden.inbox_key_id,
        recorded,
        done,
        given="key_retired",
        effect=_effect(retired),
    )
    retire(
        "the recovery key",
        golden.recovery_key_id,
        bad,
        unavailable,
        given="staged",
        effect=_effect(_next(), _staged()),
    )
    retire("unreadable", golden.inbox_key_id, unreadable, unavailable)
    return rows_


def rows() -> list[Row]:
    golden = _Golden()
    return _guest_rows(golden) + _host_rows(golden) + _capability_rows(golden)


def _origins() -> list[Row]:
    """What both adapters take as the broker's origin."""
    good = (
        "https://broker.example.com",
        "https://broker.example.com:8443",
        "http://127.0.0.1:8080",
        "http://[::1]:8080",
        "http://localhost",
    )
    bad = (
        "https://Broker.example.com",
        "https://broker.example.com:443",
        "http://127.0.0.1:80",
        "https://broker.example.com/",
        "https://broker.example.com/inbox",
        "https://broker.example.com?a=1",
        "https://broker.example.com#a",
        "https://user:pass@broker.example.com",
        "https://broker.example.com ",
        "https://",
        "http://broker.example.com",
    )
    return [{"origin": origin, "ok": origin in good} for origin in (*good, *bad)]


def http_protocol_fixture() -> str:
    golden = _Golden()
    return document(
        {
            "origin": ORIGIN,
            "clockMs": CLOCK_MS,
            "sessionId": SESSION,
            "capabilityId": golden.capability_id.hex(),
            "link_secret_hex": golden.link_secret.hex(),
            "hostAuthorization": HOST_AUTH,
            "turnstilePass": TURNSTILE_PASS,
            "values": golden.values(),
            "registration": golden.registration(),
            "givens": _givens(golden.mac, golden.inbox_key_id),
            "rows": rows(),
            "origins": _origins(),
        }
    )
