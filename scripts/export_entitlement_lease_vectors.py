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


class Vector(BaseModel):
    name: str
    protected: str
    payload: str
    signature: str
    now: int
    state: str
    access: tuple[str, ...] = ()
    """What each workspace grants, in payload order, when the lease is valid or in grace."""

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
    raw = base64.urlsafe_b64decode(signature + "==")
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
    """Leases a newer service may sign. Each stays valid."""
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
    raw_signature = base64.urlsafe_b64decode(good.signature + "==")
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
            ("exp before iat", claims(exp=IAT - 1)),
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
        *forged,
        _signed("unknown kid", "unknown_key", head=header(kid=OTHER_KID), seed=OTHER_SEED),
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
    return json.dumps(vectors().model_dump(), indent=2) + "\n"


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
