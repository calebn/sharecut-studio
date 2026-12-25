"""Suite 2 test helpers: Studio's cipher gated for tests, X-Wing by hand, and the golden inputs.

`Suite2Cipher` is Studio's own (`services/record/inbox/cipher.py`), which wraps through
cryptography's HPKE with the MLKEM768-X25519 (X-Wing) KEM; here it skips outside CI when that KEM
is missing. The functions below rebuild X-Wing and the RFC 9180 key schedule by hand from
ML-KEM-768, X25519 and SHA3-256, so a test can show the library's KEM is the X-Wing the browser
uses. Suite 2 is the only suite; there is no suite 1 cipher or vector.
"""

from __future__ import annotations

import hashlib
import hmac
import importlib
import os
import struct
from dataclasses import dataclass
from typing import Any

import pytest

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
    PCM_PART_BYTES,
    WAV_HEADER_LEN,
    XWING_ENC_LEN,
    CapabilityId,
    InboxManifest,
    Sha256,
    TakeRef,
    key_id,
    link_root_for,
    link_secret_for,
    sha256,
    take_ref_for,
)
from podcast_mcp.services.record.inbox.cipher import Suite2Cipher as StudioSuite2Cipher
from podcast_mcp.services.record.inbox.cipher import xwing_public_key as studio_public_key

_HKDF_SHA256 = 0x0001
_AES_256_GCM = 0x0002
HPKE_SUITE_ID = b"HPKE" + bytes.fromhex(f"{XWING_KEM_ID:04x}{_HKDF_SHA256:04x}{_AES_256_GCM:04x}")


HPKE_SKIP_REASON = (
    "cryptography lacks RFC 9180 HPKE (cryptography.hazmat.primitives.hpke); suite 2 tests skipped"
)
XWING_SKIP_REASON = (
    "cryptography lacks HPKE's X-Wing KEM (hpke.KEM.MLKEM768_X25519; pyproject requires >=48, "
    "the lock has 51.0.1); suite 2 tests skipped"
)


def wav_header(pcm_len: int) -> bytes:
    return (
        b"RIFF"
        + struct.pack("<I", 36 + pcm_len)
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, 48_000, 96_000, 2, 16)
        + b"data"
        + struct.pack("<I", pcm_len)
    )


def _hpke() -> Any:
    module = "cryptography.hazmat.primitives.hpke"
    if os.environ.get("CI"):
        return importlib.import_module(module)
    return pytest.importorskip(module, reason=HPKE_SKIP_REASON)


def _seed(name: str) -> bytes:
    return hashlib.sha256(f"sharecut-guest-inbox-golden/{name}".encode()).digest()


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
        pcm = self.wav[WAV_HEADER_LEN:]
        return [pcm[i : i + PCM_PART_BYTES] for i in range(0, len(pcm), PCM_PART_BYTES)]


def _golden_manifest(wav: bytes) -> InboxManifest:
    pcm = wav[WAV_HEADER_LEN:]
    parts = [pcm[i : i + PCM_PART_BYTES] for i in range(0, len(pcm), PCM_PART_BYTES)]
    return InboxManifest(
        kind="keeper",
        take_index=3,
        file_sha256=sha256(wav),
        join_offset_ms=1500,
        session_id="sess-golden.1",
        participant_id="p_1a2b3c4d",
        input_device="usb-mic_1",
        clipping="100-250,900-1000",
        clipping_truncated=True,
        part_sha256=tuple(Sha256(sha256(p)) for p in parts),
        origin_mac=b"\x00" * 32,
    )


def suite2_inputs() -> Suite2Inputs:
    """The golden take (three parts, the last short) under X-Wing keys from the golden root and
    recovery seed."""
    pcm_len = 2 * PCM_PART_BYTES + 1000
    pcm = hashlib.shake_256(b"sharecut-guest-inbox-golden/pcm").digest(pcm_len)
    wav = wav_header(pcm_len) + pcm
    manifest = _golden_manifest(wav)
    recovery_seed = _seed("recovery_seed")
    capability_id = CapabilityId(_seed("capability_id")[:16])
    inbox_root = _seed("inbox_root")
    inbox_sk = inbox_kem_seed(inbox_root)
    link_root = link_root_for(recovery_seed, key_id(xwing_public_key(inbox_sk)))
    link_secret = link_secret_for(link_root, capability_id, manifest.participant_id)
    return Suite2Inputs(
        inbox_root=inbox_root,
        recovery_seed=recovery_seed,
        inbox_sk=inbox_sk,
        recovery_sk=recovery_kem_seed(recovery_seed),
        link_secret=link_secret,
        capability_id=capability_id,
        take_ref=take_ref_for(link_secret, manifest.session_id, manifest.take_index),
        segment_index=2,
        ck=_seed("ck-suite-2"),
        wav=wav,
        manifest=manifest,
    )
