"""Byte layouts, derivations, ids, MACs and codecs of the guest inbox (#5268)."""

from __future__ import annotations

import struct
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
from tests.guest_inbox_fixtures import (
    CAPABILITY_ID,
    INBOX_KEY_ID,
    LINK_ROOT,
    LINK_SECRET,
    OTHER_SECRET,
    OTHER_TAKE_REF,
    PARTICIPANT,
    RECOVERY_SEED,
    SESSION,
    TAKE_INDEX,
    TAKE_REF,
    WAV_THREE_PARTS,
    make_manifest,
    plain_header,
    secret_for,
)

from podcast_mcp.engines.guest_inbox_wire import (
    FRAGMENT_LEN,
    HEADER_LEN_2,
    LABEL_BODY,
    LABEL_CAP_TOKEN,
    LABEL_ENVELOPE_ID,
    LABEL_INBOX_KEM_2,
    LABEL_LINK,
    LABEL_LINK_ROOT,
    LABEL_MANIFEST,
    LABEL_MANIFEST_SALT,
    LABEL_ORIGIN,
    LABEL_RECOVERY_KEM_2,
    LABEL_SAVED,
    LABEL_TAKE_REF,
    MAX_PARTS,
    MAX_WAV_BYTES,
    ROOM_TONE_MAX_PCM_BYTES,
    ROOM_TONE_TAKE_INDEX,
    XWING_PK_LEN,
    CapabilityId,
    EnvelopeId,
    PinnedLinkFragment,
    Sha256,
    SuiteId,
    cap_token_for,
    decode_recovery_code,
    encode_fragment,
    encode_header,
    encode_manifest,
    encode_recovery_code,
    envelope_id_for,
    hkdf_sha256,
    key_id,
    link_root_for,
    link_secret_for,
    manifest_nonce,
    object_key,
    origin_mac_valid,
    parse_fragment,
    parse_header,
    parse_manifest,
    part_bounds,
    part_count,
    part_nonce,
    saved_commit_for,
    saved_mac_for,
    sha256,
    take_ref_for,
    workspace_ref,
)
from podcast_mcp.services.record import upload
from podcast_mcp.util.coded_error import CodedValueError


def _refused(code: str, call: Callable[..., object], *args: object) -> None:
    with pytest.raises(CodedValueError) as raised:
        call(*args)
    assert raised.value.code == code


def _patched(data: bytes, at: int, value: bytes) -> bytes:
    return data[:at] + value + data[at + len(value) :]


@pytest.mark.parametrize("variant", ["plain", "join", "clipping", "device", "all"])
def test_wire_round_trip(variant: str) -> None:
    header = plain_header(segment_index=7)
    encoded = encode_header(header)
    assert len(encoded) == HEADER_LEN_2 == 2452
    assert parse_header(encoded) == header
    variants: dict[str, dict[str, Any]] = {
        "plain": {},
        "join": {"join_offset_ms": 0},
        "clipping": {"clipping": "1-2"},
        "device": {"input_device": "d"},
        "all": {
            "join_offset_ms": 5,
            "clipping": "1-2,5-9",
            "clipping_truncated": True,
            "input_device": "usb_1",
        },
    }
    manifest = replace(make_manifest(header), **variants[variant])
    assert parse_manifest(encode_manifest(manifest), header.part_count) == manifest


