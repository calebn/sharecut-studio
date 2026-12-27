from __future__ import annotations

import asyncio
import inspect
import json
import socket
import stat
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import storage as storage_tools
from podcast_mcp.models import EpisodeProject, load_project, save_project
from podcast_mcp.models.storage import ProjectStorage, ProjectStorageMode, StorageTarget
from podcast_mcp.services.media import storage_modes, storage_summary
from podcast_mcp.services.media.bucket_setup import BucketSetupError
from podcast_mcp.services.media.storage_modes import (
    StorageModeError,
    ceiling_for,
    check_profile,
    list_profiles,
    plan_storage,
    set_mode,
    status_of,
)
from podcast_mcp.services.media.storage_profiles import (
    SECRETS_FILENAME,
    ByoCredentials,
    ByoProfile,
    ByoProfileError,
    ByoProfileStore,
)

LOCAL, HYBRID, VAULT = ProjectStorageMode
HOSTED, BYO = StorageTarget
runner = CliRunner()
SECRET = "s3cr3t-value-never-in-a-project"


@pytest.fixture
def project(tmp_workspace: Path) -> Path:
    made = EpisodeProject.create("storage_episode", str(tmp_workspace))
    made.ensure_dirs()
    return save_project(made)


@pytest.fixture
def profiles(tmp_path: Path) -> ByoProfileStore:
    store = ByoProfileStore(tmp_path / "profiles")
    store.add(
        ByoProfile("studio", "https://s3.example.test", "auto", "media"),
        ByoCredentials("AKIA-TEST", SECRET),
    )
    return store


@pytest.fixture
def host_profiles(profiles: ByoProfileStore, monkeypatch: pytest.MonkeyPatch) -> ByoProfileStore:
    for module in (storage_modes, storage_summary):
        monkeypatch.setattr(module, "ByoProfileStore", lambda: profiles)
    return profiles


def _saved(project: Path) -> dict[str, Any]:
    return json.loads(project.read_text(encoding="utf-8"))


def test_effective_mode_needs_a_ceiling_the_caller_resolves(profiles: ByoProfileStore) -> None:
    byo = ProjectStorage(mode=HYBRID, target=BYO, byo_profile="studio")
    assert ceiling_for(byo, profiles=profiles, features=()) == (HYBRID, None, [])
    assert ceiling_for(None, profiles=profiles, features=())[0] is VAULT
    assert status_of(byo, profiles=profiles, features=()).effective_mode == "hybrid"


def test_i6_a_project_naming_a_missing_profile_opens_as_local_with_a_warning(
    project: Path, profiles: ByoProfileStore
) -> None:
    made = load_project(project)
    made.storage = ProjectStorage(mode=HYBRID, target=BYO, byo_profile="gone")
    save_project(made)
    status = status_of(load_project(project).storage, profiles=profiles, features=())
    assert (status.stored_mode, status.effective_mode) == ("hybrid", "local")
    assert "gone" in status.warnings[0]
    assert _saved(project)["storage"]["mode"] == "hybrid"


def test_i6_a_hosted_project_opens_as_local_without_the_account_feature(
    profiles: ByoProfileStore,
) -> None:
    hosted = ProjectStorage(mode=HYBRID, target=HOSTED, workspace_id="w1")
    for features in ((), ("online.account",)):
        status = status_of(hosted, profiles=profiles, features=features)
        assert status.effective_mode == "local" and status.warnings


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"mode": VAULT, "target": BYO, "byo_profile": "studio"}, "storage_vault_unavailable"),
        ({"mode": VAULT}, "storage_vault_unavailable"),
        ({"mode": HYBRID}, "storage_hosted_unavailable"),
        ({"mode": HYBRID, "target": HOSTED, "byo_profile": "studio"}, "storage_hosted_unavailable"),
        ({"mode": HYBRID, "target": BYO}, "storage_profile_required"),
        ({"mode": HYBRID, "target": BYO, "byo_profile": "nope"}, "storage_profile_unknown"),
        ({"mode": LOCAL, "byo_profile": "studio"}, "storage_local_takes_no_target"),
    ],
)
def test_i6_set_refuses_what_this_computer_cannot_honour(
    profiles: ByoProfileStore, kwargs: dict[str, Any], code: str
) -> None:
    with pytest.raises(StorageModeError) as raised:
        plan_storage(None, profiles=profiles, **kwargs)
    assert raised.value.code == code


