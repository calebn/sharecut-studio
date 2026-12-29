#!/usr/bin/env python3
"""Write the entitlement lease vectors the public verifier and the account service share.

Usage:
  python3 scripts/export_entitlement_lease_vectors.py          # rewrite the vector file
  python3 scripts/export_entitlement_lease_vectors.py --check  # fail when it is stale

The signing keys are test keys that anyone can derive: the private scalar is
``SHA-256(seed) mod (n - 1) + 1``, where ``n`` is the P-256 group order. Signatures use RFC 6979
deterministic ECDSA, so the file is reproducible byte for byte. Each case is stored as the three
parts of a flattened JWS; the compact token is ``protected.payload.signature``.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "fixtures" / "entitlement_lease" / "vectors.json"

PINNED_KID = "test-lease-1"
PINNED_SEED = "sharecut entitlement lease test signer 1"
OTHER_KID = "test-lease-2"
OTHER_SEED = "sharecut entitlement lease test signer 2"
_P256_ORDER = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551

IAT = 1_800_000_000
EXP = IAT + 30 * 86_400
GRACE_UNTIL = EXP + 14 * 86_400
LENGTH_CAP = 16 * 1024
HEADER_CAP = 512


class Vector(BaseModel):
    name: str
    protected: str
    payload: str
    signature: str
    now: int
    state: str
    access: tuple[str, ...] = ()
    """What each workspace grants, in payload order, when the lease is valid or in grace."""
    public_points: dict[str, str] | None = None
    """Pinned keys that replace the file's ``public_points`` for this case."""

    @property
    def token(self) -> str:
        return f"{self.protected}.{self.payload}.{self.signature}"


class VectorFile(BaseModel):
    seeds: dict[str, str]
    public_points: dict[str, str]
    """The pinned keys, as base64url 65-byte uncompressed points, by ``kid``."""
    cases: list[Vector]


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def unb64(segment: str) -> bytes:
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))


def signing_key(seed: str) -> ec.EllipticCurvePrivateKey:
    scalar = int.from_bytes(hashlib.sha256(seed.encode()).digest()) % (_P256_ORDER - 1) + 1
    return ec.derive_private_key(scalar, ec.SECP256R1())


def public_point(seed: str) -> bytes:
    return (
        signing_key(seed).public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    )


def sign(signing_input: str, seed: str = PINNED_SEED) -> str:
    der = signing_key(seed).sign(
        signing_input.encode("ascii"), ec.ECDSA(SHA256(), deterministic_signing=True)
    )
    r, s = decode_dss_signature(der)
    return b64(r.to_bytes(32) + s.to_bytes(32))


def encode_json(value: object, *, prefix: bytes = b"", encoding: str = "utf-8") -> str:
    return b64(prefix + json.dumps(value, sort_keys=True, separators=(",", ":")).encode(encoding))


def header(**changes: object) -> dict[str, object]:
    return {"alg": "ES256", "typ": "sharecut-lease+jwt", "kid": PINNED_KID} | changes


def workspace(letter: str, **fields: object) -> dict[str, object]:
    return {"id": f"ws_{letter * 26}"} | fields


def claims(**changes: object) -> dict[str, object]:
    return {
        "sub": "acct_" + "a" * 26,
        "iat": IAT,
        "exp": EXP,
        "grace_until": GRACE_UNTIL,
        "workspaces": [
            workspace("b", access="read_write", plan="creator", ceiling="hybrid"),
            workspace("c", access="read_only", plan="pro", why="lapsed"),
            workspace("d", access="none", why="no_plan"),
        ],
    } | changes


_ACCESS = ("read_write", "read_only", "none")


def high_s(signature: str) -> str:
    """The other valid spelling of *signature* that has ``s`` above ``n / 2``."""
    raw = unb64(signature)
    s = int.from_bytes(raw[32:])
    return b64(raw[:32] + max(s, _P256_ORDER - s).to_bytes(32))


