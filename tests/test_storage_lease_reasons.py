"""Why a hosted project works as Local, read from the lease a provider holds."""

from __future__ import annotations

import logging
import sys
from types import ModuleType

import pytest

from podcast_mcp.extensions.features import FEATURE_ONLINE_ACCOUNT
from podcast_mcp.extensions.registry import FeatureRegistry
from podcast_mcp.models.storage import ProjectStorage, ProjectStorageMode, StorageTarget
from podcast_mcp.services.media import storage_modes
from podcast_mcp.services.media.storage_profiles import ByoProfileStore
from script_loader import load_script

gen: ModuleType = load_script("export_entitlement_lease_vectors", register=True)

WRITABLE, LAPSED, NO_PLAN, STRANGER = (f"ws_{letter * 26}" for letter in "bcde")


class _Lease:
    def __init__(self, token: object) -> None:
        self.value = token

    def token(self) -> str | None:
        return self.value


class _Broken:
    def token(self) -> str | None:
        raise OSError("unreadable")


def _token(kid: str = gen.PINNED_KID, **claims: object) -> str:
    body = gen.encode_json(gen.claims(**claims))
    signing_input = f"{gen.encode_json(gen.header(kid=kid))}.{body}"
    return f"{signing_input}.{gen.sign(signing_input)}"


@pytest.fixture(autouse=True)
def _pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    keys = {gen.PINNED_KID: gen.public_point(gen.PINNED_SEED)}
    monkeypatch.setattr(storage_modes, "pinned_lease_keys", lambda: keys)
    monkeypatch.setattr(storage_modes.time, "time", lambda: gen.IAT)


def _status(source: object, tmp_path, workspace_id: str = WRITABLE) -> storage_modes.StorageStatus:
    hosted = ProjectStorage(
        mode=ProjectStorageMode.HYBRID, target=StorageTarget.HOSTED, workspace_id=workspace_id
    )
    return storage_modes.status_of(
        hosted,
        profiles=ByoProfileStore(tmp_path),
        features=(FEATURE_ONLINE_ACCOUNT,),
        lease_source=source,
    )


@pytest.mark.parametrize(
    ("token", "workspace_id", "reason"),
    [
        (None, WRITABLE, "storage_sign_in_required"),
        ("junk", WRITABLE, "storage_lease_invalid"),
        (_token(kid="test-lease-9"), WRITABLE, "storage_lease_unknown_key"),
        (_token(), WRITABLE, "storage_hosted_unavailable"),
        (_token(), LAPSED, "storage_read_only"),
        (_token(), NO_PLAN, "storage_no_access"),
        (_token(), STRANGER, "storage_workspace_not_member"),
    ],
    ids=[
        "signed out",
        "invalid",
        "unknown key",
        "writable",
        "read only",
        "no access",
        "not a member",
    ],
)
def test_a_lease_names_the_reason_and_the_project_stays_local(
    tmp_path, token: str | None, workspace_id: str, reason: str
) -> None:
    status = _status(_Lease(token), tmp_path, workspace_id)

    assert (status.effective_mode, status.reason) == ("local", reason)
    assert len(status.warnings) == 1


@pytest.mark.parametrize(
    "fields",
    [
        {"access": "read_write", "plan": "pro", "ceiling": "archive"},
        {"access": "metered"},
    ],
    ids=["unknown ceiling", "unknown access"],
)
def test_a_plan_this_version_does_not_know_asks_for_an_update(
    tmp_path, fields: dict[str, object]
) -> None:
    token = _token(workspaces=[gen.workspace("b", **fields)])

    status = _status(_Lease(token), tmp_path)

    assert (status.effective_mode, status.reason) == ("local", "storage_access_unsupported")
    assert "Update ShareCut" in status.warnings[0]


def test_a_build_with_no_pinned_key_says_it_cannot_verify(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage_modes, "pinned_lease_keys", dict)

    status = _status(_Lease(_token()), tmp_path)

    assert status.reason == "storage_lease_no_verifier"
    assert "Update ShareCut" not in status.warnings[0]
    assert _status(_Lease(None), tmp_path).reason == "storage_sign_in_required"


@pytest.mark.parametrize("value", [b"token", 7, {"token": "x"}], ids=["bytes", "int", "dict"])
def test_a_lease_source_that_returns_no_string_reads_as_signed_out(tmp_path, value: object) -> None:
    assert _status(_Lease(value), tmp_path).reason == "storage_sign_in_required"


@pytest.mark.parametrize(
    ("now", "reason"),
    [
        (gen.EXP, "storage_hosted_unavailable"),
        (gen.GRACE_UNTIL, "storage_lease_expired"),
    ],
    ids=["grace", "expired"],
)
def test_grace_counts_as_signed_in_and_expiry_does_not(
    tmp_path, monkeypatch: pytest.MonkeyPatch, now: int, reason: str
) -> None:
    monkeypatch.setattr(storage_modes.time, "time", lambda: now)

    assert _status(_Lease(_token()), tmp_path).reason == reason


def test_a_host_that_cannot_verify_says_so(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "cryptography.exceptions", None)

    assert _status(_Lease(_token()), tmp_path).reason == "storage_lease_no_verifier"


def test_a_failing_lease_source_reads_as_signed_out(
    tmp_path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        assert _status(_Broken(), tmp_path).reason == "storage_sign_in_required"
    assert "lease source failed" in caplog.text


@pytest.mark.parametrize(
    "storage",
    [
        None,
        ProjectStorage(mode=ProjectStorageMode.HYBRID, target=StorageTarget.BYO, byo_profile="x"),
    ],
    ids=["local", "own bucket"],
)
def test_a_project_that_is_not_hosted_never_reads_the_lease(tmp_path, storage) -> None:
    status = storage_modes.status_of(
        storage,
        profiles=ByoProfileStore(tmp_path),
        features=(FEATURE_ONLINE_ACCOUNT,),
        lease_source=_Broken(),
    )

    assert status.reason in (None, "storage_profile_missing")


def test_the_first_lease_source_wins(caplog: pytest.LogCaptureFixture) -> None:
    registry = FeatureRegistry()
    first, second = _Lease(None), _Lease(None)
    registry.add_lease_source(first, source="a")
    with caplog.at_level(logging.WARNING):
        registry.add_lease_source(second, source="b")

    assert registry.lease_source is first
    assert "already provides" in caplog.text


def test_status_reads_the_loaded_extension(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    registry = FeatureRegistry()
    registry.add(FEATURE_ONLINE_ACCOUNT, source="a")
    registry.add_lease_source(_Lease(None), source="a")
    monkeypatch.setattr("podcast_mcp.extensions.loader.load_extensions", lambda: registry)
    hosted = ProjectStorage(
        mode=ProjectStorageMode.HYBRID, target=StorageTarget.HOSTED, workspace_id=WRITABLE
    )

    status = storage_modes.status_of(hosted, profiles=ByoProfileStore(tmp_path))

    assert status.reason == "storage_sign_in_required"
