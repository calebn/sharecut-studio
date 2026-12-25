"""Sealing and opening of parts and manifests, and the golden vector (#5268, #6557)."""

from __future__ import annotations

import json
import struct
from dataclasses import replace
from pathlib import Path
from typing import Literal

import pytest
from tests.guest_inbox_fixtures import (
    WAV_THREE_PARTS,
    BindingCipher,
    make_manifest,
    plain_header,
)
from tests.guest_inbox_suite2_cipher import (
    HPKE_SKIP_REASON,
    Suite2Cipher,
    suite2_inputs,
    wav_header,
)

from podcast_mcp.engines.guest_inbox_ports import InboxCipherError
from podcast_mcp.engines.guest_inbox_seal import (
    make_header,
    open_manifest,
    open_part,
    seal_manifest,
    seal_part,
    unwrap_content_key,
)
from podcast_mcp.engines.guest_inbox_wire import (
    HEADER_LEN_2,
    PCM_PART_BYTES,
    WRAP_LEN_2,
    InboxHeader,
    InboxManifest,
    Sha256,
    encode_header,
    encode_manifest,
    envelope_id_for,
    header_hash,
    parse_header,
    saved_commit_for,
    saved_mac_for,
    sha256,
    sign_manifest,
    wrap_info,
)

VECTOR = Path(__file__).parent / "fixtures" / "guest_inbox" / "suite2_vector.json"
CK = b"k" * 32
SMALL_WAV = 44 + 10


def _small_parts() -> tuple[bytes, tuple[Sha256, ...]]:
    plaintext = bytes(range(10))
    return plaintext, (sha256(plaintext),)


def test_final_part_nonce_is_marked_and_positions_are_bound() -> None:
    header, cipher = plain_header(), BindingCipher()
    pcm = [b"\x07" * PCM_PART_BYTES, b"\x08" * PCM_PART_BYTES, b"\x09"]
    digests = tuple(sha256(p) for p in pcm)
    sealed = [seal_part(cipher, CK, header, seq, p, digests) for seq, p in enumerate(pcm)]
    assert [n[-1] for n in cipher.nonces] == [0, 0, 1]
    assert [n[7:11] for n in cipher.nonces] == [struct.pack(">I", s) for s in range(3)]
    assert sum(len(c) for c in sealed) == WAV_THREE_PARTS - 44 + 3 * 16
    assert open_part(cipher, CK, header, 0, sealed[0], digests) == pcm[0]
    with pytest.raises(InboxCipherError):
        open_part(cipher, CK, header, 1, sealed[0], digests)
    with pytest.raises(InboxCipherError):
        open_part(cipher, CK, replace(header, segment_index=9), 0, sealed[0], digests)


def test_seal_part_refuses_plaintext_outside_its_digest() -> None:
    header = plain_header(SMALL_WAV)
    plaintext, digests = _small_parts()
    cipher = BindingCipher()
    sealed = seal_part(cipher, CK, header, 0, plaintext, digests)
    forged = bytes(10)
    with pytest.raises(InboxCipherError):
        seal_part(cipher, CK, header, 0, forged, digests)
    wrong = (sha256(b"other"),)
    with pytest.raises(InboxCipherError):
        open_part(cipher, CK, header, 0, sealed, wrong)
    assert open_part(cipher, CK, header, 0, sealed, digests) == plaintext


def test_rebuilt_header_changes_the_body_key() -> None:
    plaintext, digests = _small_parts()
    first = plain_header(SMALL_WAV)
    second = replace(first, wrap_inbox=b"\x05" * WRAP_LEN_2)
    cipher = BindingCipher()
    seal_part(cipher, CK, first, 0, plaintext, digests)
    seal_part(cipher, CK, second, 0, plaintext, digests)
    assert cipher.keys[0] != cipher.keys[1]
    assert CK not in cipher.keys
    again = BindingCipher()
    seal_part(again, CK, first, 0, plaintext, digests)
    assert again.keys == [cipher.keys[0]]
    changed = bytes(range(1, 11))
    other_digest = BindingCipher()
    seal_part(other_digest, CK, first, 0, changed, (sha256(changed),))
    assert other_digest.keys[0] != cipher.keys[0]


def test_two_manifests_never_share_a_keystream() -> None:
    cipher = Suite2Cipher()
    header = plain_header(SMALL_WAV)
    one = replace(make_manifest(header), input_device="a")
    two = replace(make_manifest(header), input_device="b")
    sealed_one = seal_manifest(cipher, CK, header, one)
    sealed_two = seal_manifest(cipher, CK, header, two)
    assert len(sealed_one) == len(sealed_two)
    body_one, body_two = sealed_one[32:-16], sealed_two[32:-16]
    plain_xor = bytes(a ^ b for a, b in zip(_plain(one), _plain(two), strict=True))
    assert bytes(a ^ b for a, b in zip(body_one, body_two, strict=True)) != plain_xor
    assert seal_manifest(cipher, CK, header, one) == sealed_one
    assert open_manifest(cipher, CK, header, sealed_one) == one
    assert open_manifest(cipher, CK, header, sealed_two) == two


