"""Studio's suite 1 cipher and the test reference cipher read each other and the vector (#5268)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.guest_inbox_reference_cipher import ReferenceCipher, golden_inputs

from podcast_mcp.engines.guest_inbox_ports import InboxCipherError
from podcast_mcp.engines.guest_inbox_seal import (
    open_manifest,
    open_part,
    seal_manifest,
    seal_part,
    unwrap_content_key,
)
from podcast_mcp.engines.guest_inbox_wire import SUITE_1, parse_header, wrap_info
from podcast_mcp.services.record.inbox.cipher import Suite1Cipher, public_key_of

VECTOR = json.loads(
    (Path(__file__).parent / "fixtures" / "guest_inbox" / "suite1_vector.json").read_text()
)


@pytest.mark.parametrize("cipher", [Suite1Cipher(), ReferenceCipher()], ids=["studio", "reference"])
def test_the_golden_vector_opens(cipher: Suite1Cipher | ReferenceCipher) -> None:
    g = golden_inputs()
    header = parse_header(bytes.fromhex(VECTOR["header_hex"]))
    for recipient, secret in (("inbox", g.inbox_sk), ("recovery", g.recovery_sk)):
        assert unwrap_content_key(cipher, header, secret, recipient) == g.ck
    manifest = open_manifest(cipher, g.ck, header, bytes.fromhex(VECTOR["manifest_ciphertext_hex"]))
    assert manifest.file_sha256 == g.manifest.file_sha256
    for seq, plain in enumerate(g.pcm_parts):
        sealed = seal_part(cipher, g.ck, header, seq, plain, manifest.part_sha256)
        assert open_part(cipher, g.ck, header, seq, sealed, manifest.part_sha256) == plain


def test_each_cipher_opens_what_the_other_seals() -> None:
    g = golden_inputs()
    header = parse_header(bytes.fromhex(VECTOR["header_hex"]))
    studio, reference = Suite1Cipher(), ReferenceCipher()
    assert studio.suite_id == SUITE_1
    assert public_key_of(g.inbox_sk) == g.inbox_pk
    for sealer, opener in ((studio, reference), (reference, studio)):
        wrapped = sealer.wrap(g.inbox_pk, wrap_info(header), g.ck)
        assert opener.unwrap(g.inbox_sk, wrap_info(header), wrapped) == g.ck
        sealed = seal_manifest(sealer, g.ck, header, g.manifest)
        assert open_manifest(opener, g.ck, header, sealed) == g.manifest


def test_a_tampered_ciphertext_or_wrap_is_a_cipher_error() -> None:
    g = golden_inputs()
    cipher = Suite1Cipher()
    with pytest.raises(InboxCipherError):
        cipher.open(g.ck, b"\x00" * 12, b"", b"\x00" * 32)
    with pytest.raises(InboxCipherError):
        cipher.unwrap(g.inbox_sk, b"info", b"\x01" * 80)
