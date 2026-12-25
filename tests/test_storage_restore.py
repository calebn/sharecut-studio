from __future__ import annotations

import errno
import hashlib
import io
import json
import logging
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
from mcp.types import CallToolResult, TextContent
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.config.runtime import ObjectStoreConfig
from podcast_mcp.mcp.tools import storage as storage_tools
from podcast_mcp.models import EpisodeProject, load_project, save_project
from podcast_mcp.models.storage import ProjectStorage, ProjectStorageMode, StorageTarget
from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.models.video import MediaStorage, RemoteCopy
from podcast_mcp.services.media import storage_restore, storage_sync
from podcast_mcp.services.media.storage_profiles import ByoCredentials, ByoProfile, ByoProfileStore
from podcast_mcp.services.media.storage_restore import restore_local
from podcast_mcp.services.media.storage_sync import (
    StorageSyncError,
    SyncStore,
    ledger_path,
    remote_key,
    sync_project,
)
from podcast_mcp.util.datetime_utils import now_iso
from podcast_mcp.util.object_store import ByteSink, ObjectHead

runner = CliRunner()
SECRET = "s3cr3t-value-never-in-a-restore"
KEY_ID = "AKIA-RESTORE-TEST"
ALPHA = b"alpha" * 1000
BRAVO = b"bravo" * 2000


class MemStore:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, dict[str, str]]] = {}
        self.downloads: list[str] = []
        self.fail_after: int | None = None
        self.extra = b""
        self.swap: bytes | None = None

    def head_object(self, object_key: str) -> ObjectHead | None:
        found = self.objects.get(object_key)
        return None if found is None else ObjectHead(len(found[0]), "etag", dict(found[1]))

    def upload_file(
        self,
        local_path: Path,
        object_key: str,
        *,
        content_type: str = "",
        metadata: Mapping[str, str] | None = None,
        on_bytes: Callable[[int], None] | None = None,
    ) -> None:
        self.objects[object_key] = (local_path.read_bytes(), dict(metadata or {}))

    def download_file(self, object_key: str, dest: ByteSink) -> None:
        self.downloads.append(object_key)
        found = self.objects.get(object_key)
        if found is None:
            raise FileNotFoundError(object_key)
        data = (self.swap if self.swap is not None else found[0]) + self.extra
        for start in range(0, len(data), 1000):
            if self.fail_after is not None and start >= self.fail_after:
                raise ConnectionError("dropped")
            dest.write(data[start : start + 1000])

    def delete_object(self, object_key: str) -> None:
        self.objects.pop(object_key, None)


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
    for module in (storage_sync, storage_restore):
        monkeypatch.setattr(module, "ByoProfileStore", lambda: profiles)
        monkeypatch.setattr(module, "ObjectStoreClient", lambda _config: store)
    return profiles


def _make(
    tmp_workspace: Path,
    files: Mapping[str, bytes],
    *,
    hybrid: bool = True,
    extra: list[SourceRecording] | None = None,
) -> Path:
    made = EpisodeProject.create("restore_episode", str(tmp_workspace))
    made.ensure_dirs()
    for name, data in files.items():
        (made.raw_dir() / name).write_bytes(data)
        made.sources.append(SourceRecording(id=name.split(".")[0], path=f"raw/{name}"))
    made.sources.extend(extra or [])
    if hybrid:
        made.storage = ProjectStorage(
            mode=ProjectStorageMode.HYBRID, target=StorageTarget.BYO, byo_profile="studio"
        )
    return save_project(made)


@pytest.fixture
def project(tmp_workspace: Path) -> Path:
    return _make(tmp_workspace, {"a.wav": ALPHA, "b.wav": BRAVO})


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _raw(project: Path) -> Path:
    return load_project(project).raw_dir()


def _synced(project: Path, profiles: ByoProfileStore, store: MemStore) -> None:
    result = sync_project(str(project), profiles=profiles, client_factory=lambda _c: store)
    assert result.wire()["uploaded"] == 2


def _restore(project: Path, profiles: ByoProfileStore, store: MemStore, **kw: Any) -> Any:
    return restore_local(str(project), profiles=profiles, client_factory=lambda _c: store, **kw)


def _statuses(result: Any) -> dict[str, str]:
    return {item["path"]: item["status"] for item in result.items}


def _leftovers(raw: Path) -> list[str]:
    return sorted(p.name for p in raw.iterdir() if p.name.startswith("."))


