"""Suite 2, the only suite: X-Wing keys, the pinned link, its header and no downgrade (#6557)."""

from __future__ import annotations

import base64
import json
import struct
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Literal

import pytest
from tests.guest_inbox_fixtures import (
    NOW,
    BindingCipher,
    decision,
    make_cap_state,
    make_capability,
)
from tests.guest_inbox_suite2_cipher import (
    Suite2Cipher,
    hpke_open_by_hand,
    suite2_inputs,
    xwing_decapsulate,
    xwing_public_key,
)

from podcast_mcp.engines.guest_inbox import PartTarget, decide_presign, start_envelope
from podcast_mcp.engines.guest_inbox_capability import (
    InboxCapability,
    IntentGrant,
    RefusalReason,
    Refused,
    capability_public_keys,
    checked_capability,
    decide_intent,
    in_scope,
    register_capability,
)
from podcast_mcp.engines.guest_inbox_ports import InboxCipher, InboxCipherError
from podcast_mcp.engines.guest_inbox_seal import (
    make_header,
    open_manifest,
    open_part,
    seal_part,
    unwrap_content_key,
)
from podcast_mcp.engines.guest_inbox_suite2 import (
    PublicKeys,
    checked_public_keys,
    encode_public_keys,
    inbox_kem_seed,
    pin_fragment,
    recovery_kem_seed,
    xwing_combine,
    xwing_expand,
)
from podcast_mcp.engines.guest_inbox_wire import (
    FRAGMENT_LEN,
    HEADER_CORE_LEN,
    HEADER_LEN_2,
    MAGIC,
    SUITE_2,
    WRAP_LEN_2,
    CapabilityId,
    EnvelopeId,
    InboxHeader,
    KeyId,
    PinnedLinkFragment,
    Sha256,
    SuiteId,
    decode_recovery_code,
    encode_fragment,
    encode_header,
    envelope_id_for,
    header_hash,
    key_id,
    link_root_for,
    link_secret_for,
    origin_mac_valid,
    parse_fragment,
    parse_header,
    saved_commit_for,
    sha256,
    sign_manifest,
    wrap_info,
)
from podcast_mcp.util.coded_error import CodedValueError

FIXTURES = Path(__file__).parent / "fixtures" / "guest_inbox"
Recipient = Literal["inbox", "recovery"]
RECIPIENTS: tuple[Recipient, ...] = ("inbox", "recovery")


def _vector() -> dict[str, object]:
    return json.loads((FIXTURES / "suite2_vector.json").read_text())


def _refused(code: str, call: Callable[..., object], *args: object) -> None:
    with pytest.raises(CodedValueError) as raised:
        call(*args)
    assert raised.value.code == code


def _secret(recipient: Recipient) -> bytes:
    g = suite2_inputs()
    return g.inbox_sk if recipient == "inbox" else g.recovery_sk


def _fresh_header(cipher: InboxCipher, keys: PublicKeys | None = None) -> InboxHeader:
    g = suite2_inputs()
    keys = keys or g.public_keys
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
        inbox_pk=keys.inbox_pk,
        recovery_pk=keys.recovery_pk,
    )


def _suite2_capability() -> InboxCapability:
    g = suite2_inputs()
    keys = g.public_keys
    return replace(
        make_capability(take_refs=frozenset({g.take_ref})),
        capability_id=g.capability_id,
        inbox_key_id=key_id(keys.inbox_pk),
        recovery_key_id=key_id(keys.recovery_pk),
        suite_id=SUITE_2,
        public_keys=keys,
    )


# --- X-Wing -------------------------------------------------------------------------------


def test_the_hpke_kem_is_x_wing_rebuilt_from_its_parts() -> None:
    cipher = Suite2Cipher()
    seed = suite2_inputs().inbox_sk
    wrapped = cipher.wrap(xwing_public_key(seed), b"info", b"\x07" * 32)
    assert len(wrapped) == WRAP_LEN_2
    assert hpke_open_by_hand(seed, b"info", wrapped) == b"\x07" * 32


def test_the_committed_x_wing_vectors_hold() -> None:
    rows = _vector()["xwing"]
    assert isinstance(rows, list) and len(rows) == 3
    for row in rows:
        seed = bytes.fromhex(row["seed_hex"])
        assert xwing_public_key(seed).hex() == row["pk_hex"]
        assert xwing_decapsulate(seed, bytes.fromhex(row["ct_hex"])).hex() == row["ss_hex"]