def _signed(
    name: str,
    state: str,
    *,
    head: Mapping[str, object] | None = None,
    body: Mapping[str, object] | None = None,
    seed: str = PINNED_SEED,
    now: int = IAT,
    access: tuple[str, ...] | None = None,
    head_prefix: bytes = b"",
    head_encoding: str = "utf-8",
) -> Vector:
    protected = encode_json(
        header() if head is None else head, prefix=head_prefix, encoding=head_encoding
    )
    payload = encode_json(claims() if body is None else body)
    return _sealed(name, state, protected, payload, seed=seed, now=now, access=access)


def _sealed(
    name: str,
    state: str,
    protected: str,
    payload: str,
    *,
    seed: str = PINNED_SEED,
    now: int = IAT,
    access: tuple[str, ...] | None = None,
) -> Vector:
    return Vector(
        name=name,
        protected=protected,
        payload=payload,
        signature=sign(f"{protected}.{payload}", seed),
        now=now,
        state=state,
        access=(_ACCESS if access is None else access) if state in ("valid", "grace") else (),
    )


def _forward_compatible() -> list[Vector]:
    writable = workspace("b", access="read_write", plan="creator", ceiling="hybrid")
    pro = {"access": "read_write", "plan": "pro"}

    def with_workspaces(name: str, *others: dict[str, object], access: tuple[str, ...]) -> Vector:
        body = claims(workspaces=[writable, *others])
        return _signed(name, "valid", body=body, access=("read_write", *access))

    return [
        _signed("unknown claim", "valid", body=claims(email="someone@example.test")),
        with_workspaces(
            "unknown workspace member",
            workspace("c", **pro, ceiling="vault", hot_limit_bytes=1),
            access=("read_write",),
        ),
        with_workspaces(
            "read_only with a ceiling",
            workspace("c", access="read_only", plan="pro", why="closing", ceiling="vault"),
            access=("read_only",),
        ),
        with_workspaces(
            "read_only with an unknown ceiling stays read_only",
            workspace("c", access="read_only", plan="pro", why="closing", ceiling="archive"),
            access=("read_only",),
        ),
        with_workspaces(
            "no access with a plan",
            workspace("c", access="none", why="no_plan", plan="pro"),
            access=("none",),
        ),
        with_workspaces(
            "new hyphenated plan and why",
            workspace("c", access="read_only", plan="pro-annual", why="past-due"),
            workspace("d", access="none", why="account_hold"),
            access=("read_only", "none"),
        ),
        with_workspaces(
            "unknown access degrades that workspace",
            workspace("c", access="admin", plan="pro"),
            workspace("d", access="read_only", plan="pro", why="lapsed"),
            access=("none", "read_only"),
        ),
        with_workspaces(
            "unknown ceiling degrades that workspace",
            workspace("c", **pro, ceiling="archive"),
            workspace("d", **pro, ceiling="vault"),
            access=("none", "read_write"),
        ),
    ]


def _time_bounds() -> list[Vector]:
    limit = 10**10

    def timed(name: str, state: str, iat: int, lifetime: int, grace: int) -> Vector:
        body = claims(iat=iat, exp=iat + lifetime, grace_until=iat + lifetime + grace)
        return _signed(name, state, body=body, now=iat)

    month, fortnight = EXP - IAT, GRACE_UNTIL - EXP
    last = limit - month - fortnight - 1
    return [
        timed("lifetime one second under the limit", "valid", IAT, month - 1, fortnight),
        timed("lifetime one second over the limit", "invalid", IAT, month + 1, fortnight),
        timed("grace one second under the limit", "valid", IAT, month, fortnight - 1),
        timed("grace one second over the limit", "invalid", IAT, month, fortnight + 1),
        timed("latest time in epoch seconds", "valid", last, month, fortnight),
        timed("one second past epoch seconds", "invalid", last + 1, month, fortnight),
        timed("times in milliseconds", "invalid", IAT * 1000, month * 1000, fortnight * 1000),
        timed("issued in milliseconds", "invalid", IAT * 1000, month, fortnight),
    ]


