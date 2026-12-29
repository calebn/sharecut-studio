"""Verify the ShareCut account service's entitlement lease, offline.

A lease is a compact JWS (RFC 7515) signed with ES256. Its header is UTF-8 JSON with exactly
``alg``, ``typ`` and ``kid``; the caller supplies the public keys it pins, by ``kid``, as 65-byte
uncompressed P-256 points. So that an older build keeps working as the service grows, unknown
claims and workspace members are ignored, and a workspace whose ``access`` or ``ceiling`` this
build does not know reads as no access. A lease is a label that tells an offline host what to show. It is never a
credential: hosted services ask the account service on every request.

``cryptography`` is not available on iOS, so it is imported only when a lease is verified, and
a host without it gets ``LeaseState.NO_VERIFIER``.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

LEASE_ALG = "ES256"
LEASE_TYP = "sharecut-lease+jwt"
MAX_LEASE_CHARS = 16 * 1024
MAX_LIFETIME_SECONDS = 30 * 86_400
"""Longest ``exp - iat``."""
MAX_GRACE_SECONDS = 14 * 86_400
"""Longest ``grace_until - exp``."""
_EPOCH_SECONDS_LIMIT = 10**10
"""Year 2286. A time at or past it is not in seconds."""
_ACCESS = frozenset({"read_write", "read_only", "none"})
_CEILINGS = frozenset({"hybrid", "vault"})
_HEADER_KEYS = frozenset({"alg", "typ", "kid"})
_SIGNATURE_BYTES = 64
_POINT_BYTES = 65
_UNCOMPRESSED = 4


class LeaseState(StrEnum):
    VALID = "valid"
    GRACE = "grace"
    EXPIRED = "expired"
    UNKNOWN_KEY = "unknown_key"
    INVALID = "invalid"
    NO_VERIFIER = "no_verifier"
    ABSENT = "absent"


class _Claim(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore", strict=True)


WorkspaceId = Annotated[str, Field(pattern=r"^ws_[a-z2-7]{26}$")]
# Not a closed set: a new plan or reason must not invalidate the lease on an older build.
Label = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]


class ReadWriteWorkspace(_Claim):
    id: WorkspaceId
    access: Literal["read_write"]
    plan: Label
    ceiling: Literal["hybrid", "vault"]


class ReadOnlyWorkspace(_Claim):
    id: WorkspaceId
    access: Literal["read_only"]
    plan: Label
    why: Label


class NoAccessWorkspace(_Claim):
    id: WorkspaceId
    access: Literal["none"]
    why: Label


def _readable(workspace: object) -> object:
    """Read a workspace with an ``access`` or ``ceiling`` newer than this build as no access."""
    if not isinstance(workspace, dict):
        return workspace
    access, ceiling = workspace.get("access"), workspace.get("ceiling")
    unknown = isinstance(access, str) and (
        access not in _ACCESS
        or (access == "read_write" and isinstance(ceiling, str) and ceiling not in _CEILINGS)
    )
    if not unknown:
        return workspace
    return {"id": workspace.get("id"), "access": "none", "why": "unsupported"}


WorkspaceClaim = Annotated[
    ReadWriteWorkspace | ReadOnlyWorkspace | NoAccessWorkspace,
    Field(discriminator="access"),
    BeforeValidator(_readable),
]


class LeaseClaims(_Claim):
    """Times are Unix seconds. ``exp`` and ``grace_until`` are the first second past each."""

    sub: Annotated[str, Field(pattern=r"^acct_[a-z2-7]{26}$")]
    iat: Annotated[int, Field(ge=0)]
    exp: int
    grace_until: Annotated[int, Field(lt=_EPOCH_SECONDS_LIMIT)]
    workspaces: tuple[WorkspaceClaim, ...]

    @model_validator(mode="after")
    def _consistent(self) -> LeaseClaims:
        if not self.iat <= self.exp <= self.grace_until:
            raise ValueError("lease times must satisfy iat <= exp <= grace_until")
        if self.exp - self.iat > MAX_LIFETIME_SECONDS:
            raise ValueError("lease lives too long")
        if self.grace_until - self.exp > MAX_GRACE_SECONDS:
            raise ValueError("lease grace is too long")
        if len({workspace.id for workspace in self.workspaces}) != len(self.workspaces):
            raise ValueError("lease names a workspace twice")
        return self


@dataclass(frozen=True, slots=True)
class CurrentLease:
    """A lease whose claims apply."""

    state: Literal[LeaseState.VALID, LeaseState.GRACE]
    claims: LeaseClaims


@dataclass(frozen=True, slots=True)
class UnusableLease:
    """No claims apply, so the host works as Local."""

    state: Literal[
        LeaseState.EXPIRED,
        LeaseState.UNKNOWN_KEY,
        LeaseState.INVALID,
        LeaseState.NO_VERIFIER,
        LeaseState.ABSENT,
    ]


LeaseCheck = CurrentLease | UnusableLease


def _b64d(segment: str) -> bytes:
    """Decode one unpadded base64url segment, accepting only its canonical spelling."""
    raw = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    if base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") != segment:
        raise ValueError("not canonical unpadded base64url")
    return raw


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("duplicate JSON member")
    return found


def _json_object(raw: bytes) -> dict[str, object]:
    # Decoded here because json.loads would also guess UTF-16, UTF-32 or a BOM from bytes.
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)
    if not isinstance(value, dict):
        raise ValueError("not a JSON object")
    return value


def _header_kid(segment: str) -> str:
    header = _json_object(_b64d(segment))
    kid = header.get("kid")
    if (
        header.keys() != _HEADER_KEYS
        or header["alg"] != LEASE_ALG
        or header["typ"] != LEASE_TYP
        or not isinstance(kid, str)
    ):
        raise ValueError("not an entitlement lease header")
    return kid


def check_lease(token: str | None, public_keys: Mapping[str, bytes], *, now: float) -> LeaseCheck:
    """Say what *token* is worth at *now* against the pinned *public_keys*.

    Never raises for a bad token or a bad pinned key. A pinned key that is not an uncompressed
    P-256 point is not usable, so its ``kid`` reads as unknown.
    """
    if not token:
        return UnusableLease(LeaseState.ABSENT)
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
        from cryptography.hazmat.primitives.hashes import SHA256
    except ImportError:
        return UnusableLease(LeaseState.NO_VERIFIER)

    invalid = UnusableLease(LeaseState.INVALID)
    if len(token) > MAX_LEASE_CHARS or not token.isascii():
        return invalid
    try:
        header_b64, payload_b64, signature_b64 = token.split(".")
        kid = _header_kid(header_b64)
        signature = _b64d(signature_b64)
    except (ValueError, RecursionError):
        return invalid

    unknown_key = UnusableLease(LeaseState.UNKNOWN_KEY)
    point = public_keys.get(kid)
    if point is None or len(point) != _POINT_BYTES or point[0] != _UNCOMPRESSED:
        return unknown_key
    try:
        key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
    except ValueError:
        return unknown_key

    if len(signature) != _SIGNATURE_BYTES:
        return invalid
    r, s = (int.from_bytes(part, "big") for part in (signature[:32], signature[32:]))
    try:
        key.verify(
            encode_dss_signature(r, s),
            f"{header_b64}.{payload_b64}".encode("ascii"),
            ec.ECDSA(SHA256()),
        )
        payload = _b64d(payload_b64)
        _json_object(payload)
        claims = LeaseClaims.model_validate_json(payload)
    except (InvalidSignature, ValueError, RecursionError):
        return invalid

    if now < claims.exp:
        return CurrentLease(LeaseState.VALID, claims)
    if now < claims.grace_until:
        return CurrentLease(LeaseState.GRACE, claims)
    return UnusableLease(LeaseState.EXPIRED)
