"""Suite 2 of the guest inbox: X-Wing keys, the pinned public keys and their checks (#6557).

Suite 2 is RFC 9180 HPKE base mode, single shot, with the X-Wing KEM (ML-KEM-768 plus X25519,
draft-connolly-cfrg-xwing-kem, HPKE KEM id 0x647A), HKDF-SHA256 and AES-256-GCM. This module is
stdlib only: the seed expansion and the combiner are spelled out here so both languages and the
tests share one definition, while ML-KEM, X25519 and HPKE come through the cipher port.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass

from podcast_mcp.engines.guest_inbox_wire import (
    LABEL_INBOX_KEM_2,
    LABEL_RECOVERY_KEM_2,
    RECOVERY_SEED_LEN,
    SUITE_2,
    XWING_ENC_LEN,
    XWING_PK_LEN,
    CapabilityId,
    PinnedLinkFragment,
    Sha256,
    as_bytes,
    encode_fragment,
    fixed_bytes,
    hkdf_sha256,
    sha256,
)
from podcast_mcp.util.coded_error import CodedValueError

MINT_SUITE = SUITE_2
XWING_KEM_ID = 0x647A
XWING_LABEL = b"\\.//^\\"
XWING_SEED_LEN = 32
MLKEM768_PK_LEN = 1184
MLKEM768_CT_LEN = 1088
MLKEM768_SEED_LEN = 64
X25519_LEN = 32
PUBLIC_KEYS_LEN = 2 * XWING_PK_LEN


def _refuse(code: str, message: str) -> CodedValueError:
    return CodedValueError(message, code=code)


def inbox_kem_seed(inbox_root: bytes) -> bytes:
    """The X-Wing decapsulation key (a 32-byte seed) of the inbox recipient."""
    return hkdf_sha256(fixed_bytes(inbox_root, 32, "inbox_root"), LABEL_INBOX_KEM_2)


def recovery_kem_seed(recovery_seed: bytes) -> bytes:
    """The X-Wing decapsulation key of the recovery recipient, from the recovery code's seed."""
    seed = fixed_bytes(recovery_seed, RECOVERY_SEED_LEN, "recovery_seed")
    return hkdf_sha256(seed, LABEL_RECOVERY_KEM_2)


def xwing_expand(seed: bytes) -> tuple[bytes, bytes]:
    """X-Wing key expansion: SHAKE256(seed, 96) gives the ML-KEM-768 seed `d || z` and the
    X25519 secret key."""
    expanded = hashlib.shake_256(fixed_bytes(seed, XWING_SEED_LEN, "X-Wing seed")).digest(96)
    return expanded[:MLKEM768_SEED_LEN], expanded[MLKEM768_SEED_LEN:]


def xwing_combine(ss_m: bytes, ss_x: bytes, ct_x: bytes, pk_x: bytes) -> bytes:
    """The X-Wing combiner: SHA3-256(ss_M || ss_X || ct_X || pk_X || XWingLabel)."""
    parts = (
        fixed_bytes(ss_m, 32, "ss_M"),
        fixed_bytes(ss_x, 32, "ss_X"),
        fixed_bytes(ct_x, X25519_LEN, "ct_X"),
        fixed_bytes(pk_x, X25519_LEN, "pk_X"),
    )
    return hashlib.sha3_256(b"".join(parts) + XWING_LABEL).digest()


def split_public_key(public_key: bytes) -> tuple[bytes, bytes]:
    """`pk_M || pk_X`: the ML-KEM-768 encapsulation key, then the X25519 point."""
    raw = fixed_bytes(public_key, XWING_PK_LEN, "X-Wing public key")
    return raw[:MLKEM768_PK_LEN], raw[MLKEM768_PK_LEN:]


def split_ciphertext(ciphertext: bytes) -> tuple[bytes, bytes]:
    """`ct_M || ct_X`: the ML-KEM-768 ciphertext, then the ephemeral X25519 point."""
    raw = fixed_bytes(ciphertext, XWING_ENC_LEN, "X-Wing ciphertext")
    return raw[:MLKEM768_CT_LEN], raw[MLKEM768_CT_LEN:]


@dataclass(frozen=True)
class PublicKeys:
    """Both suite 2 recipients. Studio registers them with the capability; the broker hands them
    to the guest, who checks them against the link fragment's pins before any use."""

    inbox_pk: bytes
    recovery_pk: bytes


def encode_public_keys(keys: PublicKeys) -> bytes:
    return fixed_bytes(keys.inbox_pk, XWING_PK_LEN, "inbox_pk") + fixed_bytes(
        keys.recovery_pk, XWING_PK_LEN, "recovery_pk"
    )


def parse_public_keys(raw: bytes | bytearray | memoryview) -> PublicKeys:
    data = as_bytes(raw, "inbox_bad_keys")
    if len(data) != PUBLIC_KEYS_LEN:
        raise _refuse("inbox_bad_keys", "public keys must be 2432 bytes")
    return PublicKeys(data[:XWING_PK_LEN], data[XWING_PK_LEN:])


def pin_fragment(link_secret: bytes, capability_id: CapabilityId, keys: PublicKeys) -> str:
    """What Studio mints: a version 2 fragment pinning both keys. Kept here so minting stays
    suite 2 only."""
    encode_public_keys(keys)
    return encode_fragment(
        PinnedLinkFragment(
            link_secret=link_secret,
            capability_id=capability_id,
            inbox_pk_sha256=sha256(keys.inbox_pk),
            recovery_pk_sha256=sha256(keys.recovery_pk),
        )
    )


def _pin_matches(pin: Sha256, public_key: bytes) -> bool:
    return hmac.compare_digest(pin, sha256(public_key))


def checked_public_keys(
    fragment: PinnedLinkFragment, raw: bytes | bytearray | memoryview
) -> PublicKeys:
    """The keys an untrusted source returned, refused unless each hashes to its pin."""
    keys = parse_public_keys(raw)
    if not (
        _pin_matches(fragment.inbox_pk_sha256, keys.inbox_pk)
        and _pin_matches(fragment.recovery_pk_sha256, keys.recovery_pk)
    ):
        raise _refuse("inbox_key_pin_mismatch", "public keys do not match the link")
    return keys
