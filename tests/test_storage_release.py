from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from mcp.types import CallToolResult, TextContent
from tests.test_storage_restore import ALPHA, BRAVO, KEY_ID, SECRET, MemStore, _make
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.config.runtime import ObjectStoreConfig
from podcast_mcp.mcp.tools import storage as storage_tools
from podcast_mcp.models import EpisodeProject, load_project, save_project
from podcast_mcp.models.episode import SourceRecording
from podcast_mcp.models.storage import ProjectStorage, ProjectStorageMode, StorageTarget
from podcast_mcp.models.video import MediaStorage
from podcast_mcp.project.store import (
    WriteGrantKind,
    snapshot_from_project,
    snapshots_equal,
    write_grant,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HistoryService, TimelineService
from podcast_mcp.services.document_sync import submit_host_history_command
from podcast_mcp.services.media import (
    storage_modes,
    storage_release,
    storage_restore,
    storage_sync,
)
from podcast_mcp.services.media.storage_modes import StorageModeError, set_mode
from podcast_mcp.services.media.storage_profiles import ByoCredentials, ByoProfile, ByoProfileStore
from podcast_mcp.services.media.storage_release import StorageReleaseError, release_local
from podcast_mcp.services.media.storage_restore import restore_local
from podcast_mcp.services.media.storage_sync import (
    StorageSyncError,
    SyncStore,
    ledger_path,
    sync_project,
)

runner = CliRunner()
HYBRID = ProjectStorageMode.HYBRID


@pytest.fixture(autouse=True)
def _dispatcher_grant() -> Iterator[None]:
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


@pytest.fixture
def store() -> MemStore:
    return MemStore()


@pytest.fixture
def factory(store: MemStore) -> Callable[[ObjectStoreConfig], SyncStore]:
    return lambda _config: store


@pytest.fixture
def profiles(tmp_path: Path) -> ByoProfileStore:
    made = ByoProfileStore(tmp_path / "profiles")
    made.add(
        ByoProfile("studio", "https://s3.example.test", "auto", "media"),
        ByoCredentials(KEY_ID, SECRET),
    )
    return made


@pytest.fixture
def host(
    profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> ByoProfileStore:
    for module in (storage_sync, storage_restore, storage_release, storage_modes):
        monkeypatch.setattr(module, "ByoProfileStore", lambda: profiles)
    for module in (storage_sync, storage_restore, storage_release):
        monkeypatch.setattr(module, "ObjectStoreClient", lambda _config: store)
    return profiles


@pytest.fixture
def project(tmp_workspace: Path) -> Path:
    return _make(tmp_workspace, {"a.wav": ALPHA, "b.wav": BRAVO})


def _raw(project: Path) -> Path:
    return load_project(project).raw_dir()


def _sync(project: Path, profiles: ByoProfileStore, store: MemStore) -> Any:
    return sync_project(str(project), profiles=profiles, client_factory=lambda _c: store)


def _release(
    project: Path, profiles: ByoProfileStore, store: MemStore, *, apply: bool = True, **kw: Any
) -> Any:
    return release_local(
        str(project), profiles=profiles, client_factory=lambda _c: store, apply=apply, **kw
    )


def _restore(project: Path, profiles: ByoProfileStore, store: MemStore, **kw: Any) -> Any:
    return restore_local(str(project), profiles=profiles, client_factory=lambda _c: store, **kw)


def _statuses(result: Any) -> dict[str, str]:
    return {item["path"]: item["status"] for item in result.items}


def _remote(project: Path, name: str = "a") -> Any:
    source = next(s for s in load_project(project).sources if s.id == name)
    return None if source.storage is None else source.storage.remote


@pytest.fixture
def synced(project: Path, profiles: ByoProfileStore, store: MemStore) -> Path:
    assert _sync(project, profiles, store).wire()["uploaded"] == 2
    return project


def test_a_dry_run_writes_and_deletes_nothing(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    raw = _raw(synced)
    project_bytes = synced.read_bytes()
    ledger_bytes = ledger_path(load_project(synced)).read_bytes()
    stamps = {p.name: p.stat() for p in raw.iterdir()}

    result = _release(synced, profiles, store, apply=False)

    assert _statuses(result) == {"raw/a.wav": "would_release", "raw/b.wav": "would_release"}
    wire = result.wire()
    assert (wire["bytes_to_free"], wire["bytes_freed"], wire["apply"]) == (
        len(ALPHA) + len(BRAVO),
        0,
        False,
    )
    assert synced.read_bytes() == project_bytes
    assert ledger_path(load_project(synced)).read_bytes() == ledger_bytes
    assert {p.name: p.stat() for p in raw.iterdir()} == stamps
    assert store.downloads == []
    assert any("restore-local" in w for w in wire["warnings"])


def test_apply_frees_only_the_verified_files_and_records_them_first(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    raw = _raw(synced)
    (raw / "a.proxy.mp3").write_bytes(b"proxy")

    result = _release(synced, profiles, store)

    assert _statuses(result) == {"raw/a.wav": "released", "raw/b.wav": "released"}
    assert result.wire()["bytes_freed"] == len(ALPHA) + len(BRAVO)
    assert sorted(p.name for p in raw.iterdir()) == ["a.proxy.mp3"]
    for name, data in (("a", ALPHA), ("b", BRAVO)):
        remote = _remote(synced, name)
        assert remote.released is True
        assert remote.sha256 == hashlib.sha256(data).hexdigest()
        assert remote.size_bytes == len(data)
        assert remote.profile == "studio"
        stored = next(s for s in load_project(synced).sources if s.id == name).storage
        assert stored is not None and stored.mode == "copy"
    assert result.wire()["failures"] == 0


def test_a_second_release_is_a_no_op(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _release(synced, profiles, store)
    project_bytes = synced.read_bytes()

    again = _release(synced, profiles, store)

    assert set(_statuses(again).values()) == {"already_released"}
    assert again.failures == 0
    assert synced.read_bytes() == project_bytes


def test_a_source_selection_frees_only_that_source(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    result = _release(synced, profiles, store, sources=["raw/b.wav"])

    assert _statuses(result) == {"raw/b.wav": "released"}
    assert (_raw(synced) / "a.wav").exists()
    assert not (_raw(synced) / "b.wav").exists()
    assert _remote(synced, "a") is None
    with pytest.raises(StorageReleaseError) as raised:
        _release(synced, profiles, store, sources=["raw/nope.wav"])
    assert raised.value.code == "storage_release_unknown_source"


def test_a_reference_source_is_never_freed(
    tmp_workspace: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    made = EpisodeProject.create("ref_episode", str(tmp_workspace))
    made.ensure_dirs()
    (made.raw_dir() / "a.wav").write_bytes(ALPHA)
    made.sources.append(
        SourceRecording(id="a", path="raw/a.wav", storage=MediaStorage(mode="reference"))
    )
    made.storage = ProjectStorage(mode=HYBRID, target=StorageTarget.BYO, byo_profile="studio")
    path = save_project(made)
    _sync(path, profiles, store)

    result = _release(path, profiles, store)

    assert _statuses(result) == {"raw/a.wav": "skipped_reference"}
    assert (_raw(path) / "a.wav").read_bytes() == ALPHA
    assert result.failures == 0


def test_a_linked_source_is_never_freed(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    raw = _raw(synced)
    outside = raw.parent / "elsewhere.wav"
    outside.write_bytes(ALPHA)
    (raw / "a.wav").unlink()
    (raw / "a.wav").symlink_to(outside)
    os.link(raw / "b.wav", raw.parent / "b-twin.wav")

    result = _release(synced, profiles, store)

    assert _statuses(result) == {"raw/a.wav": "skipped_reference", "raw/b.wav": "skipped_reference"}
    assert outside.read_bytes() == ALPHA
    assert (raw / "b.wav").read_bytes() == BRAVO


def test_a_changed_local_file_is_skipped(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    (_raw(synced) / "a.wav").write_bytes(b"edited by the user")

    result = _release(synced, profiles, store)

    assert _statuses(result) == {"raw/a.wav": "local_changed", "raw/b.wav": "released"}
    assert (_raw(synced) / "a.wav").read_bytes() == b"edited by the user"
    assert _remote(synced, "a") is None
    assert result.failures == 1


def test_a_missing_bucket_object_is_skipped(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    key = next(k for k, (data, _m) in store.objects.items() if data == ALPHA)
    del store.objects[key]

    result = _release(synced, profiles, store)

    assert _statuses(result)["raw/a.wav"] == "missing_remote"
    assert (_raw(synced) / "a.wav").read_bytes() == ALPHA
    assert result.items[0]["error"] == "storage_release_remote_missing"


@pytest.mark.parametrize("tamper", ["size", "sha"])
def test_a_bucket_object_with_other_size_or_sha_is_skipped(
    synced: Path, profiles: ByoProfileStore, store: MemStore, tamper: str
) -> None:
    key = next(k for k, (data, _m) in store.objects.items() if data == ALPHA)
    data, meta = store.objects[key]
    store.objects[key] = (
        (data + b"x", meta) if tamper == "size" else (data, {**meta, "sha256": "0" * 64})
    )

    result = _release(synced, profiles, store)

    assert _statuses(result)["raw/a.wav"] == "checksum_mismatch"
    assert (_raw(synced) / "a.wav").read_bytes() == ALPHA
    assert _remote(synced, "a") is None


def test_a_bucket_object_without_sha_metadata_is_skipped(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    key = next(k for k, (data, _m) in store.objects.items() if data == ALPHA)
    store.objects[key] = (ALPHA, {})

    assert _statuses(_release(synced, profiles, store))["raw/a.wav"] == "checksum_mismatch"
    assert (_raw(synced) / "a.wav").exists()


def test_a_source_the_ledger_does_not_hold_is_skipped(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    result = _release(project, profiles, store)

    assert set(_statuses(result).values()) == {"not_synced"}
    assert result.items[0]["error"] == "storage_release_not_synced"
    assert (_raw(project) / "a.wav").exists() and store.objects == {}


def test_a_failed_ledger_entry_is_not_enough(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    path = ledger_path(load_project(synced))
    data = json.loads(path.read_text())
    data["entries"]["raw/a.wav"]["state"] = "failed"
    path.write_text(json.dumps(data))

    assert _statuses(_release(synced, profiles, store))["raw/a.wav"] == "not_synced"
    assert (_raw(synced) / "a.wav").exists()


def test_a_local_project_is_refused_without_a_client(
    tmp_workspace: Path, profiles: ByoProfileStore
) -> None:
    local = _make(tmp_workspace, {"a.wav": ALPHA}, hybrid=False)

    def no_client(_config: ObjectStoreConfig) -> SyncStore:
        raise AssertionError("no client for a Local project")

    with pytest.raises(StorageSyncError) as raised:
        release_local(str(local), profiles=profiles, client_factory=no_client, apply=True)
    assert raised.value.code == "storage_sync_local"
    assert (_raw(local) / "a.wav").exists()


def test_a_head_failure_is_reported_and_deletes_nothing(
    synced: Path, profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_key: str) -> None:
        raise ConnectionError(f"down {SECRET}")

    monkeypatch.setattr(store, "head_object", boom)

    result = _release(synced, profiles, store)

    assert set(_statuses(result).values()) == {"failed"}
    assert {i["error"] for i in result.items} == {"storage_release_head_failed"}
    assert SECRET not in json.dumps(result.wire())
    assert len(list(_raw(synced).iterdir())) == 2


def test_a_profile_other_than_the_projects_is_skipped(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    path = ledger_path(load_project(synced))
    data = json.loads(path.read_text())
    data["entries"]["raw/a.wav"]["profile"] = "other"
    path.write_text(json.dumps(data))

    result = _release(synced, profiles, store)

    assert result.items[0]["error"] == "storage_release_profile_mismatch"
    assert (_raw(synced) / "a.wav").exists()


def test_a_file_that_changes_while_it_is_hashed_is_skipped(
    synced: Path,
    profiles: ByoProfileStore,
    store: MemStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = storage_release.sha256_of

    def hash_then_touch(path: Path) -> tuple[str, int]:
        found = real(path)
        if path.name == "a.wav":
            with path.open("ab") as handle:
                handle.write(b"more")
        return found

    monkeypatch.setattr(storage_release, "sha256_of", hash_then_touch)

    result = _release(synced, profiles, store)

    assert _statuses(result) == {"raw/a.wav": "local_changed", "raw/b.wav": "released"}
    assert (_raw(synced) / "a.wav").read_bytes() == ALPHA + b"more"
    assert _remote(synced, "a") is None


def test_a_file_that_changes_after_the_record_is_kept_and_the_record_undone(
    synced: Path,
    profiles: ByoProfileStore,
    store: MemStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = storage_release.record_release

    def record_then_touch(ws: ProjectWorkspace, path: str, remote: Any) -> None:
        real(ws, path, remote)
        if path == "raw/a.wav":
            with (_raw(synced) / "a.wav").open("ab") as handle:
                handle.write(b"late")

    monkeypatch.setattr(storage_release, "record_release", record_then_touch)

    result = _release(synced, profiles, store)

    assert _statuses(result)["raw/a.wav"] == "local_changed"
    assert (_raw(synced) / "a.wav").read_bytes() == ALPHA + b"late"
    assert _remote(synced, "a").released is False
    assert _remote(synced, "b").released is True


def test_a_crash_between_the_record_and_the_delete_heals_on_the_next_run(
    synced: Path,
    profiles: ByoProfileStore,
    store: MemStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_unlink(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("crash")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", no_unlink)
        crashed = _release(synced, profiles, store)

    assert set(_statuses(crashed).values()) == {"failed"}
    assert {i["error"] for i in crashed.items} == {"storage_release_unlink_failed"}
    assert (_raw(synced) / "a.wav").read_bytes() == ALPHA
    assert _remote(synced, "a").released is True
    record_bytes = synced.read_bytes()

    healed = _release(synced, profiles, store)

    assert set(_statuses(healed).values()) == {"released"}
    assert not (_raw(synced) / "a.wav").exists()
    assert synced.read_bytes() == record_bytes
    assert _remote(synced, "a").released is True


def test_restore_treats_a_present_released_file_as_present_and_clears_the_flag(
    synced: Path,
    profiles: ByoProfileStore,
    store: MemStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", lambda self, missing_ok=False: (_ for _ in ()).throw(OSError))
        _release(synced, profiles, store)

    result = _restore(synced, profiles, store)

    assert set(_statuses(result).values()) == {"present"}
    assert store.downloads == []
    assert _remote(synced, "a").released is False
    assert (_raw(synced) / "a.wav").read_bytes() == ALPHA


def test_restore_brings_a_freed_file_back_and_clears_the_flag(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _release(synced, profiles, store)

    result = _restore(synced, profiles, store)

    assert set(_statuses(result).values()) == {"restored"}
    assert result.failures == 0
    assert (_raw(synced) / "a.wav").read_bytes() == ALPHA
    for name in ("a", "b"):
        remote = _remote(synced, name)
        assert remote.released is False
        assert remote.key and remote.sha256
    assert json.loads(synced.read_text())["sources"][0]["storage"]["remote"].get("released") is None


def test_restore_verify_only_leaves_the_record_released(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _release(synced, profiles, store)
    project_bytes = synced.read_bytes()

    result = _restore(synced, profiles, store, verify_only=True)

    assert set(_statuses(result).values()) == {"would_restore"}
    assert synced.read_bytes() == project_bytes


def test_a_freed_file_whose_bucket_object_is_gone_stays_released(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _release(synced, profiles, store)
    key = _remote(synced, "a").key
    del store.objects[key]

    result = _restore(synced, profiles, store)

    assert _statuses(result) == {"raw/a.wav": "missing_remote", "raw/b.wav": "restored"}
    assert _remote(synced, "a").released is True
    assert _remote(synced, "b").released is False
    assert not (_raw(synced) / "a.wav").exists()


def test_sync_after_a_release_checks_the_bucket_and_does_not_fail(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _release(synced, profiles, store)

    result = _sync(synced, profiles, store).wire()

    assert (result["failed"], result["uploaded"], result["verified"]) == (0, 0, 2)
    assert not (_raw(synced) / "a.wav").exists()


def test_a_byte_round_trip_leaves_sync_with_nothing_to_do(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _sync(project, profiles, store)
    objects = dict(store.objects)

    _release(project, profiles, store)
    _restore(project, profiles, store)
    again = _sync(project, profiles, store).wire()

    assert (again["uploaded"], again["already_stored"], again["failed"]) == (0, 2, 0)
    assert store.objects == objects
    assert (_raw(project) / "a.wav").read_bytes() == ALPHA
    assert (_raw(project) / "b.wav").read_bytes() == BRAVO


def _chapter(project: Path, title: str) -> None:
    at_time = float(len(load_project(project).chapters) + 1)
    TimelineService(ProjectWorkspace.open(project)).add_chapter(at_time, title)


def _history(project: Path) -> HistoryService:
    return HistoryService(ProjectWorkspace.open(project))


def _released_flags(project: Path) -> dict[str, bool | None]:
    out: dict[str, bool | None] = {}
    for source in load_project(project).sources:
        remote = None if source.storage is None else source.storage.remote
        out[source.id] = None if remote is None else remote.released
    return out


def test_undo_and_redo_never_drop_or_unrelease_a_bucket_copy(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _chapter(project, "Intro")
    _sync(project, profiles, store)
    _release(project, profiles, store)
    _chapter(project, "Outro")
    freed = {"a": True, "b": True}
    assert _released_flags(project) == freed

    for _ in range(3):
        _history(project).undo()
        assert _released_flags(project) == freed
    for _ in range(3):
        _history(project).redo()
        assert _released_flags(project) == freed
    assert [c.title for c in load_project(project).chapters] == ["Intro", "Outro"]
    assert not (_raw(project) / "a.wav").exists()


def test_undo_after_a_restore_keeps_the_file_marked_present(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _chapter(project, "Intro")
    _sync(project, profiles, store)
    _release(project, profiles, store)
    _chapter(project, "Middle")
    _restore(project, profiles, store)
    _chapter(project, "Outro")

    for _ in range(4):
        _history(project).undo()
        assert _released_flags(project) == {"a": False, "b": False}
    for _ in range(4):
        _history(project).redo()
        assert _released_flags(project) == {"a": False, "b": False}


def test_a_named_snapshot_restore_keeps_the_current_bucket_copy(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _chapter(project, "Intro")
    saved = _history(project).save_snapshot("Before freeing").model_dump()
    _sync(project, profiles, store)
    _release(project, profiles, store)
    _chapter(project, "Outro")
    head = load_project(project).history.head_id()

    submit_host_history_command(
        project,
        "RestoreHistory",
        {"target": {"snapshot_id": saved["id"]}, "expected_head_id": head},
    )

    assert [c.title for c in load_project(project).chapters] == ["Intro"]
    assert _released_flags(project) == {"a": True, "b": True}
    _restore(project, profiles, store)
    snap_after = _history(project).save_snapshot("After restore").model_dump()
    _chapter(project, "Later")
    submit_host_history_command(
        project,
        "RestoreHistory",
        {
            "target": {"snapshot_id": saved["id"]},
            "expected_head_id": load_project(project).history.head_id(),
        },
    )
    assert _released_flags(project) == {"a": False, "b": False}
    assert snap_after["id"]


def test_a_snapshot_never_holds_a_secret(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _chapter(project, "Intro")
    _sync(project, profiles, store)
    _release(project, profiles, store)
    _chapter(project, "Outro")
    _history(project).save_snapshot("Freed")

    for found in project.parent.rglob("*"):
        if found.is_file() and found.suffix in {".json", ".sharecut"}:
            text = found.read_text(errors="ignore")
            assert SECRET not in text and KEY_ID not in text


def test_a_change_to_only_the_bucket_copy_is_not_an_undoable_step(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    made = load_project(synced)
    for source, data in zip(made.sources, (ALPHA, BRAVO), strict=True):
        digest = hashlib.sha256(data).hexdigest()
        source.storage = MediaStorage(mode="copy", sha256=digest, size_bytes=len(data))
    save_project(made)
    before = snapshot_from_project(load_project(synced))
    _release(synced, profiles, store)

    assert snapshots_equal(before, snapshot_from_project(load_project(synced)))


def test_set_mode_is_refused_while_a_source_is_freed(
    synced: Path, profiles: ByoProfileStore, store: MemStore, host: ByoProfileStore
) -> None:
    _release(synced, profiles, store)
    before = synced.read_bytes()

    for apply in (False, True):
        with pytest.raises(StorageModeError) as raised:
            set_mode(str(synced), ProjectStorageMode.LOCAL, apply=apply, profiles=profiles)
        assert raised.value.code == "storage_released_sources"
        assert "restore-local" in str(raised.value)
    profiles.add(
        ByoProfile("other", "https://s3.example.test", "auto", "other"),
        ByoCredentials(KEY_ID, SECRET),
    )
    with pytest.raises(StorageModeError):
        set_mode(
            str(synced),
            HYBRID,
            target=StorageTarget.BYO,
            byo_profile="other",
            apply=True,
            profiles=profiles,
        )
    assert synced.read_bytes() == before

    _restore(synced, profiles, store)
    changed = set_mode(str(synced), ProjectStorageMode.LOCAL, apply=True, profiles=profiles)
    assert changed["applied"] is True


def _invoke(*args: str) -> Any:
    return runner.invoke(app, ["storage", *args])


def test_cli_dry_run_then_apply(synced: Path, host: ByoProfileStore) -> None:
    dry = _invoke("release-local", str(synced))
    assert dry.exit_code == 0, dry.output
    assert "raw/a.wav: would_release" in dry.output
    assert "--apply" in dry.output and "restore-local" in dry.output
    assert (_raw(synced) / "a.wav").exists()

    done = _invoke("release-local", str(synced), "--apply", "--source", "raw/a.wav", "--json")
    assert done.exit_code == 0, done.output
    wire = json.loads(done.output)
    assert (wire["released"], wire["bytes_freed"], wire["apply"]) == (1, len(ALPHA), True)
    assert [i["path"] for i in wire["items"]] == ["raw/a.wav"]
    assert SECRET not in done.output and KEY_ID not in done.output


def test_cli_exits_1_for_a_skipped_file_only_with_apply(
    synced: Path, host: ByoProfileStore
) -> None:
    (_raw(synced) / "a.wav").write_bytes(b"edited")

    dry = _invoke("release-local", str(synced))
    applied = _invoke("release-local", str(synced), "--apply")

    assert dry.exit_code == 0
    assert applied.exit_code == 1
    assert "storage_release_local_changed" in applied.output


def test_cli_refuses_a_local_project(tmp_workspace: Path, host: ByoProfileStore) -> None:
    local = _make(tmp_workspace, {"a.wav": ALPHA}, hybrid=False)

    out = _invoke("release-local", str(local), "--apply")

    assert out.exit_code == 1
    assert "storage_sync_local" in out.output
    assert (_raw(local) / "a.wav").exists()


def _text(result: CallToolResult) -> dict[str, Any]:
    content = result.content[0]
    assert isinstance(content, TextContent)
    loaded: dict[str, Any] = json.loads(content.text)
    return loaded


def test_the_mcp_tool_matches_the_cli_and_flags_failures_on_apply(
    synced: Path, host: ByoProfileStore
) -> None:
    (_raw(synced) / "b.wav").write_bytes(b"edited")

    dry = storage_tools.storage_release_tool(str(synced))
    assert dry.is_error is False
    assert _text(dry)["would_release"] == 1
    assert dry.structured_content == _text(dry)
    assert (_raw(synced) / "a.wav").exists()

    applied = storage_tools.storage_release_tool(str(synced), apply=True, sources=None)
    assert applied.is_error is True
    wire = _text(applied)
    assert (wire["released"], wire["local_changed"], wire["failures"]) == (1, 1, 1)
    assert SECRET not in json.dumps(wire)

    clean = storage_tools.storage_release_tool(str(synced), apply=True, sources=["raw/a.wav"])
    assert clean.is_error is False
    assert _text(clean)["already_released"] == 1
    doc = storage_tools.storage_release_tool.__doc__ or ""
    for code in ("storage_release_unknown_source", "storage_release_remote_missing"):
        assert code in doc


def test_no_secret_reaches_the_output_the_project_or_the_logs(
    synced: Path, host: ByoProfileStore, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")

    out = _invoke("release-local", str(synced), "--apply", "--json")

    assert out.exit_code == 0
    assert SECRET not in out.output and KEY_ID not in out.output
    assert SECRET not in synced.read_text() and KEY_ID not in synced.read_text()
    assert SECRET not in caplog.text and KEY_ID not in caplog.text
