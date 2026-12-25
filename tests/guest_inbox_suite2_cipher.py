"""Suite 2 test helpers: Studio's cipher gated for tests, X-Wing by hand, and golden inputs.

`Suite2Cipher` is Studio's own (`services/record/inbox/cipher.py`), which wraps through
cryptography's HPKE with the MLKEM768-X25519 (X-Wing) KEM; here it skips outside CI when that KEM
is missing. The functions below rebuild X-Wing and the RFC 9180 key schedule by hand from
ML-KEM-768, X25519 and SHA3-256, so a test can show the library's KEM is the X-Wing the browser
uses.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass
from typing import Any

import pytest
from tests.guest_inbox_reference_cipher import _hpke, _seed, golden_inputs

from podcast_mcp.engines.guest_inbox_suite2 import (
    XWING_KEM_ID,
    PublicKeys,
    inbox_kem_seed,
    recovery_kem_seed,
    split_ciphertext,
    split_public_key,
    xwing_combine,
    xwing_expand,
)
from podcast_mcp.engines.guest_inbox_wire import (
    XWING_ENC_LEN,
    CapabilityId,
    InboxManifest,
    TakeRef,
    key_id,
    link_root_for,
    link_secret_for,
    take_ref_for,
)
from podcast_mcp.services.record.inbox.cipher import Suite2Cipher as StudioSuite2Cipher
from podcast_mcp.services.record.inbox.cipher import xwing_public_key as studio_public_key

_HKDF_SHA256 = 0x0001
_AES_256_GCM = 0x0002
HPKE_SUITE_ID = b"HPKE" + bytes.fromhex(f"{XWING_KEM_ID:04x}{_HKDF_SHA256:04x}{_AES_256_GCM:04x}")


XWING_SKIP_REASON = (
    "cryptography lacks HPKE's X-Wing KEM (hpke.KEM.MLKEM768_X25519; pyproject requires >=48, "
    "the lock has 51.0.1); suite 2 tests skipped"
)


def _xwing_hpke() -> Any:
    """cryptography's HPKE module, provided it has X-Wing; skipped otherwise, failed in CI."""
    hpke = _hpke()
    if not hasattr(hpke.KEM, "MLKEM768_X25519"):
        if os.environ.get("CI"):
            raise AssertionError(XWING_SKIP_REASON)
        pytest.skip(XWING_SKIP_REASON)
    return hpke


def _keys(seed: bytes) -> tuple[Any, Any]:
    _xwing_hpke()
    from cryptography.hazmat.primitives.asymmetric.mlkem import MLKEM768PrivateKey
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    mlkem_seed, x25519_sk = xwing_expand(seed)
    return (
        MLKEM768PrivateKey.from_seed_bytes(mlkem_seed),
        X25519PrivateKey.from_private_bytes(x25519_sk),
    )


def xwing_public_key(seed: bytes) -> bytes:
    """Studio's X-Wing public key of a seed, skipped where cryptography lacks X-Wing."""
    _xwing_hpke()
    return studio_public_key(seed)


def xwing_decapsulate(seed: bytes, ciphertext: bytes) -> bytes:
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey

    mlkem, x25519 = _keys(seed)
    ct_m, ct_x = split_ciphertext(ciphertext)
    pk_x = x25519.public_key().public_bytes_raw()
    ss_x = x25519.exchange(X25519PublicKey.from_public_bytes(ct_x))
    return xwing_combine(mlkem.decapsulate(ct_m), ss_x, ct_x, pk_x)


def xwing_encapsulate(public_key: bytes) -> tuple[bytes, bytes]:
    """A random encapsulation, built from the parts: returns `(ciphertext, shared secret)`."""
    from cryptography.hazmat.primitives.asymmetric.mlkem import MLKEM768PublicKey
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey

    pk_m, pk_x = split_public_key(public_key)
    ss_m, ct_m = MLKEM768PublicKey.from_public_bytes(pk_m).encapsulate()
    ephemeral = X25519PrivateKey.generate()
    ct_x = ephemeral.public_key().public_bytes_raw()
    ss_x = ephemeral.exchange(X25519PublicKey.from_public_bytes(pk_x))
    return ct_m + ct_x, xwing_combine(ss_m, ss_x, ct_x, pk_x)


def _labeled_extract(salt: bytes, label: bytes, ikm: bytes) -> bytes:
    return hmac.new(salt, b"HPKE-v1" + HPKE_SUITE_ID + label + ikm, hashlib.sha256).digest()


def _labeled_expand(prk: bytes, label: bytes, info: bytes, size: int) -> bytes:
    labeled = size.to_bytes(2, "big") + b"HPKE-v1" + HPKE_SUITE_ID + label + info
    out, block, counter = b"", b"", 1
    while len(out) < size:
        block = hmac.new(prk, block + labeled + bytes([counter]), hashlib.sha256).digest()
        out, counter = out + block, counter + 1
    return out[:size]


def hpke_open_by_hand(seed: bytes, info: bytes, wrapped: bytes) -> bytes:
    """RFC 9180 base mode, single shot, rebuilt from the X-Wing shared secret."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    enc, ct = wrapped[:XWING_ENC_LEN], wrapped[XWING_ENC_LEN:]
    shared = xwing_decapsulate(seed, enc)
    context = (
        b"\x00"
        + _labeled_extract(b"", b"psk_id_hash", b"")
        + _labeled_extract(b"", b"info_hash", info)
    )
    secret = _labeled_extract(shared, b"secret", b"")
    key = _labeled_expand(secret, b"key", context, 32)
    nonce = _labeled_expand(secret, b"base_nonce", context, 12)
    return AESGCM(key).decrypt(nonce, ct, b"")


class Suite2Cipher(StudioSuite2Cipher):
    """Studio's suite 2 cipher, skipped outside CI where cryptography lacks X-Wing."""

    def __init__(self) -> None:
        _xwing_hpke()
        super().__init__()


@dataclass(frozen=True)
class Suite2Inputs:
    inbox_root: bytes
    recovery_seed: bytes
    inbox_sk: bytes
    recovery_sk: bytes
    link_secret: bytes
    capability_id: CapabilityId
    take_ref: TakeRef
    segment_index: int
    ck: bytes
    wav: bytes
    manifest: InboxManifest

    @property
    def public_keys(self) -> PublicKeys:
        return PublicKeys(xwing_public_key(self.inbox_sk), xwing_public_key(self.recovery_sk))

    @property
    def pcm_parts(self) -> list[bytes]:
        return golden_inputs().pcm_parts


def suite2_inputs() -> Suite2Inputs:
    """The suite 1 golden take and seed, under suite 2 keys from the same root and seed."""
    g = golden_inputs()
    inbox_root = _seed("inbox_root")
    inbox_sk = inbox_kem_seed(inbox_root)
    link_root = link_root_for(g.recovery_seed, key_id(xwing_public_key(inbox_sk)))
    link_secret = link_secret_for(link_root, g.capability_id, g.manifest.participant_id)
    return Suite2Inputs(
        inbox_root=inbox_root,
        recovery_seed=g.recovery_seed,
        inbox_sk=inbox_sk,
        recovery_sk=recovery_kem_seed(g.recovery_seed),
        link_secret=link_secret,
        capability_id=g.capability_id,
        take_ref=take_ref_for(link_secret, g.manifest.session_id, g.manifest.take_index),
        segment_index=g.segment_index,
        ck=_seed("ck-suite-2"),
        wav=g.wav,
        manifest=g.manifest,
    )