def test_set_local_is_refused_while_a_hosted_workspace_is_linked(
    profiles: ByoProfileStore,
) -> None:
    linked = ProjectStorage(mode=HYBRID, target=HOSTED, workspace_id="w1")
    with pytest.raises(StorageModeError) as raised:
        plan_storage(linked, LOCAL, profiles=profiles)
    assert raised.value.code == "storage_workspace_linked"


def test_set_mode_is_a_dry_run_unless_applied(
    project: Path, host_profiles: ByoProfileStore
) -> None:
    before = project.read_bytes()
    plan = set_mode(str(project), HYBRID, target=BYO, byo_profile="studio")
    assert plan["dry_run"] is True and plan["applied"] is False and plan["changed"] is True
    assert plan["to"] == {"mode": "hybrid", "target": "byo", "byo_profile": "studio"}
    assert project.read_bytes() == before


def test_set_mode_builds_a_new_frozen_storage_and_set_local_removes_the_key(
    project: Path, host_profiles: ByoProfileStore
) -> None:
    done = set_mode(str(project), HYBRID, target=BYO, byo_profile="studio", apply=True)
    assert done["applied"] is True
    first = load_project(project).storage
    assert first == ProjectStorage(mode=HYBRID, target=BYO, byo_profile="studio")
    assert set(_saved(project)["storage"]) <= set(ProjectStorage.model_fields)

    again = set_mode(str(project), HYBRID, target=BYO, byo_profile="studio", apply=True)
    assert again["changed"] is False and again["applied"] is False

    set_mode(str(project), LOCAL, apply=True)
    assert load_project(project).storage is None
    assert "storage" not in _saved(project)


def test_a_mode_change_is_project_metadata_and_adds_no_undo_step(
    project: Path, host_profiles: ByoProfileStore
) -> None:
    from podcast_mcp.services.app import ProjectWorkspace

    before = len(ProjectWorkspace.open(str(project)).project.history.entries)
    set_mode(str(project), HYBRID, target=BYO, byo_profile="studio", apply=True)
    assert len(ProjectWorkspace.open(str(project)).project.history.entries) == before


def test_i3_no_credential_reaches_the_project_file(
    project: Path, host_profiles: ByoProfileStore
) -> None:
    set_mode(str(project), HYBRID, target=BYO, byo_profile="studio", apply=True)
    text = project.read_text(encoding="utf-8")
    assert SECRET not in text and "AKIA-TEST" not in text
    for snapshot in project.parent.rglob("*.json"):
        assert SECRET not in snapshot.read_text(encoding="utf-8")