def test_the_browser_x_wing_vectors_hold() -> None:
    vectors = json.loads((FIXTURES / "xwing_ts.json").read_text())
    assert len(vectors) >= 3
    for row in vectors:
        seed = bytes.fromhex(row["seed_hex"])
        assert xwing_public_key(seed).hex() == row["pk_hex"]
        assert xwing_decapsulate(seed, bytes.fromhex(row["ct_hex"])).hex() == row["ss_hex"]


def test_x_wing_expansion_and_combiner_are_strict() -> None:
    mlkem, x25519 = xwing_expand(b"\x01" * 32)
    assert (len(mlkem), len(x25519)) == (64, 32)
    _refused("inbox_bad_field", xwing_expand, b"\x01" * 31)
    _refused(
        "inbox_bad_field", xwing_combine, b"\x00" * 32, b"\x00" * 32, b"\x00" * 31, b"\x00" * 32
    )


# --- Keys and recovery ----------------------------------------------------------------------


def test_suite_2_keys_derive_from_the_same_root_and_seed() -> None:
    g = suite2_inputs()
    assert g.inbox_sk == inbox_kem_seed(g.inbox_root)
    assert g.recovery_sk == recovery_kem_seed(g.recovery_seed)
    assert key_id(g.public_keys.inbox_pk) == sha256(g.public_keys.inbox_pk)[:8]
    # The link root is keyed by the X-Wing inbox key id.
    link_root = link_root_for(g.recovery_seed, key_id(g.public_keys.inbox_pk))
    assert link_secret_for(link_root, g.capability_id, g.manifest.participant_id) == g.link_secret
    other = link_root_for(g.recovery_seed, key_id(xwing_public_key(b"\x05" * 32)))
    assert other != link_root


def test_the_recovery_code_alone_recovers_a_suite_2_envelope() -> None:
    vector = _vector()
    inputs = vector["inputs"]
    assert isinstance(inputs, dict)
    seed = decode_recovery_code(str(inputs["recovery_code"]).lower().replace(" ", "-"))
    recovery_sk = recovery_kem_seed(seed)
    assert xwing_public_key(recovery_sk) == suite2_inputs().public_keys.recovery_pk
    header = parse_header(bytes.fromhex(str(vector["header_hex"])))
    cipher = Suite2Cipher()
    ck = unwrap_content_key(cipher, header, recovery_sk, "recovery")
    sealed = bytes.fromhex(str(vector["manifest_ciphertext_hex"]))
    manifest = open_manifest(cipher, ck, header, sealed)
    link_root = link_root_for(seed, header.inbox_key_id)
    secret = link_secret_for(link_root, header.capability_id, manifest.participant_id)
    assert origin_mac_valid(secret, header, manifest)


@pytest.mark.parametrize("recipient", RECIPIENTS)
def test_the_suite_2_vector_opens_and_reseals(recipient: Recipient) -> None:
    vector = _vector()
    g = suite2_inputs()
    cipher = Suite2Cipher()
    header = parse_header(bytes.fromhex(str(vector["header_hex"])))
    assert header.suite_id == SUITE_2 and len(encode_header(header)) == HEADER_LEN_2
    assert wrap_info(header).hex() == vector["wrap_info_hex"]
    ck = unwrap_content_key(cipher, header, _secret(recipient), recipient)
    assert ck == g.ck
    manifest = open_manifest(
        cipher, ck, header, bytes.fromhex(str(vector["manifest_ciphertext_hex"]))
    )
    assert origin_mac_valid(g.link_secret, header, manifest)
    digests = manifest.part_sha256
    resealed = [
        sha256(seal_part(cipher, ck, header, i, part, digests)).hex()
        for i, part in enumerate(g.pcm_parts)
    ]
    assert resealed == vector["part_ciphertext_sha256_hex"]


@pytest.mark.parametrize("recipient", RECIPIENTS)
def test_a_fresh_suite_2_envelope_round_trips(recipient: Recipient) -> None:
    g = suite2_inputs()
    cipher = Suite2Cipher()
    header = _fresh_header(cipher)
    assert parse_header(encode_header(header)) == header
    ck = unwrap_content_key(cipher, header, _secret(recipient), recipient)
    manifest = sign_manifest(g.link_secret, header, g.manifest)
    last = len(g.pcm_parts) - 1
    sealed = seal_part(cipher, ck, header, last, g.pcm_parts[last], manifest.part_sha256)
    assert open_part(cipher, ck, header, last, sealed, manifest.part_sha256) == g.pcm_parts[last]