def _tool_text(result: CallToolResult) -> str:
    content = result.content[0]
    assert isinstance(content, TextContent)
    return content.text


def test_a_deleted_original_comes_back_byte_identical(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _synced(project, profiles, store)
    raw = _raw(project)
    project_bytes = project.read_bytes()
    ledger_bytes = ledger_path(load_project(project)).read_bytes()
    (raw / "a.wav").unlink()

    result = _restore(project, profiles, store)

    assert _statuses(result) == {"raw/a.wav": "restored", "raw/b.wav": "present"}
    assert result.failures == 0
    assert (raw / "a.wav").read_bytes() == ALPHA
    assert sorted(p.name for p in raw.iterdir()) == ["a.wav", "b.wav"]
    before, after = json.loads(project_bytes), json.loads(project.read_bytes())
    recorded = next(s for s in after["sources"] if s["id"] == "a").pop("storage")
    assert not recorded["remote"].get("released") and recorded["remote"]["profile"] == "studio"
    assert recorded["mode"] == "copy" and set(recorded) == {
        "mode",
        "sha256",
        "size_bytes",
        "remote",
    }
    assert after.pop("document_sync")["last_command"]["client_id"] == "system:storage"
    before.pop("document_sync")
    assert after == before
    assert ledger_path(load_project(project)).read_bytes() == ledger_bytes


def test_a_missing_raw_directory_is_recreated_for_the_download(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _synced(project, profiles, store)
    raw = _raw(project)
    for child in raw.iterdir():
        child.unlink()
    raw.rmdir()

    result = _restore(project, profiles, store)

    assert set(_statuses(result).values()) == {"restored"}
    assert (raw / "b.wav").read_bytes() == BRAVO


def test_a_tampered_object_is_refused_and_leaves_the_target_and_directory_clean(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _synced(project, profiles, store)
    raw = _raw(project)
    (raw / "a.wav").unlink()
    store.swap = b"x" * len(ALPHA)

    result = _restore(project, profiles, store)

    assert _statuses(result)["raw/a.wav"] == "checksum_mismatch"
    assert result.items[0]["error"] == "storage_restore_checksum_mismatch"
    assert result.failures == 1
    assert not (raw / "a.wav").exists()
    assert _leftovers(raw) == []


def test_an_object_of_another_size_is_refused_before_any_download(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _synced(project, profiles, store)
    raw = _raw(project)
    (raw / "a.wav").unlink()
    key = remote_key(load_project(project), _sha(ALPHA), "raw/a.wav")
    store.objects[key] = (ALPHA + b"!", store.objects[key][1])

    result = _restore(project, profiles, store)

    assert _statuses(result)["raw/a.wav"] == "checksum_mismatch"
    assert store.downloads == []
    assert not (raw / "a.wav").exists()


def test_an_object_whose_metadata_names_another_sha256_is_refused(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _synced(project, profiles, store)
    raw = _raw(project)
    (raw / "a.wav").unlink()
    key = remote_key(load_project(project), _sha(ALPHA), "raw/a.wav")
    store.objects[key] = (ALPHA, {"sha256": "0" * 64})

    result = _restore(project, profiles, store)

    assert _statuses(result)["raw/a.wav"] == "checksum_mismatch"
    assert store.downloads == []


def test_a_stream_longer_than_the_recorded_size_is_refused_and_cleaned_up(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _synced(project, profiles, store)
    raw = _raw(project)
    (raw / "a.wav").unlink()
    store.extra = b"tail"

    result = _restore(project, profiles, store)

    assert _statuses(result)["raw/a.wav"] == "checksum_mismatch"
    assert not (raw / "a.wav").exists()
    assert _leftovers(raw) == []


def test_an_oversize_stream_is_cut_off_before_it_is_fully_read(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _synced(project, profiles, store)
    raw = _raw(project)
    (raw / "a.wav").unlink()
    store.extra = b"x" * 100_000
    written: list[int] = []
    original = store.download_file

    def counting(object_key: str, dest: ByteSink) -> None:
        class Spy:
            def write(self, data: bytes) -> int:
                written.append(len(data))
                return dest.write(data)

        original(object_key, Spy())

    store.download_file = counting  # type: ignore[method-assign]
    result = _restore(project, profiles, store)

    assert _statuses(result)["raw/a.wav"] == "checksum_mismatch"
    assert sum(written) <= len(ALPHA) + 1000
    assert sorted(p.name for p in raw.iterdir()) == ["b.wav"]


def test_an_interrupted_download_leaves_the_target_untouched_and_no_temp_file(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _synced(project, profiles, store)
    raw = _raw(project)
    (raw / "a.wav").unlink()
    store.fail_after = 2000

    result = _restore(project, profiles, store)

    assert _statuses(result)["raw/a.wav"] == "failed"
    assert result.items[0]["error"] == "storage_restore_download_failed"
    assert sorted(p.name for p in raw.iterdir()) == ["b.wav"]
    store.fail_after = None
    assert _statuses(_restore(project, profiles, store))["raw/a.wav"] == "restored"


def test_a_killed_download_still_removes_its_temp_file(
    project: Path, profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Killed(BaseException):
        pass

    _synced(project, profiles, store)
    raw = _raw(project)
    (raw / "a.wav").unlink()

    def killed(object_key: str, dest: ByteSink) -> None:
        dest.write(b"partial")
        raise Killed

    monkeypatch.setattr(store, "download_file", killed)
    with pytest.raises(Killed):
        _restore(project, profiles, store)
    assert sorted(p.name for p in raw.iterdir()) == ["b.wav"]


def test_a_changed_local_file_is_never_overwritten(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _synced(project, profiles, store)
    raw = _raw(project)
    (raw / "a.wav").write_bytes(b"my edit")
    before = (raw / "a.wav").stat().st_mtime_ns

    result = _restore(project, profiles, store)

    assert _statuses(result) == {"raw/a.wav": "local_changed", "raw/b.wav": "present"}
    assert result.items[0]["error"] == "storage_restore_local_changed"
    assert result.failures == 1
    assert (raw / "a.wav").read_bytes() == b"my edit"
    assert (raw / "a.wav").stat().st_mtime_ns == before
    assert store.downloads == []
    assert _leftovers(raw) == []


def test_a_file_that_appears_during_the_download_is_not_replaced(
    project: Path, profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _synced(project, profiles, store)
    raw = _raw(project)
    (raw / "a.wav").unlink()
    original = store.download_file

    def racing(object_key: str, dest: ByteSink) -> None:
        original(object_key, dest)
        (raw / "a.wav").write_bytes(b"typed meanwhile")

    monkeypatch.setattr(store, "download_file", racing)
    result = _restore(project, profiles, store)

    assert _statuses(result)["raw/a.wav"] == "local_changed"
    assert (raw / "a.wav").read_bytes() == b"typed meanwhile"
    assert _leftovers(raw) == []


@pytest.mark.parametrize("window", ["fsync", "publish"])
def test_a_file_created_while_the_download_is_published_survives(
    project: Path,
    profiles: ByoProfileStore,
    store: MemStore,
    monkeypatch: pytest.MonkeyPatch,
    window: str,
) -> None:
    _synced(project, profiles, store)
    raw = _raw(project)
    (raw / "a.wav").unlink()
    real_fsync = os.fsync
    real_link = os.link
    armed = [True]

    def drop_user_file() -> None:
        if armed[0]:
            armed[0] = False
            (raw / "a.wav").write_bytes(b"typed meanwhile")

    def fsync(fd: int) -> None:
        if window == "fsync":
            drop_user_file()
        real_fsync(fd)

    def link(src: Any, dst: Any, **kw: Any) -> None:
        if window == "publish":
            drop_user_file()
        real_link(src, dst, **kw)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "link", link)
    result = _restore(project, profiles, store)

    assert _statuses(result)["raw/a.wav"] == "local_changed"
    assert result.items[0]["error"] == "storage_restore_local_changed"
    assert (raw / "a.wav").read_bytes() == b"typed meanwhile"
    assert sorted(p.name for p in raw.iterdir()) == ["a.wav", "b.wav"]


@pytest.mark.parametrize("appeared", [False, True])
def test_a_filesystem_without_hard_links_restores_without_clobbering(
    project: Path,
    profiles: ByoProfileStore,
    store: MemStore,
    monkeypatch: pytest.MonkeyPatch,
    appeared: bool,
) -> None:
    _synced(project, profiles, store)
    raw = _raw(project)
    (raw / "a.wav").unlink()

    def no_links(src: Any, dst: Any, **kw: Any) -> None:
        if appeared:
            Path(dst).write_bytes(b"theirs")
        raise PermissionError(errno.EPERM, "links not supported")

    monkeypatch.setattr(os, "link", no_links)
    result = _restore(project, profiles, store)

    assert _statuses(result)["raw/a.wav"] == ("local_changed" if appeared else "restored")
    assert (raw / "a.wav").read_bytes() == (b"theirs" if appeared else ALPHA)
    assert sorted(p.name for p in raw.iterdir()) == ["a.wav", "b.wav"]


def test_a_local_error_during_the_download_is_not_blamed_on_the_bucket(
    project: Path, profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _synced(project, profiles, store)
    raw = _raw(project)
    (raw / "a.wav").unlink()

    def vanished(src: Any, dst: Any, **kw: Any) -> None:
        raise FileNotFoundError(errno.ENOENT, "directory vanished")

    monkeypatch.setattr(os, "link", vanished)
    result = _restore(project, profiles, store)

    assert _statuses(result)["raw/a.wav"] == "failed"
    assert result.items[0]["error"] == "storage_restore_download_failed"
    assert sorted(p.name for p in raw.iterdir()) == ["b.wav"]


def test_present_files_are_hashed_not_trusted_by_mtime_and_left_untouched(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _synced(project, profiles, store)
    raw = _raw(project)
    stamp = {p.name: (p.stat().st_mtime_ns, p.stat().st_ino) for p in raw.iterdir()}

    result = _restore(project, profiles, store)

    assert set(_statuses(result).values()) == {"present"}
    assert store.downloads == []
    assert {p.name: (p.stat().st_mtime_ns, p.stat().st_ino) for p in raw.iterdir()} == stamp

    os.utime(raw / "a.wav", ns=(stamp["a.wav"][0], stamp["a.wav"][0]))
    (raw / "a.wav").write_bytes(b"z" * len(ALPHA))
    os.utime(raw / "a.wav", ns=(stamp["a.wav"][0], stamp["a.wav"][0]))
    assert _statuses(_restore(project, profiles, store))["raw/a.wav"] == "local_changed"


def test_present_files_need_no_connection(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _synced(project, profiles, store)

    def refuse(_config: ObjectStoreConfig) -> SyncStore:
        raise AssertionError("a client was built")

    result = restore_local(str(project), profiles=profiles, client_factory=refuse)
    assert set(_statuses(result).values()) == {"present"}


def test_a_reference_source_is_never_touched(
    tmp_workspace: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    project = _make(tmp_workspace, {"a.wav": ALPHA, "b.wav": BRAVO})
    loaded = load_project(project)
    loaded.sources[0].storage = MediaStorage(mode="reference")
    save_project(loaded)
    _synced(project, profiles, store)
    raw = _raw(project)
    (raw / "a.wav").unlink()
    (raw / "b.wav").unlink()

    result = _restore(project, profiles, store)

    assert _statuses(result) == {"raw/a.wav": "skipped_reference", "raw/b.wav": "restored"}
    assert result.failures == 0
    assert not (raw / "a.wav").exists()
    assert store.downloads == [remote_key(load_project(project), _sha(BRAVO), "raw/b.wav")]


def test_verify_only_writes_nothing_and_says_what_would_be_restored(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _synced(project, profiles, store)
    raw = _raw(project)
    (raw / "a.wav").unlink()
    ws = load_project(project).workspace_path()
    before = {str(p): p.stat().st_mtime_ns for p in ws.rglob("*") if p.is_file()}

    result = _restore(project, profiles, store, verify_only=True)

    assert _statuses(result) == {"raw/a.wav": "would_restore", "raw/b.wav": "present"}
    assert result.failures == 0
    assert store.downloads == []
    assert {str(p): p.stat().st_mtime_ns for p in ws.rglob("*") if p.is_file()} == before
    assert not (raw / "a.wav").exists()


def test_an_object_missing_from_the_bucket_is_reported_and_fails(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _synced(project, profiles, store)
    raw = _raw(project)
    (raw / "a.wav").unlink()
    store.objects.clear()

    result = _restore(project, profiles, store)

    assert _statuses(result)["raw/a.wav"] == "missing_remote"
    assert result.items[0]["error"] == "storage_restore_remote_missing"
    assert result.failures == 1
    assert _leftovers(raw) == []


def test_an_object_that_vanishes_mid_download_is_missing_remote(
    project: Path, profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _synced(project, profiles, store)
    raw = _raw(project)
    (raw / "a.wav").unlink()

    def gone(object_key: str, dest: ByteSink) -> None:
        raise FileNotFoundError(object_key)

    monkeypatch.setattr(store, "download_file", gone)
    result = _restore(project, profiles, store)

    assert _statuses(result)["raw/a.wav"] == "missing_remote"
    assert _leftovers(raw) == []


def test_a_source_with_a_remote_record_restores_without_a_ledger(
    tmp_workspace: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    key = f"originals/elsewhere/{_sha(ALPHA)}.wav"
    store.objects[key] = (ALPHA, {"sha256": _sha(ALPHA)})
    recorded = SourceRecording(
        id="a",
        path="raw/a.wav",
        storage=MediaStorage(
            mode="copy",
            sha256=_sha(ALPHA),
            size_bytes=len(ALPHA),
            remote=RemoteCopy(
                profile="studio",
                key=key,
                sha256=_sha(ALPHA),
                size_bytes=len(ALPHA),
                verified_at=now_iso(),
            ),
        ),
    )
    project = _make(tmp_workspace, {}, extra=[recorded])
    assert not ledger_path(load_project(project)).exists()

    result = _restore(project, profiles, store)

    assert _statuses(result) == {"raw/a.wav": "restored"}
    assert (_raw(project) / "a.wav").read_bytes() == ALPHA


def test_a_recorded_path_outside_the_workspace_is_refused_and_nothing_is_written(
    tmp_workspace: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    key = f"originals/elsewhere/{_sha(ALPHA)}.wav"
    store.objects[key] = (ALPHA, {"sha256": _sha(ALPHA)})
    escaping = SourceRecording(
        id="x",
        path="../escaped.wav",
        storage=MediaStorage(
            mode="copy",
            remote=RemoteCopy(
                profile="studio",
                key=key,
                sha256=_sha(ALPHA),
                size_bytes=len(ALPHA),
                verified_at=now_iso(),
            ),
        ),
    )
    project = _make(tmp_workspace, {}, extra=[escaping])

    result = _restore(project, profiles, store)

    assert _statuses(result) == {"../escaped.wav": "failed"}
    assert result.items[0]["error"] == "storage_restore_source_outside_workspace"
    assert store.downloads == []
    assert not (load_project(project).workspace_path().parent / "escaped.wav").exists()


def test_a_copy_from_another_profile_is_not_fetched_from_this_bucket(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _synced(project, profiles, store)
    raw = _raw(project)
    (raw / "a.wav").unlink()
    path = ledger_path(load_project(project))
    ledger = json.loads(path.read_text(encoding="utf-8"))
    ledger["entries"]["raw/a.wav"]["profile"] = "other"
    path.write_text(json.dumps(ledger), encoding="utf-8")

    result = _restore(project, profiles, store)

    assert _statuses(result)["raw/a.wav"] == "failed"
    assert result.items[0]["error"] == "storage_restore_profile_mismatch"
    assert store.downloads == []


def test_a_local_project_is_refused_with_the_code_sync_uses(
    tmp_workspace: Path, profiles: ByoProfileStore
) -> None:
    project = _make(tmp_workspace, {"a.wav": ALPHA}, hybrid=False)

    def refuse(_config: ObjectStoreConfig) -> SyncStore:
        raise AssertionError("a client was built")

    with pytest.raises(StorageSyncError) as caught:
        restore_local(str(project), profiles=profiles, client_factory=refuse)
    assert caught.value.code == "storage_sync_local"


def test_the_cli_reports_each_source_and_exits_zero_on_success(
    project: Path, host: ByoProfileStore, store: MemStore
) -> None:
    _synced(project, host, store)
    (_raw(project) / "a.wav").unlink()

    result = runner.invoke(app, ["storage", "restore-local", str(project)])

    assert result.exit_code == 0, result.output
    assert "raw/a.wav: restored" in result.output
    assert "raw/b.wav: present" in result.output
    assert (_raw(project) / "a.wav").read_bytes() == ALPHA


def test_the_cli_verify_only_and_json(
    project: Path, host: ByoProfileStore, store: MemStore
) -> None:
    _synced(project, host, store)
    (_raw(project) / "a.wav").unlink()

    result = runner.invoke(
        app, ["storage", "restore-local", str(project), "--verify-only", "--json"]
    )

    assert result.exit_code == 0, result.output
    wire = json.loads(result.output)
    assert (wire["would_restore"], wire["present"], wire["restored"], wire["failures"]) == (
        1,
        1,
        0,
        0,
    )
    assert not (_raw(project) / "a.wav").exists()


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        ("local_changed", "storage_restore_local_changed"),
        ("missing_remote", "storage_restore_remote_missing"),
        ("checksum_mismatch", "storage_restore_checksum_mismatch"),
    ],
)
def test_the_cli_exits_one_on_any_failure_and_names_its_code(
    project: Path, host: ByoProfileStore, store: MemStore, failure: str, code: str
) -> None:
    _synced(project, host, store)
    raw = _raw(project)
    if failure == "local_changed":
        (raw / "a.wav").write_bytes(b"edit")
    else:
        (raw / "a.wav").unlink()
        if failure == "missing_remote":
            store.objects.clear()
        else:
            store.swap = b"y" * len(ALPHA)

    result = runner.invoke(app, ["storage", "restore-local", str(project)])

    assert result.exit_code == 1
    assert f"raw/a.wav: {failure}" in result.output
    assert code in result.output


def test_the_cli_refuses_a_local_project(tmp_workspace: Path, host: ByoProfileStore) -> None:
    project = _make(tmp_workspace, {"a.wav": ALPHA}, hybrid=False)
    result = runner.invoke(app, ["storage", "restore-local", str(project)])
    assert result.exit_code != 0 and "storage_sync_local" in result.output


def test_the_mcp_tool_returns_the_cli_shape_and_flags_failures(
    project: Path, host: ByoProfileStore, store: MemStore
) -> None:
    _synced(project, host, store)
    raw = _raw(project)
    (raw / "a.wav").unlink()

    ok = storage_tools.storage_restore_tool(str(project))
    assert ok.is_error is False
    wire = json.loads(_tool_text(ok))
    assert (wire["restored"], wire["present"], wire["failures"]) == (1, 1, 0)
    assert ok.structured_content == wire
    cli = json.loads(
        runner.invoke(app, ["storage", "restore-local", str(project), "--json"]).output
    )
    assert set(cli) == set(wire)

    (raw / "a.wav").write_bytes(b"edit")
    bad = storage_tools.storage_restore_tool(str(project))
    assert bad.is_error is True
    assert json.loads(_tool_text(bad))["local_changed"] == 1


def test_the_sync_tool_now_flags_a_failed_file_as_an_error(
    project: Path, host: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*args: Any, **kwargs: Any) -> None:
        raise ConnectionError("down")

    ok = storage_tools.storage_sync_tool(str(project))
    assert ok.is_error is False
    store.objects.clear()
    ledger_path(load_project(project)).unlink()
    monkeypatch.setattr(store, "upload_file", down)

    bad = storage_tools.storage_sync_tool(str(project))

    assert bad.is_error is True
    assert json.loads(_tool_text(bad))["failed"] == 2


def test_the_tool_is_registered_and_takes_no_secret() -> None:
    import asyncio
    import inspect

    from podcast_mcp.mcp import server as mcp_server

    assert "storage_restore_tool" in {t.name for t in asyncio.run(mcp_server.mcp.list_tools())}
    params = set(inspect.signature(storage_tools.storage_restore_tool).parameters)
    assert params == {"project_path", "verify_only"}


def test_no_credential_reaches_the_output_the_json_or_the_logs(
    project: Path, host: ByoProfileStore, store: MemStore, caplog: pytest.LogCaptureFixture
) -> None:
    _synced(project, host, store)
    raw = _raw(project)
    (raw / "a.wav").unlink()
    store.fail_after = 1000
    caplog.set_level(logging.DEBUG)
    outputs = [
        runner.invoke(app, ["storage", "restore-local", str(project)]).output,
        runner.invoke(app, ["storage", "restore-local", str(project), "--json"]).output,
        _tool_text(storage_tools.storage_restore_tool(str(project))),
        repr(_restore(project, host, store)),
        caplog.text,
        project.read_text(encoding="utf-8"),
    ]
    for text in outputs:
        assert SECRET not in text and KEY_ID not in text


def test_round_trip_sync_delete_restore_sync_reports_unchanged(
    project: Path, host: ByoProfileStore, store: MemStore
) -> None:
    first = sync_project(str(project), profiles=host, client_factory=lambda _c: store).wire()
    assert first["uploaded"] == 2
    raw = _raw(project)
    for name in ("a.wav", "b.wav"):
        (raw / name).unlink()

    restored = _restore(project, host, store)

    assert set(_statuses(restored).values()) == {"restored"}
    assert (raw / "a.wav").read_bytes() == ALPHA and (raw / "b.wav").read_bytes() == BRAVO
    again = sync_project(str(project), profiles=host, client_factory=lambda _c: store).wire()
    assert (again["uploaded"], again["already_stored"], again["failed"]) == (0, 2, 0)


def test_the_real_object_store_client_round_trips_through_moto(
    tmp_workspace: Path, profiles: ByoProfileStore
) -> None:
    moto = pytest.importorskip("moto")
    boto3 = pytest.importorskip("boto3")
    from podcast_mcp.util.object_store import ObjectStoreClient

    with moto.mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="media")
        config = ObjectStoreConfig(
            "https://s3.us-east-1.amazonaws.com", "us-east-1", "media", "id", "secret"
        )

        def real(_config: ObjectStoreConfig) -> SyncStore:
            return ObjectStoreClient(config)

        project = _make(tmp_workspace, {"a.wav": ALPHA})
        uploaded = sync_project(str(project), profiles=profiles, client_factory=real)
        assert uploaded.wire()["uploaded"] == 1
        raw = _raw(project)
        (raw / "a.wav").unlink()

        result = restore_local(str(project), profiles=profiles, client_factory=real)

        assert _statuses(result) == {"raw/a.wav": "restored"}
        assert (raw / "a.wav").read_bytes() == ALPHA
        assert _leftovers(raw) == []
        client = ObjectStoreClient(config)
        with pytest.raises(FileNotFoundError):
            client.download_file("originals/nope", io.BytesIO())


def test_a_missing_source_that_was_never_synced_is_reported_not_synced(
    project: Path, host: ByoProfileStore, store: MemStore
) -> None:
    raw = _raw(project)
    (raw / "a.wav").unlink()

    result = restore_local(str(project))

    assert _statuses(result) == {"raw/a.wav": "not_synced"}
    assert result.items[0]["error"] == "storage_restore_not_synced"
    assert result.failures == 1
    assert result.wire()["not_synced"] == 1
    assert store.downloads == []
    assert sorted(p.name for p in raw.iterdir()) == ["b.wav"]
    cli = runner.invoke(app, ["storage", "restore-local", str(project)])
    assert cli.exit_code == 1
    assert "raw/a.wav: not_synced (storage_restore_not_synced)" in cli.output
    as_json = json.loads(
        runner.invoke(app, ["storage", "restore-local", str(project), "--json"]).output
    )
    assert as_json["not_synced"] == 1 and as_json["failures"] == 1
    tool = storage_tools.storage_restore_tool(str(project))
    assert tool.is_error is True
    assert json.loads(_tool_text(tool))["items"][0]["status"] == "not_synced"


def test_a_present_source_without_a_ledger_entry_stays_silent(
    project: Path, host: ByoProfileStore, store: MemStore
) -> None:
    result = restore_local(str(project))

    assert result.items == []
    assert result.failures == 0


def test_a_missing_source_whose_ledger_entry_failed_is_reported_not_synced(
    project: Path, host: ByoProfileStore, store: MemStore
) -> None:
    _synced(project, host, store)
    path = ledger_path(load_project(project))
    ledger = json.loads(path.read_text(encoding="utf-8"))
    ledger["entries"]["raw/a.wav"]["state"] = "failed"
    path.write_text(json.dumps(ledger), encoding="utf-8")
    (_raw(project) / "a.wav").unlink()

    result = restore_local(str(project))

    assert _statuses(result) == {"raw/a.wav": "not_synced", "raw/b.wav": "present"}
    assert result.failures == 1
    assert store.downloads == []


def test_a_missing_reference_source_is_skipped_not_reported_unsynced(
    tmp_workspace: Path, host: ByoProfileStore, store: MemStore
) -> None:
    made = EpisodeProject.create("restore_episode", str(tmp_workspace))
    made.ensure_dirs()
    made.sources.append(
        SourceRecording(id="ref", path="raw/ref.wav", storage=MediaStorage(mode="reference"))
    )
    made.storage = ProjectStorage(
        mode=ProjectStorageMode.HYBRID, target=StorageTarget.BYO, byo_profile="studio"
    )
    project = save_project(made)

    result = restore_local(str(project))

    assert _statuses(result) == {"raw/ref.wav": "skipped_reference"}
    assert result.failures == 0