def _claim_rules() -> list[Vector]:
    def one(name: str, state: str, entry: dict[str, object], *access: str) -> Vector:
        return _signed(name, state, body=claims(workspaces=[entry]), access=access)

    writable: dict[str, object] = {"access": "read_write", "plan": "pro", "ceiling": "vault"}
    lapsed: dict[str, object] = {"access": "read_only", "plan": "pro", "why": "lapsed"}
    closed: dict[str, object] = {"access": "none", "why": "no_plan"}
    labels = (
        ("read_write plan", writable, "plan"),
        ("read_only plan", lapsed, "plan"),
        ("read_only why", lapsed, "why"),
        ("no access why", closed, "why"),
    )
    cases = []
    for label, fields, member in labels:
        without = {key: value for key, value in fields.items() if key != member}
        cases.append(one(f"missing {label}", "invalid", workspace("b", **without)))
        for flaw, value in (
            ("with a capital", "Past_Due"),
            ("starting with a digit", "1pro"),
            ("with a trailing mark", "pro!"),
            ("of 33 characters", "p" * 33),
            ("null", None),
        ):
            entry = workspace("b", **fields | {member: value})
            cases.append(one(f"{label} {flaw}", "invalid", entry))
    for flaw, value in (
        ("starting with a capital", "Pro"),
        ("with a later capital", "pRo"),
        ("starting with an underscore", "_pro"),
        ("starting with a hyphen", "-pro"),
        ("with a dot", "pro.v2"),
        ("with a space", "pro v2"),
    ):
        entry = workspace("b", **writable | {"plan": value})
        cases.append(one(f"read_write plan {flaw}", "invalid", entry))
    cases.append(
        one(
            "plan of one character",
            "valid",
            workspace("b", **writable | {"plan": "p"}),
            "read_write",
        )
    )
    for access, fields in (("read_write", writable), ("read_only", lapsed), ("no access", closed)):
        cases.append(one(f"{access} without a workspace id", "invalid", dict(fields)))
        for flaw, value in (("null", None), ("short", "ws_short")):
            cases.append(one(f"{access} workspace id {flaw}", "invalid", {"id": value} | fields))
    longest = "p" + "a1_-" * 7 + "a1_"
    cases.append(
        one(
            "plan and why of 32 characters",
            "valid",
            workspace("b", access="read_only", plan=longest, why=longest),
            "read_only",
        )
    )
    cases.append(
        one(
            "missing ceiling",
            "invalid",
            workspace("b", access="read_write", plan="pro"),
        )
    )
    cases.append(one("ceiling null", "invalid", workspace("b", **writable | {"ceiling": None})))
    cases.append(
        one("ceiling not a string", "invalid", workspace("b", **writable | {"ceiling": 5}))
    )
    unsaid = workspace("b", plan="pro", ceiling="archive", why="no_plan")
    cases.append(one("missing access", "invalid", unsaid))
    cases.append(one("unknown access without a workspace id", "invalid", {"access": "admin"}))

    tail = "a" * 25
    for flaw, suffix in (
        ("with a 0", f"{tail}0"),
        ("with a 1", f"{tail}1"),
        ("with an 8", f"{tail}8"),
        ("with a 9", f"{tail}9"),
        ("of 25 characters", tail),
        ("of 27 characters", f"{tail}aa"),
    ):
        entry = {"id": f"ws_{suffix}"} | closed
        cases.append(one(f"workspace id {flaw}", "invalid", entry))
        cases.append(_signed(f"sub {flaw}", "invalid", body=claims(sub=f"acct_{suffix}")))
    full = "a" * 26
    newline = f"ws_{full}\n"
    cases.append(one("workspace id with a newline", "invalid", {"id": newline} | closed))
    cases.append(_signed("sub with a newline", "invalid", body=claims(sub=f"acct_{full}\n")))
    for access, fields, member in (("read_write", writable, "plan"), ("no access", closed, "why")):
        entry = workspace("b", **fields | {member: "pro\n"})
        cases.append(one(f"{access} {member} with a newline", "invalid", entry))
    stray = {"id": f"x_ws_{full}"} | closed
    cases.append(one("workspace id with text before it", "invalid", stray))
    cases.append(_signed("sub with text before it", "invalid", body=claims(sub=f"x_acct_{full}")))
    digits = "234567" + "z" * 20
    cases.append(
        _signed(
            "ids with every base32 digit",
            "valid",
            body=claims(sub=f"acct_{digits}", workspaces=[{"id": f"ws_{digits}"} | closed]),
            access=("none",),
        )
    )
    for member in ("sub", "iat", "grace_until", "workspaces"):
        body = claims()
        del body[member]
        cases.append(_signed(f"missing {member}", "invalid", body=body))
    for member in ("sub", "iat", "exp", "grace_until", "workspaces"):
        cases.append(_signed(f"{member} null", "invalid", body=claims(**{member: None})))
    return cases