def test_header_layout_offsets() -> None:
    header = plain_header()
    raw = encode_header(header)
    assert raw[84:116] == header.saved_commit
    assert raw[116:1284] == header.wrap_inbox
    assert raw[1284:2452] == header.wrap_recovery


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda d: _patched(d, 0, b"XXXX"), "inbox_bad_header"),
        (lambda d: _patched(d, 4, b"\x02"), "inbox_bad_header"),
        (lambda d: _patched(d, 5, b"\x03"), "inbox_unknown_suite"),
        (lambda d: _patched(d, 5, b"\x00"), "inbox_unknown_suite"),
        (lambda d: _patched(d, 5, b"\x01"), "inbox_unknown_suite"),
        (lambda d: d[:276], "inbox_bad_header"),
        (lambda d: _patched(d, 6, b"\x00\x01"), "inbox_bad_header"),
        (lambda d: d + b"\x00", "inbox_bad_header"),
        (lambda d: d[:-1], "inbox_bad_header"),
        (lambda d: _patched(d, 60, struct.pack(">Q", 44)), "inbox_bad_length"),
        (lambda d: _patched(d, 60, struct.pack(">Q", MAX_WAV_BYTES + 1)), "inbox_bad_length"),
    ],
)
def test_strict_header_parse(mutate: Callable[[bytes], bytes], code: str) -> None:
    _refused(code, parse_header, mutate(encode_header(plain_header())))


def test_part_cap_is_implied_by_the_byte_cap() -> None:
    assert part_count(MAX_WAV_BYTES) == 187
    assert part_count(MAX_WAV_BYTES) <= MAX_PARTS
    assert part_count(45) == 1


@pytest.mark.parametrize(
    "override",
    [
        {"session_id": "bad id"},
        {"session_id": "s" * 129},
        {"session_id": ".."},
        {"session_id": "."},
        {"participant_id": "q_abc"},
        {"participant_id": "p_" + "a" * 63},
        {"input_device": "bad device"},
        {"input_device": "d" * 65},
        {"join_offset_ms": 86_400_001},
        {"clipping": "5-1"},
        {"clipping": "1-5,3-9"},
        {"clipping": "a-b"},
        {"clipping": "1-" + "9" * 5000},
        {"clipping": None, "clipping_truncated": True},
        {"take_index": 2**32},
    ],
)
def test_strict_manifest_encode(override: dict[str, Any]) -> None:
    manifest = replace(make_manifest(plain_header()), **override)
    _refused("inbox_bad_manifest", encode_manifest, manifest)


def test_strict_manifest_parse() -> None:
    header = plain_header()
    parts = header.part_count
    full = replace(
        make_manifest(header),
        join_offset_ms=86_400_000,
        input_device="usb-mic_1",
        clipping="100-250,900-1000",
        clipping_truncated=True,
    )
    good = encode_manifest(full)
    _refused("inbox_bad_manifest", parse_manifest, good + b"\x00", parts)
    _refused("inbox_bad_manifest", parse_manifest, good[:-1], parts)
    _refused("inbox_bad_manifest", parse_manifest, _patched(good, 0, b"\x02"), parts)
    _refused("inbox_bad_manifest", parse_manifest, _patched(good, 1, b"\x09"), parts)
    _refused("inbox_bad_manifest", parse_manifest, _patched(good, 38, b"\xf0"), parts)
    plain = encode_manifest(make_manifest(header))
    _refused("inbox_bad_manifest", parse_manifest, _patched(plain, 39, b"\x00\x00\x00\x01"), parts)


def test_room_tone_only_names_the_room_tone_slot() -> None:
    header = plain_header()
    base = make_manifest(header)
    tone = replace(base, kind="room_tone", take_index=ROOM_TONE_TAKE_INDEX)
    assert parse_manifest(encode_manifest(tone), header.part_count) == tone
    for bad in (
        replace(base, kind="room_tone"),
        replace(tone, join_offset_ms=100),
        replace(tone, clipping="1-2"),
        replace(base, take_index=ROOM_TONE_TAKE_INDEX),
    ):
        _refused("inbox_bad_manifest", encode_manifest, bad)


def test_part_plan_matches_the_chunker() -> None:
    assert WAV_THREE_PARTS == 44 + 2 * 2_880_000 + 1
    assert part_count(WAV_THREE_PARTS) == 3
    bounds = [part_bounds(WAV_THREE_PARTS, seq) for seq in range(3)]
    assert bounds == [(0, 2_880_000), (2_880_000, 5_760_000), (5_760_000, 5_760_001)]
    assert sum(end - start for start, end in bounds) + 3 * 16 == 5_760_001 + 48
    _refused("inbox_bad_part", part_bounds, WAV_THREE_PARTS, 3)


