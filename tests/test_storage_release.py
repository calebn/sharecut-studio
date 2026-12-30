from __future__ import annotations

import hashlib
import json
import os
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from mcp.types import CallToolResult, TextContent
from tests.test_storage_restore import ALPHA, BRAVO, KEY_ID, SECRET, MemStore, _make
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.config.runtime import ObjectStoreConfig
from podcast_mcp.edits.range_target import (
    RangeChangedError,
    RangeInterval,
    build_range_target,
    range_is_current,
    range_media_seal,
    resolve_range,
)
from podcast_mcp.edits.record_placement import place_room_tone
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import storage as storage_tools
from podcast_mcp.models import EpisodeProject, load_project, save_project
from podcast_mcp.models.editorial import ExactRangeTarget
from podcast_mcp.models.storage import ProjectStorage, ProjectStorageMode, StorageTarget
from podcast_mcp.models.storage_carry import keep_remote_copies
from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.models.video import MediaStorage, RemoteCopy, VideoStreamInfo
from podcast_mcp.project.store import (
    WriteGrantKind,
    _normalize_snapshot_dict,
    snapshot_from_project,
    snapshots_equal,
    write_grant,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HistoryService, PlayService, TimelineService
from podcast_mcp.services.document_sync import submit_host_history_command
from podcast_mcp.services.media import (
    storage_modes,
    storage_record,
    storage_release,
    storage_restore,
    storage_summary,
    storage_sync,
)
from podcast_mcp.services.media.storage_modes import StorageModeError, remove_profile, set_mode
from podcast_mcp.services.media.storage_profiles import (
    BucketLocation,
    ByoCredentials,
    ByoProfile,
    ByoProfileStore,
)
from podcast_mcp.services.media.storage_record import (
    StorageRecordError,
    clear_released,
    record_release,
)
from podcast_mcp.services.media.storage_release import StorageReleaseError, release_local
from podcast_mcp.services.media.storage_restore import restore_local
from podcast_mcp.services.media.storage_sync import (
    StorageSyncError,
    SyncStore,
    ledger_path,
    sync_project,
)
from podcast_mcp.util.workspace_paths import SourceReleasedError

runner = CliRunner()
HYBRID = ProjectStorageMode.HYBRID


VIDEO_SNAPSHOTS = (
    Path(__file__).parent
    / "fixtures"
    / "project_compat"
    / "development-video"
    / "history"
    / "snapshots"
)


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
    for module in (storage_sync, storage_restore, storage_release, storage_modes, storage_summary):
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
    assert result.failures == 0
    assert sorted(p.name for p in raw.iterdir()) == ["a.proxy.mp3"]
    for name, data in (("a", ALPHA), ("b", BRAVO)):
        remote = _remote(synced, name)
        assert remote.released is True
        assert remote.sha256 == hashlib.sha256(data).hexdigest()
        assert remote.size_bytes == len(data)
        assert remote.profile == "studio"
        stored = next(s for s in load_project(synced).sources if s.id == name).storage
        assert stored is not None and stored.mode == "copy"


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

    def hash_then_touch(path: Path, *cancel: Any) -> tuple[str, int]:
        found = real(path, *cancel)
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

    def record_then_touch(ws: ProjectWorkspace, path: str, remote: Any, *held: Any) -> None:
        real(ws, path, remote, *held)
        if path == "raw/a.wav":
            with (_raw(synced) / "a.wav").open("ab") as handle:
                handle.write(b"late")

    monkeypatch.setattr(storage_release, "record_release", record_then_touch)

    result = _release(synced, profiles, store)

    assert _statuses(result)["raw/a.wav"] == "local_changed"
    assert (_raw(synced) / "a.wav").read_bytes() == ALPHA + b"late"
    assert _remote(synced, "a").released is False
    assert _remote(synced, "b").released is True


def _killed_before_the_delete(
    synced: Path, profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Leave every original as a killed process does: recorded as freed, and still here."""

    def nothing(*_args: Any, **_kw: Any) -> None:
        raise PermissionError("the process is gone")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", nothing)
        patch.setattr(storage_release, "clear_released", nothing)
        _release(synced, profiles, store)
    assert _remote(synced, "a").released is True


def test_a_file_that_can_not_be_deleted_is_not_recorded_as_freed(
    synced: Path, profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_unlink(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("open in another app")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", no_unlink)
        refused = _release(synced, profiles, store)

    assert set(_statuses(refused).values()) == {"failed"}
    assert {i["error"] for i in refused.items} == {"storage_release_unlink_failed"}
    assert _remote(synced, "a").released is False
    assert set(_statuses(_release(synced, profiles, store)).values()) == {"released"}


def test_a_crash_between_the_record_and_the_delete_heals_on_the_next_run(
    synced: Path,
    profiles: ByoProfileStore,
    store: MemStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _killed_before_the_delete(synced, profiles, store, monkeypatch)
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
    _killed_before_the_delete(synced, profiles, store, monkeypatch)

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

    for _ in range(2):
        _history(project).undo()
        assert _released_flags(project) == freed
    for _ in range(2):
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

    for _ in range(3):
        _history(project).undo()
        assert _released_flags(project) == {"a": False, "b": False}
    for _ in range(3):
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
    _history(project).save_snapshot("After restore")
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
    _release(synced, profiles, store)
    freed = snapshot_from_project(load_project(synced))
    assert _storage_of(synced, "a").remote.released is True

    _restore(synced, profiles, store)

    assert snapshots_equal(freed, snapshot_from_project(load_project(synced)))


def test_a_block_that_was_there_before_any_bucket_copy_is_never_ignored(
    synced: Path,
) -> None:
    made = load_project(synced)
    digest = hashlib.sha256(ALPHA).hexdigest()
    bare = MediaStorage(mode="copy", sha256=digest, size_bytes=len(ALPHA))
    without = snapshot_from_project(made)
    made.sources[0].storage = bare
    with_block = snapshot_from_project(made)

    assert not snapshots_equal(without, with_block)


@pytest.mark.parametrize("name", [p.name for p in sorted(VIDEO_SNAPSHOTS.glob("*.json"))])
def test_development_video_snapshots_compare_as_they_did_before_release_existed(
    name: str,
) -> None:
    raw = json.loads((VIDEO_SNAPSHOTS / name).read_text())
    assert _normalize_snapshot_dict(raw)["sources"] == raw["sources"]
    altered = json.loads(json.dumps(raw))
    for source in altered["sources"]:
        if source.get("storage"):
            source["storage"]["size_bytes"] += 1
    assert (_normalize_snapshot_dict(altered) == _normalize_snapshot_dict(raw)) is not any(
        s.get("storage") for s in raw["sources"]
    )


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

    applied = storage_tools.storage_release_tool(str(synced), apply=True)
    assert applied.is_error is True
    wire = _text(applied)
    assert (wire["released"], wire["local_changed"], wire["failures"]) == (1, 1, 1)

    clean = storage_tools.storage_release_tool(str(synced), apply=True, sources=["raw/a.wav"])
    assert clean.is_error is False
    assert _text(clean)["already_released"] == 1


def test_no_secret_reaches_the_output_the_project_or_the_logs(
    synced: Path, host: ByoProfileStore, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")

    out = _invoke("release-local", str(synced), "--apply", "--json")

    assert out.exit_code == 0
    assert SECRET not in out.output and KEY_ID not in out.output
    assert SECRET not in synced.read_text() and KEY_ID not in synced.read_text()
    assert SECRET not in caplog.text and KEY_ID not in caplog.text


def _storage_of(project: Path, name: str) -> Any:
    source = next(s for s in load_project(project).sources if s.id == name)
    return source.storage


def test_releasing_a_source_without_a_storage_block_is_not_an_undo_step(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    assert _storage_of(synced, "a") is None
    _chapter(synced, "Intro")
    before = snapshot_from_project(load_project(synced))

    _release(synced, profiles, store)

    assert _storage_of(synced, "a").remote.released is True
    assert snapshots_equal(before, snapshot_from_project(load_project(synced)))
    _chapter(synced, "Outro")
    for _ in range(2):
        _history(synced).undo()
    assert [c.title for c in load_project(synced).chapters] == []
    assert _released_flags(synced) == {"a": True, "b": True}


def test_a_release_leaves_undo_exactly_as_it_was_without_one(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    def titles_after_each_undo(release: bool) -> list[list[str]]:
        root = project.parent / ("r" if release else "n")
        made = _make(root, {"a.wav": ALPHA, "b.wav": BRAVO})
        _sync(made, profiles, store)
        if release:
            _release(made, profiles, store)
        _chapter(made, "Intro")
        _chapter(made, "Outro")
        seen = []
        for _ in range(2):
            _history(made).undo()
            seen.append([c.title for c in load_project(made).chapters])
        return seen

    assert titles_after_each_undo(True) == titles_after_each_undo(False)


def test_a_real_storage_edit_is_still_a_step(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _release(synced, profiles, store)
    before = snapshot_from_project(load_project(synced))
    made = load_project(synced)
    made.sources[0].storage = _storage_of(synced, "a").model_copy(update={"quick_fp": "abc"})
    save_project(made)

    assert not snapshots_equal(before, snapshot_from_project(load_project(synced)))


def test_undo_redo_and_restore_across_a_release_keep_one_current_record(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    preset = load_project(project)
    data = ALPHA
    preset.sources[0].storage = MediaStorage(
        mode="copy", sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data)
    )
    save_project(preset)
    _chapter(project, "Intro")
    saved = _history(project).save_snapshot("Before").model_dump()
    _sync(project, profiles, store)
    _release(project, profiles, store)
    keys = {s.id: _storage_of(project, s.id).remote.key for s in load_project(project).sources}
    _chapter(project, "Outro")

    for _ in range(2):
        _history(project).undo()
    for _ in range(2):
        _history(project).redo()
    submit_host_history_command(
        project,
        "RestoreHistory",
        {
            "target": {"snapshot_id": saved["id"]},
            "expected_head_id": load_project(project).history.head_id(),
        },
    )

    assert {
        s.id: _storage_of(project, s.id).remote.key for s in load_project(project).sources
    } == keys
    assert _released_flags(project) == {"a": True, "b": True}
    _restore(project, profiles, store)
    _chapter(project, "Later")
    _history(project).undo()
    assert _released_flags(project) == {"a": False, "b": False}
    assert _storage_of(project, "a").remote.key == keys["a"]


def _drop_source(project: Path, name: str) -> None:
    made = load_project(project)
    made.sources = [s for s in made.sources if s.id != name]
    save_project(made)


def test_a_freed_source_removed_and_brought_back_by_a_snapshot_is_still_restorable(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    saved = _history(project).save_snapshot("With a").model_dump()
    _sync(project, profiles, store)
    _release(project, profiles, store)
    _drop_source(project, "a")
    submit_host_history_command(
        project,
        "RestoreHistory",
        {
            "target": {"snapshot_id": saved["id"]},
            "expected_head_id": load_project(project).history.head_id(),
        },
    )
    assert _storage_of(project, "a") is None

    again = _sync(project, profiles, store).wire()

    assert again["failed"] == 0 and again["missing_local"] == 0
    assert _storage_of(project, "a").remote.released is True
    entry = json.loads(ledger_path(load_project(project)).read_text())["entries"]["raw/a.wav"]
    assert entry["state"] == "stored" and entry["key"]
    restored = _restore(project, profiles, store)
    assert _statuses(restored)["raw/a.wav"] == "restored"
    assert (_raw(project) / "a.wav").read_bytes() == ALPHA
    assert _storage_of(project, "a").remote.released is False
    final = _sync(project, profiles, store).wire()
    assert (final["uploaded"], final["already_stored"], final["failed"]) == (0, 2, 0)


def test_sync_never_downgrades_a_stored_file_whose_local_copy_is_gone_and_whose_object_is_gone(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    (_raw(synced) / "a.wav").unlink()
    store.objects.clear()

    def entry() -> Any:
        return json.loads(ledger_path(load_project(synced)).read_text())["entries"]["raw/a.wav"]

    before = entry()

    wire = _sync(synced, profiles, store).wire()

    assert (wire["failed"], wire["missing_local"]) == (0, 1)
    assert entry() == before
    assert [i["action"] for i in wire["items"] if i["path"] == "raw/a.wav"] == ["missing_local"]
    assert _remote(synced, "a") is None


def test_a_never_synced_missing_file_still_fails_sync(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    (_raw(project) / "a.wav").unlink()

    wire = _sync(project, profiles, store).wire()

    assert (wire["failed"], wire["missing_local"]) == (1, 0)


def test_set_mode_rechecks_for_freed_sources_inside_the_project_lock(
    synced: Path, profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = storage_modes._require_originals_here
    calls = {"n": 0}

    def release_after_the_first_check(project: EpisodeProject, proposed: Any) -> None:
        original(project, proposed)
        calls["n"] += 1
        if calls["n"] == 1:
            _release(synced, profiles, store)

    monkeypatch.setattr(storage_modes, "_require_originals_here", release_after_the_first_check)

    with pytest.raises(StorageModeError) as raised:
        set_mode(str(synced), ProjectStorageMode.LOCAL, apply=True, profiles=profiles)

    assert raised.value.code == "storage_released_sources"
    kept = load_project(synced).storage
    assert kept is not None and kept.mode is HYBRID
    assert _released_flags(synced) == {"a": True, "b": True}


def test_going_back_past_the_sources_keeps_every_freed_record(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    made = load_project(synced)
    bare = made.model_copy(deep=True)
    bare.sources = []
    save_project(bare, synced)
    empty = _history(synced).save_snapshot("Empty").model_dump()
    kept = load_project(synced)
    kept.sources = made.sources
    save_project(kept, synced)
    _release(synced, profiles, store)
    _chapter(synced, "Since")

    made = load_project(synced)
    submit_host_history_command(
        synced,
        "RestoreHistory",
        {"target": {"snapshot_id": empty["id"]}, "expected_head_id": made.history.head_id()},
    )

    assert _released_flags(synced) == {"a": True, "b": True}


@pytest.mark.parametrize("then", ["sync", "restore"])
def test_redo_of_sources_that_were_never_freed_heals_the_record_of_lost_files(
    project: Path, profiles: ByoProfileStore, store: MemStore, then: str
) -> None:
    def go_to(snapshot: dict[str, Any]) -> None:
        submit_host_history_command(
            project,
            "RestoreHistory",
            {
                "target": {"snapshot_id": snapshot["id"]},
                "expected_head_id": load_project(project).history.head_id(),
            },
        )

    with_sources = _history(project).save_snapshot("With").model_dump()
    made = load_project(project)
    made.sources = []
    save_project(made)
    empty = _history(project).save_snapshot("Empty").model_dump()
    go_to(with_sources)
    _sync(project, profiles, store)
    go_to(empty)
    for lost in ("a.wav", "b.wav"):
        (_raw(project) / lost).unlink()
    go_to(with_sources)
    assert _remote(project, "a") is None and not (_raw(project) / "a.wav").exists()

    if then == "sync":
        wire = _sync(project, profiles, store).wire()
        assert wire["failed"] == 0
        assert _released_flags(project) == {"a": True, "b": True}
        assert not (_raw(project) / "a.wav").exists()
    else:
        result = _restore(project, profiles, store)
        assert set(_statuses(result).values()) == {"restored"}
        assert (_raw(project) / "a.wav").read_bytes() == ALPHA
        assert _released_flags(project) == {"a": False, "b": False}


def test_a_head_that_fails_leaves_the_record_missing_and_sync_as_it_was(
    synced: Path, profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    (_raw(synced) / "a.wav").unlink()

    def broken(_key: str) -> Any:
        raise ConnectionError("down")

    monkeypatch.setattr(store, "head_object", broken)
    wire = sync_project(str(synced), profiles=profiles, client_factory=lambda _c: store).wire()

    assert [i["action"] for i in wire["items"] if i["path"] == "raw/a.wav"] == ["missing_local"]
    assert _remote(synced, "a") is None


def test_a_verify_only_sync_and_restore_never_write_the_record(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    (_raw(synced) / "a.wav").unlink()
    before = synced.read_bytes()

    sync_project(str(synced), profiles=profiles, client_factory=lambda _c: store, verify_only=True)
    _restore(synced, profiles, store, verify_only=True)

    assert synced.read_bytes() == before


def _location(profiles: ByoProfileStore) -> BucketLocation:
    found = profiles.get("studio")
    assert found is not None
    return found.location


def _hold(profiles: ByoProfileStore, project: Path) -> None:
    profiles.hold("studio", str(project), location=_location(profiles))


def _holds_file(profiles: ByoProfileStore) -> dict[str, list[str]]:
    path = Path(profiles._holds)
    return json.loads(path.read_text()) if path.exists() else {}


def test_a_release_holds_the_profile_for_the_project_and_restore_lets_go(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    assert profiles.holds("studio") == ()
    _release(synced, profiles, store, sources=["raw/a.wav"])
    assert profiles.holds("studio") == (str(synced.resolve()),)
    _restore(synced, profiles, store)
    assert profiles.holds("studio") == ()
    assert "secret" not in json.dumps(_holds_file(profiles)).lower()


def test_a_dry_run_and_a_skipped_source_leave_no_hold(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _release(synced, profiles, store, apply=False)
    (_raw(synced) / "a.wav").write_bytes(b"edited")
    (_raw(synced) / "b.wav").write_bytes(b"edited")
    _release(synced, profiles, store)
    assert _released_flags(synced) == {"a": None, "b": None}
    assert profiles.holds("studio") == ()


def test_remove_is_refused_for_a_project_the_gui_never_opened(
    synced: Path, profiles: ByoProfileStore, store: MemStore, host: ByoProfileStore
) -> None:
    _release(synced, profiles, store)

    refused = _invoke("byo", "remove", "studio")

    assert refused.exit_code == 1
    assert "storage_released_sources" in refused.output
    assert "".join(refused.output.split()).count(str(synced.resolve())) == 1
    assert profiles.get("studio") is not None
    _restore(synced, profiles, store)
    assert _invoke("byo", "remove", "studio").exit_code == 0
    assert profiles.get("studio") is None


def test_remove_drops_a_hold_whose_project_is_gone_or_has_nothing_freed(
    synced: Path, profiles: ByoProfileStore, store: MemStore, tmp_path: Path
) -> None:
    _hold(profiles, tmp_path / "episode.sharecut")
    _hold(profiles, synced.resolve())

    assert remove_profile("studio", profiles=profiles) is True
    assert profiles.holds("studio") == ()


def test_remove_names_a_project_it_cannot_read(synced: Path, profiles: ByoProfileStore) -> None:
    broken = synced.parent / "broken.sharecut"
    broken.write_text("{ not json")
    _hold(profiles, broken)

    with pytest.raises(StorageModeError) as raised:
        remove_profile("studio", profiles=profiles)

    assert raised.value.code == "storage_released_sources"
    assert str(broken) in str(raised.value) and "could not be read" in str(raised.value)
    assert profiles.get("studio") is not None


def test_remove_keeps_the_hold_and_refuses_when_the_project_path_is_unreachable(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _release(synced, profiles, store)
    held = str(synced.resolve())
    away = synced.parent.with_name(synced.parent.name + "-unmounted")
    synced.parent.rename(away)

    with pytest.raises(StorageModeError) as raised:
        remove_profile("studio", profiles=profiles)

    assert raised.value.code == "storage_released_sources"
    assert held in str(raised.value) and "not reachable" in str(raised.value)
    assert profiles.holds("studio") == (held,)
    assert profiles.get("studio") is not None
    away.rename(synced.parent)
    with pytest.raises(StorageModeError):
        remove_profile("studio", profiles=profiles)


def test_remove_drops_a_hold_only_when_the_file_is_gone_from_a_reachable_folder(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _release(synced, profiles, store)
    synced.unlink()

    assert remove_profile("studio", profiles=profiles) is True
    assert profiles.holds("studio") == ()


def test_a_release_between_a_restore_and_its_unhold_keeps_its_hold(
    synced: Path,
    profiles: ByoProfileStore,
    store: MemStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _release(synced, profiles, store, sources=["raw/a.wav"])
    real = ByoProfileStore.unhold
    raced: list[bool] = []

    def unhold_after_a_release(self: ByoProfileStore, *args: Any, **kwargs: Any) -> None:
        if not raced:
            raced.append(True)
            _release(synced, profiles, store, sources=["raw/b.wav"])
        real(self, *args, **kwargs)

    monkeypatch.setattr(ByoProfileStore, "unhold", unhold_after_a_release)

    clear_released(ProjectWorkspace.open(synced, adopt=True), {"raw/a.wav"}, profiles)

    assert _released_flags(synced) == {"a": False, "b": True}
    assert profiles.holds("studio") == (str(synced.resolve()),)
    with pytest.raises(StorageModeError):
        remove_profile("studio", profiles=profiles)


def test_a_restore_that_runs_while_a_release_is_between_its_hold_and_its_record_waits(
    synced: Path,
    profiles: ByoProfileStore,
    store: MemStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _release(synced, profiles, store, sources=["raw/a.wav"])
    errors: list[BaseException] = []

    def restore_a() -> None:
        try:
            with write_grant(WriteGrantKind.DISPATCHER):
                clear_released(ProjectWorkspace.open(synced, adopt=True), {"raw/a.wav"}, profiles)
        except BaseException as exc:
            errors.append(exc)

    real = storage_record._submit
    started: list[threading.Thread] = []

    def submit(ws: Any, label: str, write: Any) -> None:
        if label == "free up space" and not started:
            thread = threading.Thread(target=restore_a)
            started.append(thread)
            thread.start()
            thread.join(1.0)
        real(ws, label, write)

    monkeypatch.setattr(storage_record, "_submit", submit)

    _release(synced, profiles, store, sources=["raw/b.wav"])
    started[0].join(15)

    assert errors == []
    assert _released_flags(synced) == {"a": False, "b": True}
    assert profiles.holds("studio") == (str(synced.resolve()),)


def _edit_sources(project: Path, edit: Callable[[Any], None]) -> None:
    made = load_project(project)
    for source in made.sources:
        edit(source)
    save_project(made)


def _video(source: Any) -> None:
    source.video = VideoStreamInfo(
        codec="h264", width=1920, height=1080, fps_num=30, duration_sec=1.0
    )


def test_adoption_never_marks_a_file_that_is_still_here(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    before = synced.read_bytes()

    _sync(synced, profiles, store)
    _restore(synced, profiles, store)

    assert synced.read_bytes() == before
    assert _released_flags(synced) == {"a": None, "b": None}
    assert profiles.holds("studio") == ()
    assert (_raw(synced) / "a.wav").read_bytes() == ALPHA


def test_sync_re_adopts_a_stored_file_that_is_absent_locally(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    (_raw(synced) / "a.wav").unlink()

    _sync(synced, profiles, store)

    assert _released_flags(synced) == {"a": True, "b": None}
    assert not (_raw(synced) / "a.wav").exists()
    _restore(synced, profiles, store)
    assert (_raw(synced) / "a.wav").read_bytes() == ALPHA


def test_sync_re_adopts_a_stored_video_that_is_absent_locally(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _edit_sources(synced, lambda s: _video(s) if s.id == "a" else None)
    (_raw(synced) / "a.wav").unlink()

    _sync(synced, profiles, store)

    assert _released_flags(synced) == {"a": True, "b": None}


def test_adoption_skips_a_reference_source(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    def refer(source: Any) -> None:
        if source.id == "a":
            source.storage = MediaStorage(mode="reference")

    _edit_sources(synced, refer)
    (_raw(synced) / "a.wav").unlink()

    _sync(synced, profiles, store)

    assert _remote(synced, "a") is None
    assert profiles.holds("studio") == ()


def test_adoption_leaves_a_source_that_already_has_a_copy_record_as_it_is(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _release(synced, profiles, store, sources=["raw/a.wav"])
    old = "2001-02-03T04:05:06+00:00"

    def age(source: Any) -> None:
        if source.id == "a":
            kept = source.storage.remote.model_copy(update={"verified_at": old})
            source.storage = source.storage.model_copy(update={"remote": kept})

    _edit_sources(synced, age)

    _sync(synced, profiles, store)

    remote = _remote(synced, "a")
    assert remote is not None and remote.verified_at == old and remote.released is True


@pytest.mark.parametrize("field", ["sha256", "size_bytes"])
def test_record_release_refuses_a_copy_that_does_not_match_the_source_block(
    synced: Path, profiles: ByoProfileStore, store: MemStore, field: str
) -> None:
    sha = hashlib.sha256(ALPHA).hexdigest()

    def pin(source: Any) -> None:
        if source.id == "a":
            source.storage = MediaStorage(mode="copy", sha256=sha, size_bytes=len(ALPHA))

    _edit_sources(synced, pin)
    wrong = {"sha256": "0" * 64, "size_bytes": len(ALPHA) + 1}[field]
    copy = RemoteCopy(
        profile="studio",
        key="k",
        sha256=sha,
        size_bytes=len(ALPHA),
        verified_at="2001-02-03T04:05:06+00:00",
        released=True,
    ).model_copy(update={field: wrong})
    before = synced.read_bytes()

    with pytest.raises(StorageRecordError):
        record_release(
            ProjectWorkspace.open(synced, adopt=True),
            "raw/a.wav",
            copy,
            profiles,
            _location(profiles),
        )

    assert synced.read_bytes() == before


def test_release_refuses_a_project_copy_record_that_disagrees_with_the_ledger(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _release(synced, profiles, store, sources=["raw/a.wav"])
    _restore(synced, profiles, store)

    def disagree(source: Any) -> None:
        if source.id == "a":
            kept = source.storage.remote.model_copy(update={"key": "elsewhere/a.wav"})
            source.storage = source.storage.model_copy(update={"remote": kept})

    _edit_sources(synced, disagree)

    result = _release(synced, profiles, store, sources=["raw/a.wav"])

    assert _statuses(result) == {"raw/a.wav": "checksum_mismatch"}
    assert (_raw(synced) / "a.wav").read_bytes() == ALPHA
    assert _released_flags(synced)["a"] is False


@pytest.fixture
def range_project(
    tmp_path: Path, sample_wav: Path, profiles: ByoProfileStore, store: MemStore
) -> Path:
    """A synced episode whose one dialogue clip plays the recorded source ``a``."""
    path = Path(mcp_server.episode_create(str(tmp_path / "ws")))
    mcp_server.track_add(str(path), "host", str(sample_wav), role="dialogue")
    made = load_project(path)
    (made.raw_dir() / "a.wav").write_bytes(sample_wav.read_bytes())
    made.sources = [SourceRecording(id="a", path="raw/a.wav")]
    made.clips[0].source_id = "a"
    made.storage = ProjectStorage(mode=HYBRID, target=StorageTarget.BYO, byo_profile="studio")
    save_project(made)
    _sync(path, profiles, store)
    return path


def _free(path: Path, profiles: ByoProfileStore, store: MemStore) -> None:
    assert _release(path, profiles, store).wire()["released"] == 1


def _bring_back(path: Path, profiles: ByoProfileStore, store: MemStore) -> None:
    assert _statuses(_restore(path, profiles, store)) == {"raw/a.wav": "restored"}


def _seal(path: Path) -> str:
    return range_media_seal(load_project(path), "host")


def _selection(path: Path) -> ExactRangeTarget:
    return build_range_target(load_project(path), [RangeInterval(start=0.0, end=1.0)], ["host"])


def _with_inverted_tail(data: bytes) -> bytes:
    return data[:-64] + bytes(b ^ 0xFF for b in data[-64:])


def test_a_selection_made_while_freed_stays_current_across_restore_and_release(
    range_project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _free(range_project, profiles, store)
    seal = _seal(range_project)
    selection = _selection(range_project)

    _bring_back(range_project, profiles, store)
    assert _seal(range_project) == seal
    assert range_is_current(load_project(range_project), selection)

    _free(range_project, profiles, store)
    assert _seal(range_project) == seal
    _bring_back(range_project, profiles, store)
    assert range_is_current(load_project(range_project), selection)


def test_a_primary_track_original_keeps_its_seal_across_restore(
    range_project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    project = load_project(range_project)
    media = project.tracks[0].media
    assert media is not None
    project.tracks[0].media = media.model_copy(update={"path": "raw/a.wav"})
    project.clips[0].source_id = None
    save_project(project)
    _free(range_project, profiles, store)
    seal = _seal(range_project)

    _bring_back(range_project, profiles, store)

    assert _seal(range_project) == seal


def test_the_range_audio_route_plays_a_selection_made_while_freed_after_restore(
    range_project: Path, host: ByoProfileStore, store: MemStore
) -> None:
    _free(range_project, host, store)
    body = {"action": "play", "target": _selection(range_project).model_dump(mode="json")}

    _bring_back(range_project, host, store)
    reply = TestClient(create_app()).post(
        "/api/range-audio", params={"path": str(range_project)}, json=body
    )

    assert reply.status_code == 200, reply.text


@pytest.mark.parametrize("taken", ["freed", "restored"])
def test_a_selection_over_an_original_with_other_audio_is_rejected(
    taken: str, range_project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    original = _raw(range_project) / "a.wav"
    _free(range_project, profiles, store)
    if taken == "restored":
        _bring_back(range_project, profiles, store)
    selection = _selection(range_project)
    if taken == "freed":
        _bring_back(range_project, profiles, store)
    stamp = original.stat()

    original.write_bytes(_with_inverted_tail(original.read_bytes()))
    os.utime(original, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))

    assert original.stat().st_size == stamp.st_size
    with pytest.raises(RangeChangedError):
        resolve_range(load_project(range_project), selection)


def test_other_audio_put_where_an_original_was_freed_is_rejected(
    range_project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    original = _raw(range_project) / "a.wav"
    data = original.read_bytes()
    _free(range_project, profiles, store)
    selection = _selection(range_project)

    original.write_bytes(_with_inverted_tail(data))

    assert not range_is_current(load_project(range_project), selection)


def test_a_restored_original_that_goes_missing_is_rejected(
    range_project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _free(range_project, profiles, store)
    _bring_back(range_project, profiles, store)
    selection = _selection(range_project)

    (_raw(range_project) / "a.wav").unlink()

    assert not range_is_current(load_project(range_project), selection)


def _path_resolves(project: EpisodeProject) -> int:
    """Filesystem path resolutions one seal of ``host`` costs on the calling thread."""
    caller = threading.get_ident()
    resolve = Path.resolve
    calls = 0

    def counted(path: Path, strict: bool = False) -> Path:
        nonlocal calls
        calls += threading.get_ident() == caller
        return resolve(path, strict=strict)

    with patch.object(Path, "resolve", counted):
        range_media_seal(project, "host")
    assert calls, "the seal resolved no path on the calling thread"
    return calls


def test_a_recorded_original_resolves_once_however_many_clips_use_it(
    range_project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _free(range_project, profiles, store)
    project = load_project(range_project)
    clip = project.clips[0]
    once = _path_resolves(project)
    project.clips = [clip.model_copy(update={"id": f"c{i}"}) for i in range(500)]

    assert _path_resolves(project) == once


def _with_sources(project: EpisodeProject, count: int) -> EpisodeProject:
    """*project* with ``host`` on *count* sources, every second one holding a bucket record."""
    made = project.model_copy(deep=True)
    recorded = made.sources[-1]
    clip = made.clips[0]
    made.sources = [
        SourceRecording(
            id=f"s{i}",
            path=f"raw/s{i}.wav",
            storage=None if i % 2 else recorded.storage,
        )
        for i in range(count)
    ]
    made.clips = [
        clip.model_copy(update={"id": f"c{i}", "source_id": f"s{i}"}) for i in range(count)
    ]
    return made


def test_the_cost_of_a_seal_grows_in_line_with_the_sources(
    range_project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _free(range_project, profiles, store)
    project = load_project(range_project)

    few = _path_resolves(_with_sources(project, 40))
    many = _path_resolves(_with_sources(project, 80))

    assert many <= 2 * few


def test_a_selection_made_before_the_first_release_goes_stale(
    range_project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    selection = _selection(range_project)

    _free(range_project, profiles, store)

    assert not range_is_current(load_project(range_project), selection)


@pytest.mark.parametrize("media", ["source", "track"])
def test_a_range_render_without_a_restore_names_the_freed_original(
    media: str, range_project: Path, host: ByoProfileStore, store: MemStore
) -> None:
    if media == "track":
        project = load_project(range_project)
        held = project.tracks[0].media
        assert held is not None
        project.tracks[0].media = held.model_copy(update={"path": "raw/a.wav"})
        project.clips[0].source_id = None
        save_project(project)
    _free(range_project, host, store)
    target = _selection(range_project)

    with pytest.raises(SourceReleasedError, match="podcast storage restore-local"):
        PlayService(ProjectWorkspace.open(range_project)).play_selected_range(target)


def test_a_recording_changed_after_it_came_back_is_the_one_that_is_kept(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    file = _raw(synced) / "a.wav"
    _release(synced, profiles, store)
    _restore(synced, profiles, store)
    edited = ALPHA + b"edited in another app"
    file.write_bytes(edited)
    assert _sync(synced, profiles, store).wire()["uploaded"] == 1

    file.unlink()
    assert _statuses(_restore(synced, profiles, store))["raw/a.wav"] == "restored"
    assert file.read_bytes() == edited

    assert _statuses(_release(synced, profiles, store))["raw/a.wav"] == "released"
    assert _remote(synced).sha256 == hashlib.sha256(edited).hexdigest()
    assert _statuses(_restore(synced, profiles, store))["raw/a.wav"] == "restored"
    assert file.read_bytes() == edited


def test_undo_after_a_changed_recording_keeps_it_free_to_free(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _release(synced, profiles, store)
    _restore(synced, profiles, store)
    before = [s.model_dump(mode="json") for s in load_project(synced).sources]
    (_raw(synced) / "a.wav").write_bytes(ALPHA + b"edited")
    _sync(synced, profiles, store)
    assert _remote(synced) is None

    project = load_project(synced)
    project.sources = keep_remote_copies(project.sources, before)
    save_project(project, synced)

    assert _remote(synced) is None
    assert _statuses(_release(synced, profiles, store))["raw/a.wav"] == "released"


def test_a_new_bed_keeps_the_record_of_the_freed_one(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    """A room-tone bed has one source, whose file is another one after it is recorded again."""
    _release(synced, profiles, store)
    before = [s.model_dump(mode="json") for s in load_project(synced).sources]
    project = load_project(synced)
    source = next(s for s in project.sources if s.id == "a")
    source.path = "raw/a2.wav"
    (_raw(synced) / "a2.wav").write_bytes(BRAVO + b"another bed")
    save_project(project, synced)
    _sync(synced, profiles, store)
    _release(synced, profiles, store)

    project = load_project(synced)
    project.sources = keep_remote_copies(project.sources, before)
    save_project(project, synced)
    assert _statuses(_restore(synced, profiles, store))["raw/a.wav"] == "restored"
    assert (_raw(synced) / "a.wav").read_bytes() == ALPHA


def test_a_changed_recording_comes_back_as_changed_beside_one_with_its_old_sound(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    (_raw(synced) / "twin.wav").write_bytes(ALPHA)
    project = load_project(synced)
    project.sources.append(SourceRecording(id="twin", path="raw/twin.wav"))
    save_project(project, synced)
    _sync(synced, profiles, store)
    _release(synced, profiles, store)
    _restore(synced, profiles, store)
    (_raw(synced) / "a.wav").write_bytes(ALPHA + b"edited")
    _sync(synced, profiles, store)

    assert _statuses(_release(synced, profiles, store))["raw/a.wav"] == "released"
    _restore(synced, profiles, store)
    assert (_raw(synced) / "a.wav").read_bytes() == ALPHA + b"edited"
    assert (_raw(synced) / "twin.wav").read_bytes() == ALPHA


def _record_bed(project_path: Path, name: str, sound: bytes) -> None:
    (_raw(project_path) / name).write_bytes(sound)

    def place(project: EpisodeProject) -> None:
        place_room_tone(
            project,
            track_id="tone",
            label="Tone",
            rel=f"raw/{name}",
            duration_s=1.0,
            sample_rate=48_000,
            channels=1,
        )

    ProjectWorkspace.open(project_path).mutate("before tone", "tone", place)


def test_undo_of_a_replaced_bed_brings_back_its_own_sound(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    """The source keeps its id, and its record is of the first bed after that one came back."""
    first = _raw(synced) / "tone1.wav"
    _record_bed(synced, "tone1.wav", b"first" * 40)
    _sync(synced, profiles, store)
    _release(synced, profiles, store)
    _restore(synced, profiles, store)
    _record_bed(synced, "tone2.wav", b"second" * 40)
    _sync(synced, profiles, store)
    _release(synced, profiles, store)

    ProjectWorkspace.open(synced).undo()
    first.unlink()
    _restore(synced, profiles, store)

    assert first.read_bytes() == b"first" * 40


def test_a_changed_recording_is_no_undo_step(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    def rename(name: str) -> None:
        def write(project: EpisodeProject) -> None:
            project.meta.name = name

        ProjectWorkspace.open(synced).mutate(f"before {name}", name, write)

    _release(synced, profiles, store)
    _restore(synced, profiles, store)
    rename("one")
    steps = len(load_project(synced).history.entries)
    (_raw(synced) / "a.wav").write_bytes(ALPHA + b"edited")
    _sync(synced, profiles, store)
    assert _remote(synced) is None
    rename("two")

    assert len(load_project(synced).history.entries) == steps + 1
    ProjectWorkspace.open(synced).undo()
    assert load_project(synced).meta.name == "one"


def test_a_copy_in_a_bucket_tried_since_does_not_hide_the_one_here(
    synced: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _release(synced, profiles, store)
    _restore(synced, profiles, store)
    ledger = ledger_path(load_project(synced))
    rows = json.loads(ledger.read_text())
    text = json.dumps(rows).replace('"studio"', '"two"')
    assert text != json.dumps(rows)
    ledger.write_text(text)
    (_raw(synced) / "a.wav").unlink()

    assert _statuses(_restore(synced, profiles, store))["raw/a.wav"] == "restored"
    assert (_raw(synced) / "a.wav").read_bytes() == ALPHA