def test_i4_local_mode_makes_no_network_call(
    project: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[object] = []

    def spy(*args: object, **kwargs: object) -> None:
        calls.append(args)
        raise AssertionError("network used")

    monkeypatch.setattr(socket.socket, "connect", spy)
    monkeypatch.setattr(socket, "create_connection", spy)
    empty = ByoProfileStore(tmp_path / "none")
    assert status_of(None, profiles=empty, features=()).effective_mode == "local"
    assert (
        storage_summary.read_status(str(project), profiles=empty, features=()).stored_mode
        == "local"
    )
    assert set_mode(str(project), LOCAL, apply=True, profiles=empty)["changed"] is False
    assert json.loads(storage_tools.storage_status_tool(str(project)))["effective_mode"] == "local"
    assert calls == []


def test_i5_mcp_and_cli_report_the_same_result(
    project: Path, host_profiles: ByoProfileStore
) -> None:
    args = [str(project), "hybrid", "--target", "byo", "--profile", "studio", "--json"]
    cli_plan = json.loads(runner.invoke(app, ["storage", "set-mode", *args]).output)
    mcp_plan = json.loads(
        storage_tools.storage_set_mode_tool(str(project), "hybrid", "byo", "studio")
    )
    assert cli_plan == mcp_plan

    applied = runner.invoke(app, ["storage", "set-mode", *args, "--apply"])
    assert applied.exit_code == 0 and json.loads(applied.output)["applied"] is True
    cli_status = json.loads(
        runner.invoke(app, ["storage", "status", str(project), "--json"]).output
    )
    assert cli_status == json.loads(storage_tools.storage_status_tool(str(project)))
    assert cli_status["effective_mode"] == "hybrid"

    assert json.loads(
        runner.invoke(app, ["storage", "byo", "list", "--json"]).output
    ) == json.loads(storage_tools.storage_byo_list_tool())


def test_the_cli_reports_a_refusal_with_its_code(
    project: Path, host_profiles: ByoProfileStore
) -> None:
    result = runner.invoke(app, ["storage", "set-mode", str(project), "vault", "--target", "byo"])
    assert result.exit_code != 0
    assert "storage_vault_unavailable" in result.output


def test_the_tools_are_registered_and_none_takes_or_returns_a_secret(
    host_profiles: ByoProfileStore,
) -> None:
    names = {
        "storage_status_tool",
        "storage_set_mode_tool",
        "storage_byo_list_tool",
        "storage_byo_check_tool",
    }
    listed = {t.name: t for t in asyncio.run(mcp_server.mcp.list_tools())}
    assert names <= set(listed)
    for name in names:
        params = set(inspect.signature(getattr(storage_tools, name)).parameters)
        assert not any(w in p for p in params for w in ("secret", "key", "password", "token"))
    assert not {"storage_byo_add_tool", "storage_byo_remove_tool"} & set(listed)
    shown = storage_tools.storage_byo_list_tool()
    assert SECRET not in shown and "AKIA-TEST" not in shown
    assert json.loads(shown)[0] == {
        "name": "studio",
        "endpoint_url": "https://s3.example.test",
        "region": "auto",
        "bucket": "media",
        "has_key": True,
    }


def test_the_guest_allowlist_has_no_storage_tool() -> None:
    from podcast_mcp.services.remote_mcp.allowlist import ALL_GUEST_TOOLS

    assert not any(name.startswith("storage_") for name in ALL_GUEST_TOOLS)


def test_byo_add_keeps_the_key_in_a_private_file_and_remove_deletes_it(tmp_path: Path) -> None:
    store = ByoProfileStore(tmp_path / "cfg")
    store.add(
        ByoProfile("a", "https://s3.example.test", "auto", "media"), ByoCredentials("id", SECRET)
    )
    secrets = tmp_path / "cfg" / SECRETS_FILENAME
    assert stat.S_IMODE(secrets.stat().st_mode) == 0o600
    assert SECRET not in (tmp_path / "cfg" / "storage-profiles.json").read_text(encoding="utf-8")
    with pytest.raises(ByoProfileError) as exists:
        store.add(ByoProfile("a", "https://x.test", "auto", "m"), ByoCredentials("id", SECRET))
    assert exists.value.code == "storage_profile_exists"
    assert store.remove("a") is True and store.remove("a") is False
    assert store.get("a") is None and SECRET not in secrets.read_text(encoding="utf-8")


def test_a_group_readable_secret_file_is_refused(tmp_path: Path) -> None:
    store = ByoProfileStore(tmp_path)
    store.add(ByoProfile("a", "https://s3.example.test", "auto", "m"), ByoCredentials("id", "s"))
    (tmp_path / SECRETS_FILENAME).chmod(0o644)
    with pytest.raises(PermissionError):
        store.has_credentials("a")


@pytest.mark.parametrize("name", ["", "Bad Name", "-lead", "a/b", "x" * 65])
def test_a_profile_name_is_checked(tmp_path: Path, name: str) -> None:
    with pytest.raises(ByoProfileError):
        ByoProfileStore(tmp_path).add(
            ByoProfile(name, "https://x.test", "auto", "m"), ByoCredentials("id", "s")
        )


def test_byo_check_uses_the_profile_key_and_reports_an_unreachable_bucket(
    profiles: ByoProfileStore,
) -> None:
    seen: list[Any] = []

    def reachable(config: Any) -> str:
        seen.append(config)
        return "sha256"

    ok = check_profile("studio", profiles=profiles, probe=reachable)
    assert ok["reachable"] is True and seen[0].access_key_id == "AKIA-TEST"
    assert SECRET not in json.dumps(ok)

    def refuses(config: Any) -> str:
        raise BucketSetupError("could not reach the bucket")

    assert check_profile("studio", profiles=profiles, probe=refuses)["reachable"] is False
    with pytest.raises(StorageModeError) as unknown:
        check_profile("nope", profiles=profiles, probe=reachable)
    assert unknown.value.code == "storage_profile_unknown"


def test_byo_add_cli_takes_the_secret_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "cli"))
    empty_list = runner.invoke(app, ["storage", "byo", "list"])
    assert empty_list.exit_code == 0
    assert "No buckets yet." in empty_list.output
    assert "profile" not in empty_list.output.lower()

    result = runner.invoke(
        app,
        ["storage", "byo", "add", "mine", "--endpoint", "https://s3.example.test", "--bucket", "b"],
        env={
            "PODCAST_CONFIG_DIR": str(tmp_path / "cli"),
            "PODCAST_STORAGE_ACCESS_KEY_ID": "id",
            "PODCAST_STORAGE_SECRET_ACCESS_KEY": SECRET,
        },
    )
    assert result.exit_code == 0 and SECRET not in result.output
    assert "Saved bucket mine." in result.output
    assert "profile" not in result.output.lower()
    assert ByoProfileStore(tmp_path / "cli").get("mine") is not None

    removed = runner.invoke(app, ["storage", "byo", "remove", "mine"])
    assert removed.exit_code == 0
    assert "Removed bucket mine." in removed.output
    missing = runner.invoke(app, ["storage", "byo", "remove", "mine"])
    assert missing.exit_code == 1
    assert "There is no bucket named mine." in missing.stderr
    assert "profile" not in (removed.output + missing.stderr).lower()