def test_nonces_never_repeat() -> None:
    nonces = {part_nonce(seq, last) for seq in range(256) for last in (False, True)}
    assert len(nonces) == 512
    assert all(len(n) == 12 for n in nonces)
    assert manifest_nonce() not in nonces
    assert len(manifest_nonce()) == 12


def test_envelope_id_and_macs() -> None:
    file_sha = sha256(b"wav")
    base = envelope_id_for(LINK_SECRET, TAKE_REF, 1, file_sha)
    assert base == envelope_id_for(LINK_SECRET, TAKE_REF, 1, file_sha)
    assert len(base) == 16
    assert base != envelope_id_for(LINK_SECRET, OTHER_TAKE_REF, 1, file_sha)
    assert base != envelope_id_for(LINK_SECRET, TAKE_REF, 2, file_sha)
    assert base != envelope_id_for(LINK_SECRET, TAKE_REF, 1, sha256(b"other"))
    assert base != envelope_id_for(OTHER_SECRET, TAKE_REF, 1, file_sha)
    mac = saved_mac_for(LINK_SECRET, EnvelopeId(base), file_sha)
    assert mac == saved_mac_for(LINK_SECRET, EnvelopeId(base), file_sha)
    assert mac != saved_mac_for(OTHER_SECRET, EnvelopeId(base), file_sha)
    assert saved_commit_for(LINK_SECRET, EnvelopeId(base), file_sha) == sha256(mac)
    header = plain_header()
    manifest = make_manifest(header)
    assert origin_mac_valid(LINK_SECRET, header, manifest)
    assert not origin_mac_valid(OTHER_SECRET, header, manifest)
    assert not origin_mac_valid(LINK_SECRET, header, replace(manifest, take_index=99))
    assert not origin_mac_valid(LINK_SECRET, replace(header, segment_index=5), manifest)


def test_link_secrets_derive_per_participant_from_the_recovery_seed() -> None:
    assert link_root_for(RECOVERY_SEED, INBOX_KEY_ID) == LINK_ROOT
    assert link_root_for(RECOVERY_SEED, key_id(b"\x09" * XWING_PK_LEN)) != LINK_ROOT
    assert link_secret_for(LINK_ROOT, CAPABILITY_ID, PARTICIPANT) == LINK_SECRET
    assert secret_for("p_deadbeef") != LINK_SECRET
    other_cap = CapabilityId(b"\x07" * 16)
    assert link_secret_for(LINK_ROOT, other_cap, PARTICIPANT) != LINK_SECRET
    assert take_ref_for(LINK_SECRET, SESSION, TAKE_INDEX) == TAKE_REF
    assert len(TAKE_REF) == 16
    assert take_ref_for(LINK_SECRET, SESSION, TAKE_INDEX + 1) != TAKE_REF
    assert take_ref_for(LINK_SECRET, SESSION + "x", TAKE_INDEX) != TAKE_REF
    assert take_ref_for(secret_for("p_deadbeef"), SESSION, TAKE_INDEX) != TAKE_REF


def test_subkeys_are_distinct() -> None:
    labels = [
        LABEL_LINK_ROOT,
        LABEL_LINK,
        LABEL_TAKE_REF,
        LABEL_CAP_TOKEN,
        LABEL_ENVELOPE_ID,
        LABEL_ORIGIN,
        LABEL_SAVED,
        LABEL_BODY,
        LABEL_MANIFEST_SALT,
        LABEL_MANIFEST,
        LABEL_INBOX_KEM_2,
        LABEL_RECOVERY_KEM_2,
    ]
    assert len(set(labels)) == len(labels)
    assert len({hkdf_sha256(b"\x05" * 32, label) for label in labels}) == len(labels)
    token = cap_token_for(LINK_SECRET)
    assert len(token) == 32
    assert token == hkdf_sha256(LINK_SECRET, LABEL_CAP_TOKEN)
    assert token != cap_token_for(OTHER_SECRET)


