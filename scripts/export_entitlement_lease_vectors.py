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


def encode_json(value: object) -> str:
    return b64(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def header(**changes: object) -> dict[str, object]:
    return {"alg": "ES256", "typ": "sharecut-lease+jwt", "kid": PINNED_KID} | changes


def workspace(letter: str, **fields: str) -> dict[str, str]:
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


def _signed(
    name: str,
    state: str,
    *,
    head: Mapping[str, object] | None = None,
    body: Mapping[str, object] | None = None,
    seed: str = PINNED_SEED,
    now: int = IAT,
) -> Vector:
    protected = encode_json(header() if head is None else head)
    payload = encode_json(claims() if body is None else body)
    return Vector(
        name=name,
        protected=protected,
        payload=payload,
        signature=sign(f"{protected}.{payload}", seed),
        now=now,
        state=state,
    )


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
    unsigned = encode_json(header(alg="none"))
    confused = encode_json(header(alg="HS256"))
    mac = hmac.new(public_point(PINNED_SEED), f"{confused}.{good.payload}".encode(), "sha256")
    forged = [
        good.model_copy(update={"name": name, "state": "invalid", **update})
        for name, update in (
            ("tampered payload", {"payload": raised}),
            ("tampered signature", {"signature": flipped}),
            ("empty signature", {"signature": ""}),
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
            ("unknown claim", claims(email="someone@example.test")),
            ("bad sub", claims(sub="someone")),
            (
                "read_only with a ceiling",
                claims(
                    workspaces=[
                        workspace(
                            "b", access="read_only", plan="pro", why="closing", ceiling="vault"
                        )
                    ]
                ),
            ),
            (
                "no access with a plan",
                claims(workspaces=[workspace("b", access="none", why="no_plan", plan="pro")]),
            ),
            (
                "unknown access",
                claims(workspaces=[workspace("b", access="admin", plan="pro")]),
            ),
            (
                "workspace twice",
                claims(workspaces=[workspace("b", access="none", why="no_plan")] * 2),
            ),
        )
    ]

    return [
        good,
        *edges,
        *forged,
        _signed("unknown kid", "unknown_key", head=header(kid=OTHER_KID), seed=OTHER_SEED),
        _signed("signed by another key under the pinned kid", "invalid", seed=OTHER_SEED),
        *bad_headers,
        *bad_claims,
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
