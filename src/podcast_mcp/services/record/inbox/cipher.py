"""Suite 1: RFC 9180 HPKE to X25519 wraps the content key, AES-256-GCM seals the content.

``cryptography`` is imported where it is used, so the package imports on a host without it.
"""

from __future__ import annotations

from typing import Any

from podcast_mcp.engines.guest_inbox_ports import InboxCipherError
from podcast_mcp.engines.guest_inbox_wire import SUITE_1, SuiteId


def _suite() -> Any:
    from cryptography.hazmat.primitives import hpke

    return hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_256_GCM)


def public_key_of(secret_key: bytes) -> bytes:
    """The raw X25519 public key of a raw secret key."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    return X25519PrivateKey.from_private_bytes(secret_key).public_key().public_bytes_raw()


class Suite1Cipher:
    """The ``InboxCipher`` port for suite 1."""

    suite_id: SuiteId = SUITE_1

    def public_key(self, recipient_sk: bytes) -> bytes:
        return public_key_of(recipient_sk)

    def wrap(self, public_key: bytes, info: bytes, ck: bytes) -> bytes:
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey

        key = X25519PublicKey.from_public_bytes(public_key)
        return bytes(_suite().encrypt(ck, key, info=info))

    def unwrap(self, recipient_sk: bytes, info: bytes, wrapped: bytes) -> bytes:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

        key = X25519PrivateKey.from_private_bytes(recipient_sk)
        try:
            return bytes(_suite().decrypt(wrapped, key, info=info))
        except InvalidTag as exc:
            raise InboxCipherError("key wrap did not open") from exc

    def seal(self, ck: bytes, nonce: bytes, context: bytes, pt: bytes) -> bytes:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        return AESGCM(ck).encrypt(nonce, pt, context)

    def open(self, ck: bytes, nonce: bytes, context: bytes, ct: bytes) -> bytes:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        try:
            return AESGCM(ck).decrypt(nonce, ct, context)
        except InvalidTag as exc:
            raise InboxCipherError("ciphertext did not open") from exc