# --- Link fragment and pinned keys --------------------------------------------------------


def test_the_minted_fragment_pins_both_keys() -> None:
    vector = _vector()
    g = suite2_inputs()
    text = str(vector["fragment"])
    assert len(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))) == FRAGMENT_LEN
    fragment = parse_fragment(text)
    assert isinstance(fragment, PinnedLinkFragment) and fragment.suite_id == SUITE_2
    assert fragment.link_secret == g.link_secret
    assert encode_fragment(fragment) == text
    raw = bytes.fromhex(str(vector["public_keys_hex"]))
    assert checked_public_keys(fragment, raw) == g.public_keys
    assert checked_public_keys(fragment, bytearray(raw)) == g.public_keys


def test_keys_that_do_not_match_the_pins_are_refused() -> None:
    g = suite2_inputs()
    fragment = parse_fragment(pin_fragment(g.link_secret, g.capability_id, g.public_keys))
    assert isinstance(fragment, PinnedLinkFragment)
    raw = encode_public_keys(g.public_keys)
    swapped = encode_public_keys(PublicKeys(g.public_keys.recovery_pk, g.public_keys.inbox_pk))
    for bad in (
        swapped,
        raw[:-1] + bytes([raw[-1] ^ 1]),
        bytes([raw[0] ^ 1]) + raw[1:],
        encode_public_keys(PublicKeys(xwing_public_key(b"\x05" * 32), g.public_keys.recovery_pk)),
    ):
        _refused("inbox_key_pin_mismatch", checked_public_keys, fragment, bad)
    for bad_shape in (raw[:-1], raw + b"\x00", b"", "text"):
        _refused("inbox_bad_keys", checked_public_keys, fragment, bad_shape)


def test_fragment_versions_are_strict() -> None:
    capability = CapabilityId(b"\x02" * 16)
    pinned = PinnedLinkFragment(
        b"\x01" * 32, capability, Sha256(b"\x03" * 32), Sha256(b"\x04" * 32)
    )
    text = encode_fragment(pinned)
    assert text.startswith("Ag") and parse_fragment(text) == pinned
    assert parse_fragment(text).suite_id == SUITE_2
    for bad in ("AQ" + text[2:], "Aw" + text[2:], "AA" + text[2:], text[:-4], text + "AAAA"):
        _refused("inbox_bad_fragment", parse_fragment, bad)
    _refused(
        "inbox_bad_field", encode_fragment, replace(pinned, inbox_pk_sha256=Sha256(b"\x03" * 31))
    )


# --- Header -------------------------------------------------------------------------------


def _patched(data: bytes, offset: int, value: bytes) -> bytes:
    return data[:offset] + value + data[offset + len(value) :]


def test_the_suite_2_header_parse_is_strict() -> None:
    good = bytes.fromhex(str(_vector()["header_hex"]))
    assert len(good) == HEADER_LEN_2 == 2452
    cases = {
        "short": (good[:-1], "inbox_bad_header"),
        "long": (good + b"\x00", "inbox_bad_header"),
        "removed suite 1 at the suite 2 length": (
            _patched(good, 5, b"\x01"),
            "inbox_unknown_suite",
        ),
        "unknown suite": (_patched(good, 5, b"\x03"), "inbox_unknown_suite"),
        "reserved": (_patched(good, 6, b"\x00\x01"), "inbox_bad_header"),
        "cut to the old suite 1 length": (good[:276], "inbox_bad_header"),
    }
    for name, (raw, code) in cases.items():
        with pytest.raises(CodedValueError) as raised:
            parse_header(raw)
        assert raised.value.code == code, name