def _plain(manifest: InboxManifest) -> bytes:
    return encode_manifest(manifest)


def test_manifest_open_checks_salt_and_header() -> None:
    cipher = BindingCipher()
    header = plain_header(SMALL_WAV)
    manifest = make_manifest(header)
    sealed = seal_manifest(cipher, CK, header, manifest)
    assert open_manifest(cipher, CK, header, sealed) == manifest
    tampered = bytes([sealed[0] ^ 1]) + sealed[1:]
    with pytest.raises(InboxCipherError):
        open_manifest(cipher, CK, header, tampered)
    with pytest.raises(InboxCipherError):
        open_manifest(cipher, CK, replace(header, segment_index=3), sealed)
    with pytest.raises(InboxCipherError):
        open_manifest(cipher, CK, header, sealed[:40])


def test_two_attempts_have_distinct_header_hashes() -> None:
    first = plain_header()
    second = plain_header(wraps=b"\x09")
    assert first.envelope_id == second.envelope_id
    assert header_hash(first) != header_hash(second)


def _golden_header(cipher: Suite2Cipher) -> InboxHeader:
    g = suite2_inputs()
    envelope_id = envelope_id_for(
        g.link_secret, g.take_ref, g.segment_index, g.manifest.file_sha256
    )
    return make_header(
        cipher,
        g.ck,
        envelope_id=envelope_id,
        capability_id=g.capability_id,
        take_ref=g.take_ref,
        segment_index=g.segment_index,
        wav_byte_length=len(g.wav),
        saved_commit=saved_commit_for(g.link_secret, envelope_id, g.manifest.file_sha256),
        inbox_pk=g.public_keys.inbox_pk,
        recovery_pk=g.public_keys.recovery_pk,
    )


def test_golden_vector() -> None:
    cipher = Suite2Cipher()
    vector = json.loads(VECTOR.read_text())
    g = suite2_inputs()
    header = parse_header(bytes.fromhex(vector["header_hex"]))
    assert len(bytes.fromhex(vector["header_hex"])) == HEADER_LEN_2
    assert encode_header(header).hex() == vector["header_hex"]
    expected = envelope_id_for(g.link_secret, g.take_ref, g.segment_index, g.manifest.file_sha256)
    assert header.envelope_id == expected
    assert header.saved_commit == saved_commit_for(
        g.link_secret, header.envelope_id, g.manifest.file_sha256
    )
    assert wrap_info(header).hex() == vector["wrap_info_hex"]
    recipients: list[tuple[Literal["inbox", "recovery"], bytes]] = [
        ("inbox", g.inbox_sk),
        ("recovery", g.recovery_sk),
    ]
    for recipient, sk in recipients:
        assert unwrap_content_key(cipher, header, sk, recipient) == g.ck

    manifest = sign_manifest(g.link_secret, header, g.manifest)
    assert manifest.origin_mac.hex() == vector["origin_mac_hex"]
    saved = saved_mac_for(g.link_secret, header.envelope_id, manifest.file_sha256)
    assert saved.hex() == vector["saved_mac_hex"]
    assert sha256(saved) == header.saved_commit

    digests = manifest.part_sha256
    sealed = [seal_part(cipher, g.ck, header, i, p, digests) for i, p in enumerate(g.pcm_parts)]
    assert [sha256(c).hex() for c in sealed] == vector["part_ciphertext_sha256_hex"]
    assert [len(c) for c in sealed] == vector["part_ciphertext_lengths"]
    assert seal_manifest(cipher, g.ck, header, manifest).hex() == vector["manifest_ciphertext_hex"]

    opened = [open_part(cipher, g.ck, header, i, ct, digests) for i, ct in enumerate(sealed)]
    pcm = b"".join(opened)
    assert sha256(wav_header(len(pcm)) + pcm).hex() == vector["file_sha256_hex"]
    assert vector["file_sha256_hex"] == manifest.file_sha256.hex()
    sealed_manifest = bytes.fromhex(vector["manifest_ciphertext_hex"])
    assert open_manifest(cipher, g.ck, header, sealed_manifest) == manifest


def test_fresh_header_wraps_open_with_both_keys() -> None:
    cipher = Suite2Cipher()
    g = suite2_inputs()
    vector = json.loads(VECTOR.read_text())
    fresh = _golden_header(cipher)
    assert wrap_info(fresh).hex() == vector["wrap_info_hex"]
    assert len(fresh.wrap_inbox) == len(fresh.wrap_recovery) == WRAP_LEN_2
    recipients: list[tuple[Literal["inbox", "recovery"], bytes]] = [
        ("inbox", g.inbox_sk),
        ("recovery", g.recovery_sk),
    ]
    for recipient, sk in recipients:
        assert unwrap_content_key(cipher, fresh, sk, recipient) == g.ck
    with pytest.raises(InboxCipherError):
        unwrap_content_key(cipher, fresh, g.recovery_sk, "inbox")


def test_hpke_skip_reason_is_stated() -> None:
    assert "HPKE" in HPKE_SKIP_REASON
