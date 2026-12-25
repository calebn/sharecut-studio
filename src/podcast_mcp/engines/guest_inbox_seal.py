"""Seal and open envelope headers, parts and manifests through the cipher port (#5268)."""

from __future__ import annotations

import hmac
from dataclasses import replace
from typing import Literal

from podcast_mcp.engines.guest_inbox_ports import InboxCipher, InboxCipherError
from podcast_mcp.engines.guest_inbox_wire import (
    SALT_LEN,
    TAG_LEN,
    CapabilityId,
    EnvelopeId,
    InboxHeader,
    InboxManifest,
    Sha256,
    TakeRef,
    body_key_for,
    encode_manifest,
    header_hash,
    key_id,
    known_suite,
    manifest_key_for,
    manifest_nonce,
    manifest_salt_for,
    parse_manifest,
    part_bounds,
    part_ciphertext_len,
    part_nonce,
    public_key_len,
    sha256,
    wrap_info,
    wrap_len,
)
from podcast_mcp.util.coded_error import CodedValueError


def make_header(
    cipher: InboxCipher,
    ck: bytes,
    *,
    envelope_id: EnvelopeId,
    capability_id: CapabilityId,
    take_ref: TakeRef,
    segment_index: int,
    wav_byte_length: int,
    saved_commit: Sha256,
    inbox_pk: bytes,
    recovery_pk: bytes,
) -> InboxHeader:
    # The suite is the cipher's, which must be a known suite (suite 2, the only one), and both
    # keys must be keys of that suite: a key that is not an X-Wing key never gets a wrap.
    suite = known_suite(cipher.suite_id)
    blank = b"\x00" * wrap_len(suite)
    for public_key in (inbox_pk, recovery_pk):
        if not isinstance(public_key, bytes) or len(public_key) != public_key_len(suite):
            raise CodedValueError("keys are not keys of this suite", code="inbox_unknown_suite")
    draft = InboxHeader(
        envelope_id=envelope_id,
        capability_id=capability_id,
        take_ref=take_ref,
        segment_index=segment_index,
        wav_byte_length=wav_byte_length,
        inbox_key_id=key_id(inbox_pk),
        recovery_key_id=key_id(recovery_pk),
        saved_commit=saved_commit,
        wrap_inbox=blank,
        wrap_recovery=blank,
        suite_id=suite,
    )
    info = wrap_info(draft)
    return replace(
        draft,
        wrap_inbox=cipher.wrap(inbox_pk, info, ck),
        wrap_recovery=cipher.wrap(recovery_pk, info, ck),
    )


def unwrap_content_key(
    cipher: InboxCipher,
    header: InboxHeader,
    recipient_sk: bytes,
    recipient: Literal["inbox", "recovery"],
) -> bytes:
    if cipher.suite_id != header.suite_id:
        raise InboxCipherError("the header is of another cipher suite")
    # An X-Wing secret is 32 untyped bytes (its seed), so the secret is held to the header by
    # its public key: another recipient's key, or one that is not an X-Wing key, never reaches
    # unwrap.
    expected = header.inbox_key_id if recipient == "inbox" else header.recovery_key_id
    public_key = cipher.public_key(recipient_sk)
    size = public_key_len(header.suite_id)
    if (
        not isinstance(public_key, bytes)
        or len(public_key) != size
        or key_id(public_key) != expected
    ):
        raise InboxCipherError("the secret key is not this header's recipient key")
    wrapped = header.wrap_inbox if recipient == "inbox" else header.wrap_recovery
    return cipher.unwrap(recipient_sk, wrap_info(header), wrapped)


def _digest_at(digests: tuple[Sha256, ...], header: InboxHeader, seq: int) -> Sha256:
    if len(digests) != header.part_count:
        raise InboxCipherError("part digests do not match the header")
    part_bounds(header.wav_byte_length, seq)
    return digests[seq]


def seal_part(
    cipher: InboxCipher,
    ck: bytes,
    header: InboxHeader,
    seq: int,
    plaintext: bytes,
    part_sha256: tuple[Sha256, ...],
) -> bytes:
    expected = _digest_at(part_sha256, header, seq)
    start, end = part_bounds(header.wav_byte_length, seq)
    if len(plaintext) != end - start or sha256(plaintext) != expected:
        raise InboxCipherError("part plaintext does not match its digest")
    hash_of_header = header_hash(header)
    key = body_key_for(ck, hash_of_header, part_sha256)
    nonce = part_nonce(seq, seq == header.part_count - 1)
    return cipher.seal(key, nonce, hash_of_header, plaintext)


def open_part(
    cipher: InboxCipher,
    ck: bytes,
    header: InboxHeader,
    seq: int,
    ciphertext: bytes,
    part_sha256: tuple[Sha256, ...],
) -> bytes:
    expected = _digest_at(part_sha256, header, seq)
    if len(ciphertext) != part_ciphertext_len(header.wav_byte_length, seq):
        raise InboxCipherError("part ciphertext has the wrong length")
    hash_of_header = header_hash(header)
    key = body_key_for(ck, hash_of_header, part_sha256)
    nonce = part_nonce(seq, seq == header.part_count - 1)
    plaintext = cipher.open(key, nonce, hash_of_header, ciphertext)
    if sha256(plaintext) != expected:
        raise InboxCipherError("part plaintext does not match its digest")
    return plaintext


def seal_manifest(
    cipher: InboxCipher, ck: bytes, header: InboxHeader, manifest: InboxManifest
) -> bytes:
    body = encode_manifest(manifest)
    hash_of_header = header_hash(header)
    salt = manifest_salt_for(ck, hash_of_header, body)
    key = manifest_key_for(ck, hash_of_header, salt)
    return salt + cipher.seal(key, manifest_nonce(), hash_of_header, body)


def open_manifest(
    cipher: InboxCipher, ck: bytes, header: InboxHeader, sealed: bytes
) -> InboxManifest:
    if len(sealed) < SALT_LEN + TAG_LEN:
        raise InboxCipherError("manifest ciphertext is too short")
    salt, ciphertext = sealed[:SALT_LEN], sealed[SALT_LEN:]
    hash_of_header = header_hash(header)
    key = manifest_key_for(ck, hash_of_header, salt)
    body = cipher.open(key, manifest_nonce(), hash_of_header, ciphertext)
    if not hmac.compare_digest(salt, manifest_salt_for(ck, hash_of_header, body)):
        raise InboxCipherError("manifest salt does not match its content")
    return parse_manifest(body, header.part_count)