@pytest.mark.parametrize(
    "offset",
    [5, 8, 24, 40, 56, 60, 68, 76, 84, 116, 116 + 1119, 116 + 1120, 116 + 1160, 1284, 1284 + 1167],
)
def test_tampering_with_any_bound_header_byte_fails(offset: int) -> None:
    g = suite2_inputs()
    cipher = Suite2Cipher()
    vector = _vector()
    good = bytes.fromhex(str(vector["header_hex"]))
    header = parse_header(good)
    manifest = sign_manifest(g.link_secret, header, g.manifest)
    last = len(g.pcm_parts) - 1
    sealed = seal_part(cipher, g.ck, header, last, g.pcm_parts[last], manifest.part_sha256)
    raw = _patched(good, offset, bytes([good[offset] ^ 0x01]))
    try:
        tampered = parse_header(raw)
    except CodedValueError:
        return
    assert header_hash(tampered) != header_hash(header)
    if offset < 1284:
        with pytest.raises(InboxCipherError):
            unwrap_content_key(cipher, tampered, g.inbox_sk, "inbox")
    if offset < 116 or offset >= 1284:
        with pytest.raises(InboxCipherError):
            unwrap_content_key(cipher, tampered, g.recovery_sk, "recovery")
    with pytest.raises(InboxCipherError):
        open_part(cipher, g.ck, tampered, last, sealed, manifest.part_sha256)
    assert not origin_mac_valid(g.link_secret, tampered, manifest)


# --- No downgrade -------------------------------------------------------------------------


def _old_suite_1_header() -> bytes:
    """What a suite 1 header would look like: suite id 1 and two 80-byte X25519 wraps."""
    good = bytes.fromhex(str(_vector()["header_hex"]))
    core = MAGIC + struct.pack(">BBH", 1, 1, 0) + good[8:HEADER_CORE_LEN]
    return core + b"\x01" * 80 + b"\x02" * 80


def test_an_old_suite_1_header_or_fragment_is_refused() -> None:
    old = _old_suite_1_header()
    assert len(old) == 276
    _refused("inbox_bad_header", parse_header, old)
    good = bytes.fromhex(str(_vector()["header_hex"]))
    _refused("inbox_unknown_suite", parse_header, _patched(good, 5, b"\x01"))
    text = str(_vector()["fragment"])
    version_1 = base64.urlsafe_b64encode(b"\x01" + base64.urlsafe_b64decode(text + "=")[1:])
    _refused("inbox_bad_fragment", parse_fragment, version_1.decode().rstrip("="))
    # A header that names suite 1 is refused by the capability, the encoder and the cipher.
    cap = _suite2_capability()
    header = replace(_fresh_header(Suite2Cipher()), suite_id=SuiteId(1))
    assert in_scope(cap, header) == Refused("unknown_suite")
    assert decide_intent(decision(), cap, make_cap_state(), header, NOW) == Refused("unknown_suite")
    _refused("inbox_unknown_suite", encode_header, header)
    with pytest.raises(InboxCipherError, match="another cipher suite"):
        unwrap_content_key(Suite2Cipher(), header, suite2_inputs().inbox_sk, "inbox")


def test_a_suite_2_capability_grants_its_own_suite() -> None:
    cap2 = _suite2_capability()
    g = suite2_inputs()
    header = _fresh_header(Suite2Cipher())
    granted = decide_intent(decision(), cap2, make_cap_state(), header, NOW)
    assert isinstance(granted, IntentGrant)
    assert granted.reservation > HEADER_LEN_2
    assert capability_public_keys(cap2) == encode_public_keys(g.public_keys)


def test_registration_holds_the_suite_to_its_keys() -> None:
    cap2 = _suite2_capability()
    assert checked_capability(cap2) is cap2
    g = suite2_inputs()
    other = PublicKeys(g.public_keys.recovery_pk, g.public_keys.inbox_pk)
    for bad in (
        replace(cap2, public_keys=None),
        replace(cap2, public_keys=other),
        replace(make_capability(), public_keys=g.public_keys),
    ):
        _refused("inbox_bad_keys", checked_capability, bad)
    for suite in (SuiteId(1), SuiteId(3)):
        _refused("inbox_unknown_suite", checked_capability, replace(cap2, suite_id=suite))


class _Suite1Cipher(BindingCipher):
    """A layout-only cipher that claims the removed suite 1."""

    suite_id = SuiteId(1)


def test_a_key_that_is_not_an_x_wing_key_never_gets_a_wrap() -> None:
    g = suite2_inputs()
    classical = PublicKeys(b"\x11" * 32, b"\x12" * 32)
    mixed = PublicKeys(g.public_keys.inbox_pk, classical.recovery_pk)
    for keys in (classical, mixed):
        with pytest.raises(CodedValueError) as raised:
            _fresh_header(Suite2Cipher(), keys)
        assert raised.value.code == "inbox_unknown_suite"
    with pytest.raises(CodedValueError) as raised:
        _fresh_header(_Suite1Cipher(), g.public_keys)
    assert raised.value.code == "inbox_unknown_suite"


