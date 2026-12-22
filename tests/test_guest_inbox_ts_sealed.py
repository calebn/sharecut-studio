"""Python opens what the browser sealed (#5268)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

import pytest
from tests.guest_inbox_reference_cipher import ReferenceCipher, golden_inputs

from podcast_mcp.engines.guest_inbox_seal import open_manifest, open_part, unwrap_content_key
from podcast_mcp.engines.guest_inbox_wire import (
    encode_header,
    origin_mac_valid,
    parse_header,
    sha256,
)

SEALED = "tests/fixtures/guest_inbox/ts_sealed.json"


@pytest.mark.parametrize("recipient", ["inbox", "recovery"])
def test_the_browser_sealed_envelope_opens_with_both_keys(
    recipient: Literal["inbox", "recovery"],
) -> None:
    cipher = ReferenceCipher()
    vector = json.loads((Path(__file__).resolve().parents[1] / SEALED).read_text())
    g = golden_inputs()
    header = parse_header(bytes.fromhex(vector["header_hex"]))
    assert encode_header(header).hex() == vector["header_hex"]
    secret_key = g.inbox_sk if recipient == "inbox" else g.recovery_sk
    ck = unwrap_content_key(cipher, header, secret_key, recipient)
    assert ck.hex() == vector["ck_hex"]
    sealed = bytes.fromhex(vector["manifest_ciphertext_hex"])
    manifest = open_manifest(cipher, ck, header, sealed)
    assert origin_mac_valid(g.link_secret, header, manifest)
    assert manifest.input_device == "ts-mic"
    part = bytes.fromhex(vector["part_hex"][0])
    plain = open_part(cipher, ck, header, 0, part, manifest.part_sha256)
    assert sha256(plain).hex() == vector["pcm_sha256_hex"]
