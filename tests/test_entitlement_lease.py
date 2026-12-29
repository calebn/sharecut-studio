from __future__ import annotations

import base64
import dataclasses
import json
import subprocess
import sys
from types import ModuleType

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from pydantic import ValidationError

from podcast_mcp.util.entitlement_lease import (
    MAX_HEADER_CHARS,
    MAX_LEASE_CHARS,
    CurrentLease,
    LeaseState,
    UnusableLease,
    check_lease,
)
from script_loader import load_script

gen: ModuleType = load_script("export_entitlement_lease_vectors", register=True)
VECTORS = gen.VectorFile.model_validate_json(gen.OUT.read_text(encoding="utf-8"))
KEYS = {gen.PINNED_KID: gen.public_point(gen.PINNED_SEED)}


def _state(token: str | None, now: float = gen.IAT) -> LeaseState:
    return check_lease(token, KEYS, now=now).state


def _token(protected: str, payload: str) -> str:
    return f"{protected}.{payload}.{gen.sign(f'{protected}.{payload}')}"


@pytest.mark.parametrize("vector", VECTORS.cases, ids=lambda v: v.name)
def test_vector(vector) -> None:
    keys = KEYS
    if vector.public_points is not None:
        keys = {kid: gen.unb64(point) for kid, point in vector.public_points.items()}
    lease = check_lease(vector.token, keys, now=vector.now)

    assert lease.state == vector.state
    workspaces = lease.claims.workspaces if isinstance(lease, CurrentLease) else ()
    assert tuple(w.access for w in workspaces) == vector.access


def test_committed_vectors_match_the_generator() -> None:
    assert gen.main(["--check"]) == 0


def test_generator_writes_then_reports_a_stale_file(tmp_path, monkeypatch) -> None:
    out = tmp_path / "vectors.json"
    monkeypatch.setattr(gen, "OUT", out)
    monkeypatch.setattr(gen, "ROOT", tmp_path)
    assert gen.main(["--check"]) == 1
    assert gen.main([]) == 0
    assert gen.main(["--check"]) == 0


def test_published_public_points_are_the_pinned_test_key() -> None:
    assert VECTORS.public_points == {gen.PINNED_KID: gen.b64(KEYS[gen.PINNED_KID])}


def test_high_s_vector_really_is_high_s() -> None:
    signature = next(v.signature for v in VECTORS.cases if v.name == "high-S signature")
    s = int.from_bytes(base64.urlsafe_b64decode(signature + "==")[32:])

    assert s > ec.SECP256R1.group_order // 2


def test_current_lease_carries_typed_claims() -> None:
    lease = check_lease(VECTORS.cases[0].token, KEYS, now=gen.IAT)

    assert isinstance(lease, CurrentLease)
    assert lease.claims.sub == "acct_" + "a" * 26
    writable, lapsed, none = lease.claims.workspaces
    assert (writable.access, writable.ceiling) == ("read_write", "hybrid")
    assert (lapsed.access, lapsed.why) == ("read_only", "lapsed")
    assert (none.access, none.why) == ("none", "no_plan")


def test_a_degraded_workspace_says_it_is_unsupported() -> None:
    body = gen.claims(workspaces=[gen.workspace("b", access="admin")])
    token = _token(gen.encode_json(gen.header()), gen.encode_json(body))

    lease = check_lease(token, KEYS, now=gen.IAT)

    assert isinstance(lease, CurrentLease)
    assert [(w.access, w.why) for w in lease.claims.workspaces] == [("none", "unsupported")]


def test_a_checked_lease_cannot_be_edited() -> None:
    lease = check_lease(VECTORS.cases[0].token, KEYS, now=gen.IAT)
    assert isinstance(lease, CurrentLease)

    for result in (lease, UnusableLease(LeaseState.ABSENT)):
        with pytest.raises(dataclasses.FrozenInstanceError):
            result.state = LeaseState.VALID
    with pytest.raises(ValidationError):
        lease.claims.exp = gen.GRACE_UNTIL
    with pytest.raises(ValidationError):
        lease.claims.workspaces[0].plan = "pro"