def test_a_header_opens_only_under_its_own_suite() -> None:
    header = parse_header(bytes.fromhex(str(_vector()["header_hex"])))
    with pytest.raises(InboxCipherError, match="another cipher suite"):
        unwrap_content_key(_Suite1Cipher(), header, suite2_inputs().inbox_sk, "inbox")


def test_the_envelope_id_is_bound_to_the_suite_2_link() -> None:
    g = suite2_inputs()
    header = parse_header(bytes.fromhex(str(_vector()["header_hex"])))
    expected = envelope_id_for(g.link_secret, g.take_ref, g.segment_index, g.manifest.file_sha256)
    assert header.envelope_id == EnvelopeId(expected)


# --- Review follow-ups --------------------------------------------------------------------


def test_a_secret_of_another_recipient_never_reaches_unwrap() -> None:
    g = suite2_inputs()
    header = parse_header(bytes.fromhex(str(_vector()["header_hex"])))
    cipher = Suite2Cipher()
    stranger = b"\x05" * 32
    for secret, recipient in (
        (stranger, "inbox"),
        (g.inbox_sk, "recovery"),
        (g.recovery_sk, "inbox"),
    ):
        with pytest.raises(InboxCipherError, match="recipient key"):
            unwrap_content_key(cipher, header, secret, recipient)  # type: ignore[arg-type]
    # A header that names another X-Wing key id, opened with the inbox seed.
    forged = replace(header, inbox_key_id=key_id(xwing_public_key(stranger)))
    with pytest.raises(InboxCipherError, match="recipient key"):
        unwrap_content_key(cipher, forged, g.inbox_sk, "inbox")
    # A cipher whose public key is not an X-Wing key fails closed with a cipher error.

    class _ShortKeys(BindingCipher):
        def public_key(self, recipient_sk: bytes) -> bytes:
            return b"\x00" * 32

    with pytest.raises(InboxCipherError, match="recipient key"):
        unwrap_content_key(_ShortKeys(), header, g.inbox_sk, "inbox")


def test_a_capability_has_no_default_suite_or_keys() -> None:
    fields = {f: getattr(make_capability(), f) for f in ("capability_id", "workspace_ref")}
    for extra in ({}, {"suite_id": SUITE_2}):
        with pytest.raises(TypeError):
            InboxCapability(
                **fields,
                **extra,
                take_refs=frozenset(),
                max_segments_per_take=1,
                max_bytes=1,
                inbox_key_id=KeyId(b"\x00" * 8),
                recovery_key_id=KeyId(b"\x00" * 8),
            )


def test_every_decision_refuses_a_malformed_capability() -> None:
    header = _fresh_header(Suite2Cipher())
    good = _suite2_capability()
    cases: dict[RefusalReason, InboxCapability] = {
        "unknown_suite": replace(good, suite_id=SuiteId(3)),
        "key_mismatch": replace(good, public_keys=None),
    }
    state = make_cap_state()
    for reason, cap in cases.items():
        assert decide_intent(decision(), cap, state, header, NOW) == Refused(reason)
        assert in_scope(cap, header) == Refused(reason)
        presign = decide_presign(
            decision(),
            cap,
            make_cap_state(header),
            start_envelope(header, NOW),
            PartTarget(0),
            16,
            Sha256(b"\x00" * 32),
            NOW,
        )
        assert presign == Refused(reason)
        with pytest.raises(CodedValueError):
            register_capability(cap, NOW, NOW + 1)
    assert register_capability(good, NOW, NOW + 1).not_after_ns == NOW + 1


def test_suite_2_tests_skip_without_x_wing_in_cryptography(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tests.guest_inbox_suite2_cipher as module

    class _Kem:
        X25519 = object()

    class _Hpke:
        KEM = _Kem

    monkeypatch.setattr(module, "_hpke", lambda: _Hpke)
    monkeypatch.delenv("CI", raising=False)
    with pytest.raises(pytest.skip.Exception, match="MLKEM768_X25519"):
        module.Suite2Cipher()
    monkeypatch.setenv("CI", "1")
    with pytest.raises(AssertionError, match="MLKEM768_X25519"):
        module.Suite2Cipher()