def test_no_byo_object_shows_the_secret_in_repr_str_or_dump(profiles: ByoProfileStore) -> None:
    config = profiles.object_store_config("studio")
    assert config is not None
    credentials = ByoCredentials("id", SECRET)
    profile = profiles.get("studio")
    status = status_of(
        ProjectStorage(mode=HYBRID, target=BYO, byo_profile="studio"),
        profiles=profiles,
        features=(),
    )
    block = ProjectStorage(mode=HYBRID, target=BYO, byo_profile="studio")
    for obj in (config, credentials, profile, status, block):
        assert SECRET not in repr(obj) and SECRET not in str(obj)
    for dumped in (
        block.model_dump(mode="json"),
        status.wire(),
        profile.wire() if profile else {},
        list_profiles(profiles=profiles),
    ):
        assert SECRET not in json.dumps(dumped)


def _loosen(store_root: Path) -> None:
    (store_root / SECRETS_FILENAME).chmod(0o644)


def test_a_loose_secrets_file_downgrades_a_byo_project_instead_of_crashing(
    project: Path, tmp_path: Path, profiles: ByoProfileStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.media.storage_summary import read_status

    made = load_project(project)
    made.storage = ProjectStorage(mode=HYBRID, target=BYO, byo_profile="studio")
    save_project(made)
    _loosen(tmp_path / "profiles")
    status = read_status(str(project), profiles=profiles, features=())
    assert (status.stored_mode, status.effective_mode) == ("hybrid", "local")
    assert "storage_secrets_not_private" in status.warnings[0]
    assert SECRET not in json.dumps(status.wire())
    for module in (storage_modes, storage_summary):
        monkeypatch.setattr(module, "ByoProfileStore", lambda: profiles)
    tool = json.loads(storage_tools.storage_status_tool(str(project)))
    assert tool["effective_mode"] == "local"
    assert "storage_secrets_not_private" in tool["warnings"][0]
    rows = list_profiles(profiles=profiles)
    assert rows[0]["has_key"] is False
    assert "storage_secrets_not_private" in rows[0]["warning"] and SECRET not in json.dumps(rows)
    cli = runner.invoke(app, ["storage", "byo", "list"])
    assert cli.exit_code == 0 and "storage_secrets_not_private" in cli.output


def test_a_loose_secrets_file_still_refuses_writes(
    tmp_path: Path, profiles: ByoProfileStore, project: Path
) -> None:
    _loosen(tmp_path / "profiles")
    with pytest.raises(PermissionError):
        profiles.remove("studio")
    with pytest.raises(PermissionError):
        profiles.add(ByoProfile("b", "https://x.test", "auto", "m"), ByoCredentials("i", "s"))
    with pytest.raises(PermissionError):
        plan_storage(None, HYBRID, target=BYO, byo_profile="studio", profiles=profiles)


@pytest.mark.parametrize("kwargs", [{"target": BYO}, {"byo_profile": "studio"}])
def test_set_mode_local_refuses_a_non_default_target_or_profile(
    profiles: ByoProfileStore, kwargs: dict[str, Any]
) -> None:
    with pytest.raises(StorageModeError) as refused:
        plan_storage(None, LOCAL, profiles=profiles, **kwargs)
    assert refused.value.code == "storage_local_takes_no_target"


def test_switching_a_workspace_linked_project_to_byo_is_refused(profiles: ByoProfileStore) -> None:
    linked = ProjectStorage(mode=HYBRID, target=HOSTED, workspace_id="w1")
    with pytest.raises(StorageModeError) as refused:
        plan_storage(linked, HYBRID, target=BYO, byo_profile="studio", profiles=profiles)
    assert refused.value.code == "storage_workspace_linked"


def _snapshot(root: Path) -> dict[str, str | None]:
    return {
        name: (root / name).read_text(encoding="utf-8") if (root / name).exists() else None
        for name in (SECRETS_FILENAME, "storage-profiles.json")
    }


def _fail_second_write(monkeypatch: pytest.MonkeyPatch) -> None:
    from podcast_mcp.services.media import storage_profiles

    real = storage_profiles.write_json_atomic
    calls = {"n": 0}

    def flaky(path: Path, payload: Any, **kwargs: Any) -> Path:
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk full")
        return real(path, payload, **kwargs)

    monkeypatch.setattr(storage_profiles, "write_json_atomic", flaky)


def test_a_failed_add_leaves_no_orphan_key_on_a_fresh_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "fresh"
    store = ByoProfileStore(root)
    _fail_second_write(monkeypatch)
    with pytest.raises(OSError):
        store.add(ByoProfile("a", "https://x.test", "auto", "m"), ByoCredentials("id", SECRET))
    assert _snapshot(root) == {SECRETS_FILENAME: None, "storage-profiles.json": None}


def test_a_failed_add_and_a_failed_remove_restore_both_files(
    tmp_path: Path, profiles: ByoProfileStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "profiles"
    before = _snapshot(root)
    _fail_second_write(monkeypatch)
    with pytest.raises(OSError):
        profiles.add(
            ByoProfile("other", "https://x.test", "auto", "m"), ByoCredentials("id", "other-secret")
        )
    assert _snapshot(root) == before
    monkeypatch.undo()
    _fail_second_write(monkeypatch)
    with pytest.raises(OSError):
        profiles.remove("studio")
    assert _snapshot(root) == before
    assert stat.S_IMODE((root / SECRETS_FILENAME).stat().st_mode) == 0o600


def test_byo_add_help_says_the_secret_comes_only_from_env_or_prompt() -> None:
    result = runner.invoke(app, ["storage", "byo", "add", "--help"])
    assert "--secret-access-key" not in result.output
    assert "PODCAST_STORAGE_SECRET_ACCESS_KEY" in " ".join(result.output.split())


def test_diagnostics_redaction_knows_stored_profile_keys(tmp_path: Path, monkeypatch) -> None:
    from podcast_mcp.config.runtime import configured_secrets

    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path))
    store = ByoProfileStore(tmp_path)
    store.add(
        ByoProfile("main", "https://s3.example.test", "auto", "bucket"),
        ByoCredentials("AKIAEXAMPLEKEY01", "s3cr3t-value-for-redaction"),
    )
    found = configured_secrets(environ={})
    assert "s3cr3t-value-for-redaction" in found
    assert "AKIAEXAMPLEKEY01" in found