def test_the_states_keep_their_spelling() -> None:
    assert [state.value for state in LeaseState] == [
        "valid",
        "grace",
        "expired",
        "unknown_key",
        "invalid",
        "no_verifier",
        "absent",
    ]


def test_fraction_of_a_second_before_exp_is_still_valid() -> None:
    assert _state(VECTORS.cases[0].token, gen.EXP - 0.001) == LeaseState.VALID


@pytest.mark.parametrize("token", [None, ""])
def test_no_token_is_absent(token: str | None) -> None:
    assert check_lease(token, KEYS, now=gen.IAT) == UnusableLease(LeaseState.ABSENT)


@pytest.mark.parametrize(
    "token",
    [
        "one-part",
        "a.b",
        "a.b.c.d",
        "é.b.c",
        "!!!.b.c",
        "a" * (MAX_LEASE_CHARS + 1),
    ],
)
def test_text_that_is_not_a_compact_jws_is_invalid(token: str) -> None:
    assert _state(token) == LeaseState.INVALID


@pytest.mark.parametrize(
    "header_json",
    [
        b"[]",
        b"not json",
        b"[" * 5000,
        b'{"alg":"none","alg":"ES256","typ":"sharecut-lease+jwt","kid":"test-lease-1"}',
    ],
)
def test_malformed_header_is_invalid(header_json: bytes) -> None:
    token = _token(gen.b64(header_json), gen.encode_json(gen.claims()))

    assert _state(token) == LeaseState.INVALID


@pytest.mark.parametrize(
    "payload_json",
    [
        b"[]",
        b"not json",
        b'{"exp":0,' + json.dumps(gen.claims()).encode()[1:],
        b"\xff",
    ],
)
def test_signed_payload_that_is_not_a_claims_object_is_invalid(payload_json: bytes) -> None:
    token = _token(gen.encode_json(gen.header()), gen.b64(payload_json))

    assert _state(token) == LeaseState.INVALID


@pytest.mark.parametrize("segment", [0, 1, 2])
def test_padded_segments_are_invalid(segment: int) -> None:
    parts = VECTORS.cases[0].token.split(".")
    parts[segment] += "="

    assert _state(".".join(parts)) == LeaseState.INVALID


def test_non_canonical_signature_spelling_is_invalid() -> None:
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    good = VECTORS.cases[0]
    # The last character of 64 bytes carries four unused bits.
    last = alphabet[alphabet.index(good.signature[-1]) ^ 1]

    assert (
        _state(f"{good.protected}.{good.payload}.{good.signature[:-1]}{last}") == LeaseState.INVALID
    )


@pytest.mark.parametrize(
    ("kid", "seed"),
    [(gen.PINNED_KID, gen.PINNED_SEED), (gen.OTHER_KID, gen.OTHER_SEED)],
    ids=["first", "second"],
)
def test_either_pinned_key_verifies_its_own_lease(kid: str, seed: str) -> None:
    keys = KEYS | {gen.OTHER_KID: gen.public_point(gen.OTHER_SEED)}
    protected, payload = gen.encode_json(gen.header(kid=kid)), gen.encode_json(gen.claims())
    token = f"{protected}.{payload}.{gen.sign(f'{protected}.{payload}', seed)}"

    assert check_lease(token, keys, now=gen.IAT).state == LeaseState.VALID


def _compressed(point: bytes) -> bytes:
    return bytes([2 + (point[-1] & 1)]) + point[1:33]


def _hybrid(point: bytes) -> bytes:
    return bytes([6 + (point[-1] & 1)]) + point[1:]


@pytest.mark.parametrize(
    "point",
    [
        b"",
        b"junk",
        b"\x04" * 65,
        _compressed(KEYS[gen.PINNED_KID]),
        KEYS[gen.PINNED_KID] + b"\x00",
        gen.b64(KEYS[gen.PINNED_KID]),
    ],
    ids=["empty", "junk", "off curve", "compressed", "too long", "text"],
)
def test_a_pinned_key_that_is_not_an_uncompressed_point_is_not_usable(point) -> None:
    lease = check_lease(VECTORS.cases[0].token, {gen.PINNED_KID: point}, now=gen.IAT)

    assert lease == UnusableLease(LeaseState.UNKNOWN_KEY)