def test_fragment_and_recovery_code() -> None:
    fragment = PinnedLinkFragment(
        b"\x01" * 32, CapabilityId(b"\x04" * 16), Sha256(b"\x02" * 32), Sha256(b"\x03" * 32)
    )
    text = encode_fragment(fragment)
    assert FRAGMENT_LEN == 113
    assert len(text) == 151
    assert parse_fragment(text) == fragment
    for bad in (text[:-1], text + "A", text[:-1] + "!", "=" + text):
        _refused("inbox_bad_fragment", parse_fragment, bad)
    seed = bytes(range(32))
    code = encode_recovery_code(seed)
    groups = code.split(" ")
    assert len(groups) == 14
    assert all(len(g) == 4 for g in groups)
    assert decode_recovery_code(code) == seed
    flipped = code[:2] + ("1" if code[2] != "1" else "2") + code[3:]
    _refused("inbox_bad_recovery_code", decode_recovery_code, flipped)
    messy = code.lower().replace(" ", "-").replace("0", "o").replace("1", "l")
    assert decode_recovery_code(messy) == seed
    assert decode_recovery_code("  ".join(groups)) == seed
    _refused("inbox_bad_recovery_code", decode_recovery_code, code[:-4])
    _refused("inbox_bad_recovery_code", decode_recovery_code, code[:-1] + "U")
    lookalike = code.replace("1", "\u0131", 1) if "1" in code else code[:-1] + "\u0131"
    _refused("inbox_bad_recovery_code", decode_recovery_code, lookalike)


def test_object_key_refuses_path_characters() -> None:
    envelope_id = EnvelopeId(b"\x01" * 16)
    attempt = sha256(b"attempt")
    for bad in ("victim/../ws", "a b", "", "x" * 65, "ws\n"):
        _refused("inbox_bad_field", workspace_ref, bad)
        _refused("inbox_bad_field", object_key, bad, CAPABILITY_ID, envelope_id, attempt, "h.bin")
    key = object_key(workspace_ref("ws_1"), CAPABILITY_ID, envelope_id, attempt, "p00000.bin")
    assert key == f"inbox/ws_1/{CAPABILITY_ID.hex()}/{envelope_id.hex()}/{attempt.hex()}/p00000.bin"


def test_misused_parsers_and_derivations_raise_coded_errors() -> None:
    bad_text: tuple[Any, ...] = (None, b"AAAA", 5)
    for bad in bad_text:
        _refused("inbox_bad_fragment", parse_fragment, bad)
        _refused("inbox_bad_recovery_code", decode_recovery_code, bad)
    _refused("inbox_bad_field", take_ref_for, LINK_SECRET, "s" * 256, 0)
    _refused("inbox_bad_field", take_ref_for, LINK_SECRET, "..", 0)
    _refused("inbox_bad_field", take_ref_for, LINK_SECRET, "", 0)
    _refused("inbox_bad_field", link_secret_for, LINK_ROOT, CAPABILITY_ID, "x" * 65)
    _refused("inbox_bad_field", link_secret_for, LINK_ROOT, CAPABILITY_ID, "p_/../x")


def test_header_encoding_refuses_an_unknown_suite_and_short_wraps() -> None:
    for suite in (SuiteId(1), SuiteId(3)):
        _refused("inbox_unknown_suite", encode_header, replace(plain_header(), suite_id=suite))
    _refused("inbox_bad_field", encode_header, replace(plain_header(), wrap_inbox=b"\x01" * 80))