def _time_order() -> list[Vector]:
    early = {"exp": 100, "grace_until": 200}
    return [
        _signed("read before iat", "valid", now=IAT - 86_400),
        _signed("read a year before iat", "valid", now=IAT - 365 * 86_400),
        _signed("iat at the epoch", "valid", body=claims(iat=0, **early), now=0),
        _signed("iat before the epoch", "invalid", body=claims(iat=-1, **early), now=0),
        _signed("exp equal to iat", "grace", body=claims(exp=IAT, grace_until=IAT + 5)),
        _signed("grace_until equal to exp", "expired", body=claims(grace_until=EXP), now=EXP),
    ]


def _lease_of_length(name: str, state: str, length: int, kid: str = PINNED_KID) -> Vector:
    empty = len(json.dumps(claims(pad=""), separators=(",", ":")))
    # Unpadded base64 never has a length of 1 mod 4, so a space in the header shifts it off.
    for space in (b"", b" ", b"  "):
        protected = encode_json(header(kid=kid), prefix=space)
        room = length - len(f"{protected}..{b64(bytes(64))}")
        if room % 4 != 1:
            break
    payload = encode_json(claims(pad="a" * (room * 3 // 4 - empty)))
    vector = _sealed(name, state, protected, payload)
    assert len(vector.token) == length
    return vector


def _flip_unused_bit(segment: str) -> str:
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    assert len(segment) % 4
    return segment[:-1] + alphabet[alphabet.index(segment[-1]) ^ 1]


def _spellings(good: Vector) -> list[Vector]:
    protected = encode_json(header(), prefix=b" " * (len(good.protected) % 4 == 0))
    payload = encode_json(claims(pad="")) if len(good.payload) % 4 == 0 else good.payload
    standard = good.signature.translate(str.maketrans("-_", "+/"))
    assert standard != good.signature
    respelled = [
        good.model_copy(update={"name": name, "state": "invalid", "access": (), **update})
        for name, update in (
            ("padded signature", {"signature": good.signature + "=="}),
            ("signature with an unused bit set", {"signature": _flip_unused_bit(good.signature)}),
            ("signature in standard base64", {"signature": standard}),
            ("newline after the signature", {"signature": good.signature + "\n"}),
        )
    ]
    return [
        _sealed("padded header", "invalid", protected + "=" * (-len(protected) % 4), good.payload),
        _sealed("padded payload", "invalid", good.protected, payload + "=" * (-len(payload) % 4)),
        _sealed(
            "header with an unused bit set",
            "invalid",
            _flip_unused_bit(protected),
            good.payload,
        ),
        _sealed(
            "payload with an unused bit set",
            "invalid",
            good.protected,
            _flip_unused_bit(payload),
        ),
        *respelled,
    ]


_HEAD = json.dumps(header(), separators=(",", ":"))
_BODY = json.dumps(claims(), separators=(",", ":"))


def _signed_json(
    name: str, state: str, *, head: str | bytes = _HEAD, body: str | bytes = _BODY
) -> Vector:
    protected, payload = (
        b64(part.encode() if isinstance(part, str) else part) for part in (head, body)
    )
    return _sealed(name, state, protected, payload)


def _with_extra_claim(value: str) -> str:
    return f'{{"x":{value},{_BODY[1:]}'


def _ambiguous_json() -> list[Vector]:
    return [
        _signed_json("duplicate header member", "invalid", head='{"alg":"none",' + _HEAD[1:]),
        _signed_json("duplicate claim", "invalid", body='{"exp":0,' + _BODY[1:]),
        _signed_json(
            "duplicate claim spelled with an escape", "invalid", body='{"\\u0065xp":0,' + _BODY[1:]
        ),
        _signed_json(
            "duplicate workspace member",
            "invalid",
            body=_BODY.replace('"access":"none"', '"access":"read_write","access":"none"'),
        ),
        _signed_json(
            "duplicate member inside an ignored claim",
            "invalid",
            body=_with_extra_claim('[{"a":1,"a":1}]'),
        ),
        _signed_json("header not an object", "invalid", head="[]"),
        _signed_json("payload not an object", "invalid", body="[]"),
        _signed_json("payload with a BOM", "invalid", body="\ufeff" + _BODY),
    ]


def _json_dialect() -> list[Vector]:
    refused = [
        _signed_json(f"{constant} in an ignored claim", "invalid", body=_with_extra_claim(constant))
        for constant in ("NaN", "Infinity", "-Infinity")
    ]
    refused += [
        _signed_json(
            f"exp written {flaw}", "invalid", body=_BODY.replace(f'"exp":{EXP}', f'"exp":{text}')
        )
        for flaw, text in (
            ("with a zero fraction", f"{EXP}.0"),
            ("with an exponent", f"{EXP // 1000}e3"),
            ("as a huge exponent", "1e999"),
        )
    ]
    refused += [
        _signed_json(name, "invalid", body=body)
        for name, body in (
            (
                "NaN in a workspace member",
                _BODY.replace('"why":"no_plan"', '"why":"no_plan","x":NaN'),
            ),
            ("number with a leading zero", _with_extra_claim("01")),
            ("raw tab inside a string", _with_extra_claim('"\t"')),
            ("form feed after the payload", _BODY + "\f"),
            ("trailing comma", _BODY[:-1] + ",}"),
            ("comment in the payload", "/**/" + _BODY),
            ("second value after the payload", _BODY + "{}"),
            (
                "invalid UTF-8 in an ignored claim",
                _with_extra_claim('"?"').encode().replace(b"?", b"\xff"),
            ),
        )
    ]
    refused += [
        _signed_json(name, "invalid", head=head)
        for name, head in (
            ("NaN as the kid", _HEAD.replace(f'"{PINNED_KID}"', "NaN")),
            (
                "invalid UTF-8 in the kid",
                _HEAD.encode().replace(PINNED_KID.encode(), b"test-lease-\xff"),
            ),
        )
    ]
    accepted = [
        _signed_json(name, "valid", body=body)
        for name, body in (
            ("huge exponents in ignored claims", _with_extra_claim("[1e999,-1e999]")),
            ("twenty digit integer in an ignored claim", _with_extra_claim("1" * 20)),
            ("ignored claim nested 64 deep", _with_extra_claim("[" * 63 + "]" * 63)),
            ("surrogate pair escape in an ignored claim", _with_extra_claim('"\\ud83d\\ude00"')),
            ("fraction in an ignored claim", _with_extra_claim('{"exp":1.5e3}')),
            ("__proto__ as an ignored member", _with_extra_claim('{"__proto__":1}')),
            ("JSON whitespace around the payload", f" \t\r\n{_BODY} \t\r\n"),
        )
    ]
    return refused + accepted


def _degrade_order() -> list[Vector]:
    writable = workspace("b", access="read_write", plan="creator", ceiling="hybrid")
    ceiling: dict[str, object] = {"access": "read_write", "ceiling": "archive"}
    access: dict[str, object] = {"access": "admin"}

    def beside(name: str, state: str, *others: dict[str, object]) -> Vector:
        body = claims(workspaces=[writable, *others])
        degraded = ("read_write", *("none" for _ in others))
        return _signed(name, state, body=body, access=degraded)

    degraded = [
        beside(name, "valid", workspace("c", **fields))
        for name, fields in (
            ("unknown ceiling with no plan", ceiling),
            ("unknown ceiling with a malformed plan", ceiling | {"plan": "pro.v2"}),
            ("unknown ceiling with a null plan", ceiling | {"plan": None}),
            ("unknown ceiling with a plan that is not a string", ceiling | {"plan": 5}),
            ("unknown ceiling with a malformed why", ceiling | {"why": "Past_Due"}),
            ("empty ceiling", ceiling | {"ceiling": "", "plan": "pro"}),
            ("unknown access with no plan", access),
            ("unknown access with a malformed plan", access | {"plan": "pro.v2"}),
            ("unknown access with a plan that is not a string", access | {"plan": 5}),
            ("unknown access with a malformed why", access | {"why": None}),
            ("unknown access with a ceiling that is not a string", access | {"ceiling": 5}),
            ("empty access", {"access": ""}),
        )
    ]
    checked = [
        beside(name, "invalid", workspace("c", **fields))
        for name, fields in (
            ("null access beside an unknown ceiling", ceiling | {"access": None, "plan": "pro"}),
            (
                "read_only with an unknown ceiling and no plan",
                {"access": "read_only", "why": "lapsed", "ceiling": "archive"},
            ),
            (
                "read_only with an unknown ceiling and no why",
                {"access": "read_only", "plan": "pro", "ceiling": "archive"},
            ),
            ("no access with an unknown ceiling and no why", {"access": "none", "ceiling": "x"}),
        )
    ]
    unknown = workspace("c", **ceiling)
    lapsed = workspace("c", access="read_only", plan="pro", why="lapsed")
    return [
        *degraded,
        *checked,
        beside("unknown ceiling without a workspace id", "invalid", ceiling),
        beside(
            "unknown ceiling with a short workspace id", "invalid", ceiling | {"id": "ws_short"}
        ),
        beside(
            "unknown ceiling does not excuse the next workspace",
            "invalid",
            unknown,
            workspace("d", access="none"),
        ),
        beside("two degraded workspaces with one id", "invalid", unknown, workspace("c", **access)),
        beside("degraded and known workspaces with one id", "invalid", lapsed, unknown),
    ]


def _state_precedence() -> list[Vector]:
    def stranger(
        name: str,
        state: str,
        head: Mapping[str, object] | None = None,
        body: Mapping[str, object] | None = None,
        now: int = IAT,
    ) -> Vector:
        head = header(kid=OTHER_KID, **(head or {}))
        return _signed(name, state, head=head, body=body, seed=OTHER_SEED, now=now)

    good = stranger("unknown kid", "unknown_key")
    raw = unb64(good.signature)
    edited = [
        good.model_copy(update={"name": f"unknown kid with {flaw}", "state": state, **update})
        for flaw, state, update in (
            ("a padded signature", "invalid", {"signature": good.signature + "=="}),
            (
                "an unused signature bit set",
                "invalid",
                {"signature": _flip_unused_bit(good.signature)},
            ),
            ("a fourth part", "invalid", {"signature": good.signature + ".x"}),
            ("an empty signature", "unknown_key", {"signature": ""}),
            ("a 63 byte signature", "unknown_key", {"signature": b64(raw[:63])}),
            ("a zero r", "unknown_key", {"signature": b64(bytes(32) + raw[32:])}),
            ("a padded payload", "unknown_key", {"payload": good.payload + "="}),
        )
    ]
    off_curve = {PINNED_KID: b64(b"\x04" * 65)}
    pinned = _signed("valid", "valid")
    unusable = [
        pinned.model_copy(
            update={
                "name": f"unusable pinned key with {flaw}",
                "state": state,
                "access": (),
                "signature": signature,
                "public_points": off_curve,
            }
        )
        for flaw, state, signature in (
            ("a padded signature", "invalid", pinned.signature + "=="),
            ("a 63 byte signature", "unknown_key", b64(unb64(pinned.signature)[:63])),
        )
    ]
    return [
        good,
        *edited,
        *unusable,
        stranger("unknown kid with a wrong typ", "invalid", head={"typ": "JWT"}),
        stranger("unknown kid with alg none", "invalid", head={"alg": "none"}),
        stranger("unknown kid with an extra header field", "invalid", head={"crit": []}),
        stranger("unknown kid with claims that are not valid", "unknown_key", body={}),
        stranger("unknown kid past grace_until", "unknown_key", now=GRACE_UNTIL),
        _lease_of_length(
            "unknown kid with an over-long token", "invalid", LENGTH_CAP + 1, kid=OTHER_KID
        ),
        _signed(
            "another key's signature past grace_until", "invalid", seed=OTHER_SEED, now=GRACE_UNTIL
        ),
        _signed(
            "claims not valid and past grace_until",
            "invalid",
            body=claims(sub="x"),
            now=GRACE_UNTIL,
        ),
        *(
            _signed(f"kid {name}", "unknown_key", head=header(kid=kid))
            for name, kid in (("empty", ""), ("named like an object property", "constructor"))
        ),
    ]


def _header_lengths() -> list[Vector]:
    """A header padded with spaces, which JSON allows, to sit on the header cap."""
    compact = unb64(encode_json(header()))
    size = HEADER_CAP * 3 // 4

    def padded(name: str, state: str, length: int) -> Vector:
        return _sealed(name, state, b64(compact.ljust(length)), encode_json(claims()))

    return [
        padded("header exactly at the header cap", "valid", size),
        padded("header one byte over the header cap", "invalid", size + 1),
        _sealed(
            "deeply nested header over the header cap",
            "invalid",
            b64(b"[" * 11_000),
            encode_json(claims()),
        ),
    ]


def _signature_lengths() -> list[Vector]:
    good = _signed("65 byte signature with a zero before s", "invalid")
    raw = unb64(good.signature)
    padded = good.model_copy(update={"signature": b64(raw[:32] + b"\0" + raw[32:])})
    for nonce in range(10_000):
        short = _signed("63 byte signature with s stripped", "invalid", body=claims(nonce=nonce))
        raw = unb64(short.signature)
        if raw[32] == 0:
            break
    else:
        raise RuntimeError("no signature with a leading zero in s")
    stripped = short.model_copy(update={"signature": b64(raw[:32] + raw[33:])})
    return [padded, stripped]


def _other_pinned_points(good: Vector) -> list[Vector]:
    point = public_point(PINNED_SEED)
    parity = point[-1] & 1
    return [
        good.model_copy(
            update={
                "name": f"pinned key {name}",
                "state": "unknown_key",
                "access": (),
                "public_points": {PINNED_KID: b64(other)},
            }
        )
        for name, other in (
            ("empty", b""),
            ("compressed", bytes([2 + parity]) + point[1:33]),
            ("in hybrid form", bytes([6 + parity]) + point[1:]),
            ("with a trailing byte", point + b"\0"),
            ("off the curve", b"\x04" * 65),
        )
    ]


def _cases() -> list[Vector]:
    good = _signed("valid", "valid")
    edges = [
        _signed(name, state, now=now)
        for name, state, now in (
            ("one second before exp", "valid", EXP - 1),
            ("at exp", "grace", EXP),
            ("one second after exp", "grace", EXP + 1),
            ("one second before grace_until", "grace", GRACE_UNTIL - 1),
            ("at grace_until", "expired", GRACE_UNTIL),
            ("one second after grace_until", "expired", GRACE_UNTIL + 1),
        )
    ]

    raised = encode_json(
        claims(workspaces=[workspace("d", access="read_write", plan="pro", ceiling="vault")])
    )
    flipped = ("A" if good.signature[0] != "A" else "B") + good.signature[1:]
    raw_signature = unb64(good.signature)
    unsigned = encode_json(header(alg="none"))
    confused = encode_json(header(alg="HS256"))
    mac = hmac.new(public_point(PINNED_SEED), f"{confused}.{good.payload}".encode(), "sha256")
    forged = [
        good.model_copy(update={"name": name, "state": "invalid", "access": (), **update})
        for name, update in (
            ("tampered payload", {"payload": raised}),
            ("tampered signature", {"signature": flipped}),
            ("empty signature", {"signature": ""}),
            ("63 byte signature", {"signature": b64(raw_signature[:63])}),
            ("65 byte signature", {"signature": b64(raw_signature + b"\0")}),
            ("zero r", {"signature": b64(bytes(32) + raw_signature[32:])}),
            ("zero s", {"signature": b64(raw_signature[:32] + bytes(32))}),
            ("alg none", {"protected": unsigned, "signature": ""}),
            ("HS256 with the public key", {"protected": confused, "signature": b64(mac.digest())}),
        )
    ]

    bad_headers = [
        _signed(name, "invalid", head=head)
        for name, head in (
            ("alg none with a real signature", header(alg="none")),
            ("extra header field", header(crit=["exp"])),
            ("embedded key", header(jwk={"kty": "EC"})),
            ("missing typ", {"alg": "ES256", "kid": PINNED_KID}),
            ("wrong typ", header(typ="JWT")),
            ("typ with text after it", header(typ="sharecut-lease+jwt2")),
            ("alg that sorts before ES256", header(alg="ES255")),
            ("kid not a string", header(kid=1)),
        )
    ]

    without_exp = claims()
    del without_exp["exp"]
    bad_claims = [
        _signed(name, "invalid", body=body)
        for name, body in (
            ("missing exp", without_exp),
            ("exp as a string", claims(exp=str(EXP))),
            ("exp as a float", claims(exp=EXP + 0.5)),
            ("exp before iat", claims(exp=IAT - 1, grace_until=IAT + 5)),
            ("grace_until before exp", claims(grace_until=EXP - 1)),
            ("bad sub", claims(sub="someone")),
            ("uppercase sub", claims(sub="acct_" + "A" * 26)),
            (
                "workspace id in another case",
                claims(
                    workspaces=[
                        workspace("b", access="none", why="no_plan"),
                        workspace("B", access="none", why="no_plan"),
                    ]
                ),
            ),
            ("workspace not an object", claims(workspaces=["ws_" + "b" * 26])),
            ("access not a string", claims(workspaces=[workspace("b", access=1)])),
            (
                "bad id beside an unknown access",
                claims(workspaces=[{"id": "ws_short", "access": "admin"}]),
            ),
            (
                "workspace twice",
                claims(workspaces=[workspace("b", access="none", why="no_plan")] * 2),
            ),
        )
    ]

    return [
        good,
        good.model_copy(update={"name": "high-S signature", "signature": high_s(good.signature)}),
        *edges,
        *_forward_compatible(),
        *_time_bounds(),
        *_time_order(),
        *_claim_rules(),
        _lease_of_length("exactly at the length cap", "valid", LENGTH_CAP),
        _lease_of_length("one character over the length cap", "invalid", LENGTH_CAP + 1),
        *_header_lengths(),
        *forged,
        *_signature_lengths(),
        *_spellings(good),
        *_ambiguous_json(),
        *_json_dialect(),
        *_degrade_order(),
        *_other_pinned_points(good),
        *_state_precedence(),
        _signed(
            "payload outside ASCII under an unknown kid",
            "invalid",
            head=header(kid=OTHER_KID),
            seed=OTHER_SEED,
        ).model_copy(update={"payload": "é"}),
        _signed("signed by another key under the pinned kid", "invalid", seed=OTHER_SEED),
        *bad_headers,
        *bad_claims,
        _signed("header with a BOM", "invalid", head_prefix=b"\xef\xbb\xbf"),
        _signed("header in UTF-16", "invalid", head_encoding="utf-16"),
    ]


def vectors() -> VectorFile:
    return VectorFile(
        seeds={PINNED_KID: PINNED_SEED, OTHER_KID: OTHER_SEED},
        public_points={PINNED_KID: b64(public_point(PINNED_SEED))},
        cases=_cases(),
    )


def render() -> str:
    return json.dumps(vectors().model_dump(exclude_none=True), indent=2) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail when the vector file is stale")
    args = parser.parse_args(argv)
    expected = render()
    if args.check:
        if not OUT.is_file() or OUT.read_text(encoding="utf-8") != expected:
            print(f"{OUT.relative_to(ROOT)} is stale; run {Path(__file__).name}")
            return 1
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(expected, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
