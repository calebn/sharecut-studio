"""Studio's inbox cipher is suite 2, the only suite (#5268, #6557)."""

from __future__ import annotations

import json
import sys
import types
from dataclasses import replace
from pathlib import Path

import pytest
from tests.guest_inbox_suite2_cipher import Suite2Cipher, suite2_inputs

from podcast_mcp.engines.guest_inbox_ports import InboxCipherError
from podcast_mcp.engines.guest_inbox_seal import unwrap_content_key
from podcast_mcp.engines.guest_inbox_wire import SUITE_2, SuiteId, parse_header
from podcast_mcp.services.record.inbox import cipher as studio_cipher
from podcast_mcp.util.coded_error import HostSetupError

FIXTURES = Path(__file__).parent / "fixtures" / "guest_inbox"
SUITE2_VECTOR = json.loads((FIXTURES / "suite2_vector.json").read_text())


def test_studio_has_only_the_suite_2_cipher() -> None:
    assert Suite2Cipher().suite_id == SUITE_2
    assert not hasattr(studio_cipher, "Suite1Cipher")


def test_studio_refuses_a_header_of_another_suite_before_any_unwrap() -> None:
    g = suite2_inputs()
    header = parse_header(bytes.fromhex(SUITE2_VECTOR["header_hex"]))
    with pytest.raises(InboxCipherError, match="another cipher suite"):
        unwrap_content_key(
            Suite2Cipher(), replace(header, suite_id=SuiteId(1)), g.inbox_sk, "inbox"
        )


def test_studio_opens_the_suite_2_vector() -> None:
    g = suite2_inputs()
    cipher = Suite2Cipher()
    header = parse_header(bytes.fromhex(SUITE2_VECTOR["header_hex"]))
    for recipient, secret in (("inbox", g.inbox_sk), ("recovery", g.recovery_sk)):
        assert unwrap_content_key(cipher, header, secret, recipient) == g.ck


def test_a_tampered_ciphertext_or_wrap_is_a_cipher_error() -> None:
    g = suite2_inputs()
    cipher = Suite2Cipher()
    with pytest.raises(InboxCipherError):
        cipher.open(g.ck, b"\x00" * 12, b"", b"\x00" * 32)
    wrapped = cipher.wrap(g.public_keys.inbox_pk, b"info", g.ck)
    for offset in (0, 1100, len(wrapped) - 1):  # ML-KEM ciphertext, X25519 point, tag
        tampered = bytearray(wrapped)
        tampered[offset] ^= 1
        with pytest.raises(InboxCipherError):
            cipher.unwrap(g.inbox_sk, b"info", bytes(tampered))
    with pytest.raises(InboxCipherError):
        cipher.unwrap(g.inbox_sk, b"info", wrapped[:-1200])


def test_a_python_without_x_wing_is_a_setup_error(monkeypatch: pytest.MonkeyPatch) -> None:
    Suite2Cipher()  # skips outside CI where cryptography really lacks X-Wing
    import cryptography.hazmat.primitives as primitives

    old = types.SimpleNamespace(KEM=types.SimpleNamespace(X25519=object()))
    monkeypatch.setattr(primitives, "hpke", old)
    monkeypatch.setitem(sys.modules, "cryptography.hazmat.primitives.hpke", old)
    for build in (studio_cipher.Suite2Cipher, lambda: studio_cipher.xwing_public_key(b"\x00" * 32)):
        with pytest.raises(HostSetupError) as caught:
            build()
        assert caught.value.code == "inbox_no_xwing"


def test_a_backend_without_ml_kem_is_a_setup_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A from-source build against an OpenSSL without ML-KEM still defines the classes."""
    g = suite2_inputs()
    working = Suite2Cipher()
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives.asymmetric import mlkem

    def unsupported(_seed: bytes) -> object:
        raise UnsupportedAlgorithm("no ML-KEM in this backend")

    monkeypatch.setattr(mlkem.MLKEM768PrivateKey, "from_seed_bytes", unsupported)
    studio_cipher._backend_has_mlkem.cache_clear()
    try:
        for use in (
            studio_cipher.Suite2Cipher,
            lambda: studio_cipher.xwing_public_key(g.inbox_sk),
            lambda: working.wrap(g.public_keys.inbox_pk, b"info", g.ck),
            lambda: working.unwrap(g.inbox_sk, b"info", b"\x00" * 1168),
        ):
            with pytest.raises(HostSetupError) as caught:
                use()
            assert caught.value.code == "inbox_no_xwing"
    finally:
        monkeypatch.undo()
        studio_cipher._backend_has_mlkem.cache_clear()