def test_boundary_errors_are_coded() -> None:
    file_sha = sha256(b"wav")
    for bad_segment in (2**32, -1):
        _refused("inbox_bad_field", envelope_id_for, LINK_SECRET, TAKE_REF, bad_segment, file_sha)
    for bad_seq in (2**32, -1):
        _refused("inbox_bad_part", part_nonce, bad_seq, False)
    header = plain_header()
    good_header = encode_header(header)
    assert parse_header(bytearray(good_header)) == header
    assert parse_header(memoryview(good_header)) == header
    _refused("inbox_bad_header", parse_header, "not bytes")
    manifest_bytes = encode_manifest(make_manifest(header))
    assert parse_manifest(memoryview(manifest_bytes), header.part_count) == make_manifest(header)
    _refused("inbox_bad_manifest", parse_manifest, 5, header.part_count)


def test_non_text_and_non_integer_derivation_inputs_are_coded() -> None:
    bad: tuple[Any, ...] = (None, 5, b"s")
    for value in bad:
        _refused("inbox_bad_field", take_ref_for, LINK_SECRET, value, 0)
        _refused("inbox_bad_field", link_secret_for, LINK_ROOT, CAPABILITY_ID, value)
    for index in (None, "1", 1.5):
        _refused("inbox_bad_field", take_ref_for, LINK_SECRET, SESSION, index)
    _refused("inbox_bad_field", take_ref_for, None, SESSION, 0)
    _refused("inbox_bad_field", link_secret_for, None, CAPABILITY_ID, PARTICIPANT)


@pytest.mark.parametrize(
    "override",
    [
        {"session_id": None},
        {"session_id": 5},
        {"participant_id": None},
        {"input_device": 5},
        {"take_index": "1"},
        {"take_index": None},
        {"kind": ["keeper"]},
        {"clipping": 5},
        {"join_offset_ms": "3"},
        {"clipping_truncated": "yes"},
        {"part_sha256": None},
        {"file_sha256": None},
    ],
)
def test_wrong_typed_manifest_fields_are_coded(override: dict[str, Any]) -> None:
    manifest = make_manifest(plain_header())
    _refused("inbox_bad_manifest", encode_manifest, replace(manifest, **override))


def test_wrong_typed_derivation_inputs_are_coded() -> None:
    file_sha = sha256(b"wav")
    envelope_id = envelope_id_for(LINK_SECRET, TAKE_REF, 0, file_sha)
    wrong: tuple[Any, ...] = (None, "1", 1.0, True)
    for value in wrong:
        _refused("inbox_bad_field", envelope_id_for, LINK_SECRET, TAKE_REF, value, file_sha)
        _refused("inbox_bad_part", part_nonce, value, False)
        _refused("inbox_bad_part", part_bounds, 1_000, value)
        _refused("inbox_bad_field", envelope_id_for, LINK_SECRET, value, 0, file_sha)
        _refused("inbox_bad_field", envelope_id_for, LINK_SECRET, TAKE_REF, 0, value)
        _refused("inbox_bad_field", saved_mac_for, LINK_SECRET, value, file_sha)
        _refused("inbox_bad_field", saved_mac_for, LINK_SECRET, envelope_id, value)
    _refused("inbox_bad_field", envelope_id_for, LINK_SECRET, b"short", 0, file_sha)
    _refused("inbox_bad_field", take_ref_for, LINK_SECRET, SESSION, True)


def test_wrong_typed_header_fields_are_coded() -> None:
    header = plain_header()
    wrong: tuple[Any, ...] = (None, "0", 1.0)
    for value in wrong:
        _refused("inbox_bad_field", encode_header, replace(header, segment_index=value))
        _refused("inbox_bad_length", encode_header, replace(header, wav_byte_length=value))


def test_part_nonce_refuses_a_last_flag_that_is_not_a_bool() -> None:
    wrong: tuple[Any, ...] = (None, "1", float("nan"), 1, 300)
    for last in wrong:
        _refused("inbox_bad_part", part_nonce, 0, last)


def test_the_room_tone_limit_matches_the_direct_upload() -> None:
    assert ROOM_TONE_MAX_PCM_BYTES == upload.ROOM_TONE_MAX_PCM_BYTES
