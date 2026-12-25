"""The host key file and capability rows: private, self-checked and never repaired (#5268)."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import pytest

from podcast_mcp.engines.guest_inbox_wire import (
    SUITE_2,
    CapabilityId,
    KeyId,
    key_id,
    link_root_for,
    link_secret_for,
    take_ref_for,
)
from podcast_mcp.services.record.inbox.capabilities import CapabilityRow, FileCapabilities
from podcast_mcp.services.record.inbox.cipher import xwing_public_key
from podcast_mcp.services.record.inbox.keys import FileInboxKeys, InboxKeyGeneration
from podcast_mcp.services.record.inbox.private_json import checksum
from podcast_mcp.util.coded_error import HostSetupError

ROOT = bytes(range(32))
LINK_ROOT = bytes(range(32, 64))
RECOVERY_PK = xwing_public_key(bytes(range(64, 96)))
CAPABILITY = CapabilityId(b"c" * 16)


@pytest.fixture
def keys(tmp_path: Path) -> FileInboxKeys:
    return FileInboxKeys(tmp_path / "guest-inbox")


@pytest.fixture
def generation(keys: FileInboxKeys) -> InboxKeyGeneration:
    return keys.add(ROOT, LINK_ROOT, RECOVERY_PK)


def row(generation: InboxKeyGeneration, **changes: object) -> CapabilityRow:
    values: dict = {
        "capability_id": CAPABILITY,
        "workspace_ref": "ws_main",
        "session_id": "room1",
        "participant_id": "p_aa",
        "takes": (0, 1),
        "max_segments_per_take": 4,
        "max_bytes": 10**9,
        "inbox_key_id": generation.key_id,
        "recovery_key_id": key_id(RECOVERY_PK),
    }
    return CapabilityRow(**{**values, **changes})


def test_nothing_is_set_up_until_a_key_is_added(keys: FileInboxKeys) -> None:
    assert not keys.is_set_up()
    assert keys.generation(KeyId(b"\x00" * 8)) is None
    assert not keys.folder.exists()


def test_a_key_is_private_and_found_by_its_id(
    keys: FileInboxKeys, generation: InboxKeyGeneration
) -> None:
    assert keys.is_set_up()
    assert keys.generation(generation.key_id) == generation
    assert key_id(xwing_public_key(generation.inbox_sk)) == generation.key_id
    assert generation.public_keys.inbox_pk == xwing_public_key(generation.inbox_sk)
    assert generation.public_keys.recovery_pk == RECOVERY_PK
    if os.name == "posix":
        assert keys.path.stat().st_mode & 0o777 == 0o600
        assert keys.folder.stat().st_mode & 0o777 == 0o700


def test_an_added_generation_never_changes(
    keys: FileInboxKeys, generation: InboxKeyGeneration
) -> None:
    before = keys.path.read_bytes()
    assert keys.add(ROOT, LINK_ROOT, RECOVERY_PK) == generation
    with pytest.raises(HostSetupError, match="already"):
        keys.add(ROOT, bytes(32), RECOVERY_PK)
    assert keys.path.read_bytes() == before
    other = keys.add(b"\x07" * 32, LINK_ROOT, RECOVERY_PK)
    assert keys.generation(generation.key_id) == generation
    assert keys.generation(other.key_id) == other


def _break(path: Path, change: str) -> None:
    data = json.loads(path.read_text())
    name = next(iter(data["generations"]))
    if change == "link_root":
        data["generations"][name]["link_root"] = "00" * 32
    elif change == "newer":
        data["version"] = 3
    elif change == "x25519":
        data["version"] = 1
    elif change == "short_recovery":
        row = data["generations"][name]
        row["recovery_pk"] = row["recovery_pk"][:64]
        row["check"] = checksum(row)
    elif change == "moved":
        data["generations"] = {"00" * 8: data["generations"][name]}
    path.write_text("{" if change == "truncated" else json.dumps(data))


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("link_root", "inbox_keys_damaged"),
        ("truncated", "inbox_keys_damaged"),
        ("newer", "inbox_keys_newer"),
        ("x25519", "inbox_keys_damaged"),
        ("short_recovery", "inbox_keys_damaged"),
        ("moved", None),
    ],
)
def test_a_damaged_key_file_is_reported_and_left_alone(
    keys: FileInboxKeys, generation: InboxKeyGeneration, change: str, code: str | None
) -> None:
    _break(keys.path, change)
    broken = keys.path.read_bytes()
    wanted = KeyId(b"\x00" * 8) if change == "moved" else generation.key_id

    with pytest.raises(HostSetupError) as caught:
        keys.generation(wanted)

    assert caught.value.code == (code or "inbox_keys_damaged")
    assert keys.path.read_bytes() == broken


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_a_key_file_others_can_read_is_refused(
    keys: FileInboxKeys, generation: InboxKeyGeneration
) -> None:
    keys.path.chmod(0o644)
    with pytest.raises(HostSetupError) as caught:
        keys.generation(generation.key_id)
    assert caught.value.code == "inbox_keys_not_private"
    assert keys.path.stat().st_mode & 0o777 == 0o644


def test_a_capability_row_recomputes_its_take_refs(
    keys: FileInboxKeys, generation: InboxKeyGeneration
) -> None:
    capabilities = FileCapabilities(keys, keys.folder)
    assert capabilities.get(CAPABILITY) is None
    capabilities.add(row(generation))
    capabilities.add(row(generation))

    scope = capabilities.get(CAPABILITY)

    assert scope is not None
    secret = link_secret_for(LINK_ROOT, CAPABILITY, "p_aa")
    assert scope.capability.take_refs == {take_ref_for(secret, "room1", t) for t in (0, 1)}
    assert (scope.session_id, scope.participant_id, scope.takes) == ("room1", "p_aa", (0, 1))
    assert scope.capability.suite_id == SUITE_2
    assert scope.capability.public_keys == generation.public_keys
    with pytest.raises(HostSetupError, match="already"):
        capabilities.add(row(generation, takes=(0,)))


@pytest.mark.parametrize("text", ["{", '{"version": 1}', None])
def test_a_damaged_capability_row_is_an_error_not_an_absent_row(
    keys: FileInboxKeys, generation: InboxKeyGeneration, text: str | None
) -> None:
    capabilities = FileCapabilities(keys, keys.folder)
    capabilities.add(row(generation))
    path = next(capabilities.folder.glob("*.json"))
    if text is None:
        data = json.loads(path.read_text())
        data["takes"] = [5]
        text = json.dumps(data)
    path.write_text(text)

    with pytest.raises(HostSetupError) as caught:
        capabilities.get(CAPABILITY)

    assert caught.value.code == "inbox_capability_damaged"
    assert path.read_text() == text


def _rewrite_row(capabilities: FileCapabilities, **fields: str) -> None:
    """Change a written row and keep its checksum, as a row written by another build would be."""
    path = next(capabilities.folder.glob("*.json"))
    data = {**json.loads(path.read_text()), **fields}
    data["check"] = checksum(data)
    path.write_text(json.dumps(data))


def test_a_row_is_refused_before_writing_unless_its_keys_are_here(
    keys: FileInboxKeys, generation: InboxKeyGeneration
) -> None:
    capabilities = FileCapabilities(keys, keys.folder)
    with pytest.raises(HostSetupError) as missing:
        capabilities.add(row(generation, inbox_key_id=KeyId(b"\x01" * 8)))
    with pytest.raises(HostSetupError) as wrong:
        capabilities.add(row(generation, recovery_key_id=KeyId(b"\x02" * 8)))
    assert (missing.value.code, wrong.value.code) == (
        "inbox_capability_no_key",
        "inbox_capability_bad_keys",
    )
    assert not capabilities.folder.exists() or not any(capabilities.folder.iterdir())


def test_a_stored_row_whose_recovery_key_is_not_its_generations_is_damaged(
    keys: FileInboxKeys, generation: InboxKeyGeneration
) -> None:
    capabilities = FileCapabilities(keys, keys.folder)
    capabilities.add(row(generation))
    _rewrite_row(capabilities, recovery_key_id="02" * 8)
    with pytest.raises(HostSetupError) as caught:
        capabilities.get(CAPABILITY)
    assert caught.value.code == "inbox_capability_damaged"


def test_a_stored_row_for_a_missing_key_is_an_error(
    keys: FileInboxKeys, generation: InboxKeyGeneration
) -> None:
    capabilities = FileCapabilities(keys, keys.folder)
    capabilities.add(row(generation))
    _rewrite_row(capabilities, inbox_key_id="01" * 8)
    with pytest.raises(HostSetupError) as caught:
        capabilities.get(CAPABILITY)
    assert caught.value.code == "inbox_capability_no_key"


@pytest.mark.parametrize(
    ("inbox_root", "link_root", "recovery_pk"),
    [
        (ROOT, LINK_ROOT, RECOVERY_PK[:32]),
        (ROOT, LINK_ROOT, b"\xff" * len(RECOVERY_PK)),
        (ROOT[:16], LINK_ROOT, RECOVERY_PK),
        (ROOT, LINK_ROOT + b"\x00", RECOVERY_PK),
    ],
    ids=["x25519_recovery", "not_a_key", "short_root", "long_link_root"],
)
def test_bad_key_values_are_refused_before_anything_is_written(
    keys: FileInboxKeys, inbox_root: bytes, link_root: bytes, recovery_pk: bytes
) -> None:
    with pytest.raises(HostSetupError) as caught:
        keys.add(inbox_root, link_root, recovery_pk)
    assert caught.value.code == "inbox_keys_bad_input"
    assert not keys.path.exists()
    assert keys.add(ROOT, LINK_ROOT, RECOVERY_PK).recovery_pk == RECOVERY_PK


def test_secrets_stay_out_of_reprs_logs_and_errors(
    keys: FileInboxKeys, generation: InboxKeyGeneration, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    seen = [repr(generation), repr(keys), str(generation)]
    _break(keys.path, "link_root")
    with pytest.raises(HostSetupError) as caught:
        keys.generation(generation.key_id)
    seen += [str(caught.value), repr(caught.value), caplog.text]
    root = link_root_for(b"\x01" * 32, generation.key_id)
    for secret in (ROOT, LINK_ROOT, generation.inbox_sk, root):
        for text in seen:
            assert secret.hex() not in text and repr(secret) not in text
