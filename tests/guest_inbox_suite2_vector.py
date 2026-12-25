"""Builds `suite2_vector.json`, the golden envelope and X-Wing vectors both languages check (#6557).

Suite 2 is the only suite, so this is the one golden envelope vector.

The HPKE wraps and the X-Wing encapsulations are random, so once committed they are read back and
kept while they still verify; every other value is recomputed from the golden inputs.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from tests.guest_inbox_suite2_cipher import (
    Suite2Cipher,
    suite2_inputs,
    xwing_decapsulate,
    xwing_encapsulate,
    xwing_public_key,
)

from podcast_mcp.engines import guest_inbox_seal as seal
from podcast_mcp.engines import guest_inbox_suite2 as suite2
from podcast_mcp.engines import guest_inbox_wire as wire

PCM_SEED = "sharecut-guest-inbox-golden/pcm"
XWING_SEEDS = tuple(hashlib.sha256(f"sharecut-xwing/{i}".encode()).digest() for i in range(3))


def _fresh_header(cipher: Suite2Cipher) -> wire.InboxHeader:
    g = suite2_inputs()
    envelope_id = wire.envelope_id_for(
        g.link_secret, g.take_ref, g.segment_index, g.manifest.file_sha256
    )
    return seal.make_header(
        cipher,
        g.ck,
        envelope_id=envelope_id,
        capability_id=g.capability_id,
        take_ref=g.take_ref,
        segment_index=g.segment_index,
        wav_byte_length=len(g.wav),
        saved_commit=wire.saved_commit_for(g.link_secret, envelope_id, g.manifest.file_sha256),
        inbox_pk=g.public_keys.inbox_pk,
        recovery_pk=g.public_keys.recovery_pk,
    )


def _header(cipher: Suite2Cipher, committed: dict[str, Any] | None) -> wire.InboxHeader:
    fresh = _fresh_header(cipher)
    if committed is None:
        return fresh
    kept = wire.parse_header(bytes.fromhex(committed["header_hex"]))
    if wire.encode_header_core(kept) != wire.encode_header_core(fresh):
        return fresh
    g = suite2_inputs()
    recipients: tuple[tuple[Literal["inbox", "recovery"], bytes], ...] = (
        ("inbox", g.inbox_sk),
        ("recovery", g.recovery_sk),
    )
    for recipient, secret in recipients:
        if seal.unwrap_content_key(cipher, kept, secret, recipient) != g.ck:
            return fresh
    return kept


def _xwing_rows(committed: dict[str, Any] | None) -> list[dict[str, str]]:
    rows = [] if committed is None else committed.get("xwing", [])
    kept = {
        row["seed_hex"]: row
        for row in rows
        if xwing_public_key(bytes.fromhex(row["seed_hex"])).hex() == row["pk_hex"]
        and xwing_decapsulate(bytes.fromhex(row["seed_hex"]), bytes.fromhex(row["ct_hex"])).hex()
        == row["ss_hex"]
    }
    out = []
    for seed in XWING_SEEDS:
        row = kept.get(seed.hex())
        if row is None:
            public_key = xwing_public_key(seed)
            ct, ss = xwing_encapsulate(public_key)
            row = {"seed_hex": seed.hex(), "pk_hex": public_key.hex(), "ct_hex": ct.hex()}
            row["ss_hex"] = ss.hex()
        out.append(row)
    return out


def suite2_vector_fixture(committed: dict[str, Any] | None) -> str:
    cipher = Suite2Cipher()
    g = suite2_inputs()
    header = _header(cipher, committed)
    manifest = wire.sign_manifest(g.link_secret, header, g.manifest)
    digests = manifest.part_sha256
    sealed = [
        seal.seal_part(cipher, g.ck, header, i, part, digests) for i, part in enumerate(g.pcm_parts)
    ]
    keys = g.public_keys
    inputs = {
        "inbox_root_hex": g.inbox_root.hex(),
        "recovery_seed_hex": g.recovery_seed.hex(),
        "recovery_code": wire.encode_recovery_code(g.recovery_seed),
        "inbox_sk_hex": g.inbox_sk.hex(),
        "recovery_sk_hex": g.recovery_sk.hex(),
        "link_secret_hex": g.link_secret.hex(),
        "ck_hex": g.ck.hex(),
        "capability_id_hex": g.capability_id.hex(),
        "take_ref_hex": g.take_ref.hex(),
        "cap_token_hex": wire.cap_token_for(g.link_secret).hex(),
        "segment_index": g.segment_index,
        "wav_byte_length": len(g.wav),
        "pcm": {"xof": "shake256", "seed": PCM_SEED, "length": len(g.wav) - wire.WAV_HEADER_LEN},
        "manifest": {
            "kind": manifest.kind,
            "take_index": manifest.take_index,
            "join_offset_ms": manifest.join_offset_ms,
            "session_id": manifest.session_id,
            "participant_id": manifest.participant_id,
            "input_device": manifest.input_device,
            "clipping": manifest.clipping,
            "clipping_truncated": manifest.clipping_truncated,
            "part_sha256_hex": [d.hex() for d in digests],
        },
    }
    out = {
        "suite_id": int(header.suite_id),
        "kem_id": suite2.XWING_KEM_ID,
        "fragment": suite2.pin_fragment(g.link_secret, g.capability_id, keys),
        "public_keys_hex": suite2.encode_public_keys(keys).hex(),
        "header_hex": wire.encode_header(header).hex(),
        "wrap_info_hex": wire.wrap_info(header).hex(),
        "envelope_id_hex": header.envelope_id.hex(),
        "origin_mac_hex": manifest.origin_mac.hex(),
        "saved_mac_hex": wire.saved_mac_for(
            g.link_secret, header.envelope_id, manifest.file_sha256
        ).hex(),
        "file_sha256_hex": manifest.file_sha256.hex(),
        "part_ciphertext_sha256_hex": [wire.sha256(c).hex() for c in sealed],
        "part_ciphertext_lengths": [len(c) for c in sealed],
        "manifest_ciphertext_hex": seal.seal_manifest(cipher, g.ck, header, manifest).hex(),
        "inputs": inputs,
        "xwing": _xwing_rows(committed),
    }
    return json.dumps(out, indent=2) + "\n"
