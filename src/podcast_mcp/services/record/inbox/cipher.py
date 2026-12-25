"""Studio's inbox cipher: suite 2 only, HPKE with the X-Wing KEM wraps the content key and
AES-256-GCM seals the content (#6557).

Studio opens no suite 1 envelope: its keys are X-Wing keys, so a suite 1 header names a key id
Studio never has and is never unwrapped. ``cryptography`` is imported where it is used, so the
package imports on a host without it. On a host without it, or whose backend lacks ML-KEM, building
the cipher or deriving a key raises ``HostSetupError`` (``inbox_no_xwing``).
"""

from __future__ import annotations

from functools import cache
from typing import Any

from podcast_mcp.engines.guest_inbox_ports import InboxCipherError
from podcast_mcp.engines.guest_inbox_suite2 import split_public_key, xwing_expand
from podcast_mcp.engines.guest_inbox_wire import SUITE_2, SuiteId
from podcast_mcp.util.coded_error import HostSetupError

_NO_XWING = (
    "the guest inbox needs cryptography 48 or later with ML-KEM (HPKE's X-Wing KEM); "
    "this Python's cryptography lacks it"
)


@cache
def _backend_has_mlkem() -> bool:
    """A wheel or build without ML-KEM still defines the classes; only using one tells."""
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives.asymmetric.mlkem import MLKEM768PrivateKey

    try:
        MLKEM768PrivateKey.from_seed_bytes(bytes(64))
    except UnsupportedAlgorithm:
        return False
    return True


def _hpke() -> Any:
    """cryptography's HPKE module, provided it has X-Wing and its backend has ML-KEM."""
    try:
        from cryptography.hazmat.primitives import hpke
        from cryptography.hazmat.primitives.asymmetric import mlkem  # noqa: F401
    except ImportError:
        raise HostSetupError(_NO_XWING, code="inbox_no_xwing") from None
    if not hasattr(hpke.KEM, "MLKEM768_X25519") or not _backend_has_mlkem():
        raise HostSetupError(_NO_XWING, code="inbox_no_xwing")
    return hpke


def _private_keys(seed: bytes) -> tuple[Any, Any]:
    _hpke()
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives.asymmetric.mlkem import MLKEM768PrivateKey
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    mlkem_seed, x25519_sk = xwing_expand(seed)
    try:
        mlkem = MLKEM768PrivateKey.from_seed_bytes(mlkem_seed)
    except UnsupportedAlgorithm:
        raise HostSetupError(_NO_XWING, code="inbox_no_xwing") from None
    return mlkem, X25519PrivateKey.from_private_bytes(x25519_sk)


def is_xwing_public_key(public_key: bytes) -> bool:
    """Whether *public_key* is a 1216-byte X-Wing key whose ML-KEM and X25519 halves load."""
    _hpke()
    from cryptography.hazmat.primitives.asymmetric.mlkem import MLKEM768PublicKey
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey

    try:
        pk_m, pk_x = split_public_key(public_key)
        MLKEM768PublicKey.from_public_bytes(pk_m)
        X25519PublicKey.from_public_bytes(pk_x)
    except ValueError:
        return False
    return True


def xwing_public_key(seed: bytes) -> bytes:
    """The 1216-byte X-Wing public key of a 32-byte X-Wing seed."""
    mlkem, x25519 = _private_keys(seed)
    return mlkem.public_key().public_bytes_raw() + x25519.public_key().public_bytes_raw()


class Suite2Cipher:
    """The ``InboxCipher`` port for suite 2. Secret keys are 32-byte X-Wing seeds."""

    suite_id: SuiteId = SUITE_2

    def __init__(self) -> None:
        hpke = _hpke()
        self._suite = hpke.Suite(
            hpke.KEM.MLKEM768_X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_256_GCM
        )

    def public_key(self, recipient_sk: bytes) -> bytes:
        return xwing_public_key(recipient_sk)

    def wrap(self, public_key: bytes, info: bytes, ck: bytes) -> bytes:
        from cryptography.hazmat.primitives.asymmetric.mlkem import MLKEM768PublicKey
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey

        hpke = _hpke()
        pk_m, pk_x = split_public_key(public_key)
        key = hpke.MLKEM768X25519PublicKey(
            MLKEM768PublicKey.from_public_bytes(pk_m), X25519PublicKey.from_public_bytes(pk_x)
        )
        return bytes(self._suite.encrypt(ck, key, info=info))

    def unwrap(self, recipient_sk: bytes, info: bytes, wrapped: bytes) -> bytes:
        from cryptography.exceptions import InvalidTag

        mlkem, x25519 = _private_keys(recipient_sk)
        key = _hpke().MLKEM768X25519PrivateKey(mlkem, x25519)
        try:
            return bytes(self._suite.decrypt(wrapped, key, info=info))
        except (InvalidTag, ValueError) as exc:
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