@pytest.mark.parametrize(
    "point",
    [bytearray(KEYS[gen.PINNED_KID]), memoryview(KEYS[gen.PINNED_KID]), [4] * 65, 65],
    ids=["bytearray", "memoryview", "list", "int"],
)
def test_a_pinned_key_that_is_not_bytes_is_not_usable(point) -> None:
    lease = check_lease(VECTORS.cases[0].token, {gen.PINNED_KID: point}, now=gen.IAT)

    assert lease == UnusableLease(LeaseState.UNKNOWN_KEY)


@pytest.mark.parametrize(
    "respell",
    [_hybrid, lambda point: b"\x02" + point[1:], lambda point: point + b"\x00"],
    ids=["hybrid", "compressed prefix", "too long"],
)
def test_a_wrong_point_is_refused_even_if_the_crypto_backend_takes_it(monkeypatch, respell) -> None:
    point = KEYS[gen.PINNED_KID]
    key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
    monkeypatch.setattr(ec.EllipticCurvePublicKey, "from_encoded_point", lambda *_: key)

    lease = check_lease(VECTORS.cases[0].token, {gen.PINNED_KID: respell(point)}, now=gen.IAT)

    assert lease == UnusableLease(LeaseState.UNKNOWN_KEY)


# Deep enough to exhaust the JSON parser's recursion, and still under the length cap.
_TOO_DEEP = b"[" * 11_000


@pytest.mark.parametrize(
    "token",
    [
        f"{gen.b64(_TOO_DEEP)}.e30.",
        _token(gen.encode_json(gen.header()), gen.b64(_TOO_DEEP)),
    ],
    ids=["header", "signed payload"],
)
def test_json_nested_past_the_recursion_limit_is_invalid(token: str) -> None:
    assert len(token) <= MAX_LEASE_CHARS
    assert _state(token) == LeaseState.INVALID


def test_the_length_cap_vectors_sit_on_the_boundary() -> None:
    lengths = {v.name: len(v.token) for v in VECTORS.cases if "length cap" in v.name}

    assert lengths == {
        "exactly at the length cap": MAX_LEASE_CHARS,
        "one character over the length cap": MAX_LEASE_CHARS + 1,
    }


def test_the_header_cap_vectors_sit_on_the_boundary() -> None:
    lengths = {v.name: len(v.protected) for v in VECTORS.cases if "one byte over" in v.name}
    lengths |= {
        v.name: len(v.protected) for v in VECTORS.cases if "exactly at the header" in v.name
    }

    assert lengths == {
        "header exactly at the header cap": MAX_HEADER_CHARS,
        "header one byte over the header cap": MAX_HEADER_CHARS + 2,
    }


def test_an_unsigned_nested_header_cannot_crash_a_small_thread() -> None:
    probe = (
        "import base64, threading\n"
        "from podcast_mcp.util.entitlement_lease import check_lease\n"
        "header = base64.urlsafe_b64encode(b'[' * 11000).rstrip(b'=').decode()\n"
        "threading.stack_size(256 * 1024)\n"
        "seen = []\n"
        "check = lambda: seen.append(check_lease(header + '.e30.', {}, now=0).state)\n"
        "thread = threading.Thread(target=check)\n"
        "thread.start()\n"
        "thread.join()\n"
        "assert seen == ['invalid']\n"
    )

    subprocess.run([sys.executable, "-c", probe], check=True)


def test_without_cryptography_a_lease_reports_no_verifier(monkeypatch) -> None:
    for name in [n for n in sys.modules if n.split(".")[0] == "cryptography"]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "cryptography", None)

    assert _state(VECTORS.cases[0].token) == LeaseState.NO_VERIFIER
    assert _state(None) == LeaseState.ABSENT


def test_module_imports_without_cryptography() -> None:
    probe = (
        "import sys; sys.modules['cryptography'] = None; import podcast_mcp.util.entitlement_lease"
    )

    subprocess.run([sys.executable, "-c", probe], check=True)
