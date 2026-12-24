"""Test-only suite 1 cipher (HPKE + AES-256-GCM from cryptography) and the golden inputs."""

from __future__ import annotations

import hashlib
import importlib
import os
import struct
from dataclasses import dataclass
from typing import Any

import pytest

from podcast_mcp.engines.guest_inbox_ports import InboxCipherError
from podcast_mcp.engines.guest_inbox_wire import (
    LABEL_INBOX_KEM,
    LABEL_RECOVERY_KEM,
    PCM_PART_BYTES,
    SUITE_1,
    WAV_HEADER_LEN,
    CapabilityId,
    EnvelopeId,
    InboxHeader,
    InboxManifest,
    Sha256,
    SuiteId,
    TakeRef,
    envelope_id_for,
    hkdf_sha256,
    key_id,
    link_root_for,
    link_secret_for,
    saved_commit_for,
    sha256,
    sign_manifest,
    take_ref_for,
)

HPKE_SKIP_REASON = (
    "cryptography lacks RFC 9180 HPKE (cryptography.hazmat.primitives.hpke); suite 1 vector skipped"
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


class ReferenceCipher:
    suite_id: SuiteId = SUITE_1

    def __init__(self) -> None:
        hpke = _hpke()
        self._suite = hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_256_GCM)

    def public_key(self, recipient_sk: bytes) -> bytes:
        return public_key_of(recipient_sk)

    def wrap(self, recipient_pk: bytes, info: bytes, ck: bytes) -> bytes:
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey

        key = X25519PublicKey.from_public_bytes(recipient_pk)
        return bytes(self._suite.encrypt(ck, key, info=info))

    def unwrap(self, recipient_sk: bytes, info: bytes, wrapped: bytes) -> bytes:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

        key = X25519PrivateKey.from_private_bytes(recipient_sk)
        try:
            return bytes(self._suite.decrypt(wrapped, key, info=info))
        except InvalidTag as exc:
            raise InboxCipherError("key wrap did not open") from exc

    def seal(self, ck: bytes, nonce: bytes, aad: bytes, pt: bytes) -> bytes:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        return AESGCM(ck).encrypt(nonce, pt, aad)

    def open(self, ck: bytes, nonce: bytes, aad: bytes, ct: bytes) -> bytes:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        try:
            return AESGCM(ck).decrypt(nonce, ct, aad)
        except InvalidTag as exc:
            raise InboxCipherError("ciphertext did not open") from exc


def public_key_of(secret_key: bytes) -> bytes:
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    return X25519PrivateKey.from_private_bytes(secret_key).public_key().public_bytes_raw()


def _seed(name: str) -> bytes:
    return hashlib.sha256(f"sharecut-guest-inbox-golden/{name}".encode()).digest()


@dataclass(frozen=True)
class GoldenInputs:
    recovery_seed: bytes
    link_secret: bytes
    inbox_sk: bytes
    recovery_sk: bytes
    ck: bytes
    take_ref: TakeRef
    capability_id: CapabilityId
    segment_index: int
    wav: bytes
    manifest: InboxManifest

    @property
    def inbox_pk(self) -> bytes:
        return public_key_of(self.inbox_sk)

    @property
    def recovery_pk(self) -> bytes:
        return public_key_of(self.recovery_sk)

    @property
    def pcm_parts(self) -> list[bytes]:
        pcm = self.wav[WAV_HEADER_LEN:]
        return [pcm[i : i + PCM_PART_BYTES] for i in range(0, len(pcm), PCM_PART_BYTES)]


def golden_inputs() -> GoldenInputs:
    pcm_len = 2 * PCM_PART_BYTES + 1000
    pcm = hashlib.shake_256(b"sharecut-guest-inbox-golden/pcm").digest(pcm_len)
    wav = wav_header(pcm_len) + pcm
    parts = [pcm[i : i + PCM_PART_BYTES] for i in range(0, pcm_len, PCM_PART_BYTES)]
    inbox_sk = hkdf_sha256(_seed("inbox_root"), LABEL_INBOX_KEM)
    recovery_seed = _seed("recovery_seed")
    capability_id = CapabilityId(_seed("capability_id")[:16])
    link_root = link_root_for(recovery_seed, key_id(public_key_of(inbox_sk)))
    link_secret = link_secret_for(link_root, capability_id, "p_1a2b3c4d")
    manifest = InboxManifest(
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
    return GoldenInputs(
        recovery_seed=recovery_seed,
        link_secret=link_secret,
        inbox_sk=inbox_sk,
        recovery_sk=hkdf_sha256(recovery_seed, LABEL_RECOVERY_KEM),
        ck=_seed("ck"),
        take_ref=take_ref_for(link_secret, manifest.session_id, manifest.take_index),
        capability_id=capability_id,
        segment_index=2,
        wav=wav,
        manifest=manifest,
    )


def golden_envelope_id(g: GoldenInputs) -> bytes:
    return envelope_id_for(g.link_secret, g.take_ref, g.segment_index, g.manifest.file_sha256)


def golden_saved_commit(g: GoldenInputs) -> bytes:
    return saved_commit_for(
        g.link_secret, EnvelopeId(golden_envelope_id(g)), g.manifest.file_sha256
    )


def signed_golden_manifest(g: GoldenInputs, header: InboxHeader) -> InboxManifest:
    return sign_manifest(g.link_secret, header, g.manifest)
