from __future__ import annotations

import builtins
import hashlib
import io
import json
import os
import shutil
import socket
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
from mcp.types import CallToolResult, TextContent
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.config.runtime import ObjectStoreConfig
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import storage as storage_tools
from podcast_mcp.models import EpisodeProject, load_project, save_project
from podcast_mcp.models.storage import ProjectStorage, ProjectStorageMode, StorageTarget
from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.services.media import storage_sync
from podcast_mcp.services.media.storage_modes import set_mode
from podcast_mcp.services.media.storage_profiles import ByoCredentials, ByoProfile, ByoProfileStore
from podcast_mcp.services.media.storage_sync import (
    StorageSyncError,
    SyncStore,
    ledger_path,
    read_ledger,
    sync_project,
)
from podcast_mcp.util.object_store import ByteSink, ObjectHead

HYBRID = ProjectStorageMode.HYBRID
BYO = StorageTarget.BYO
runner = CliRunner()
SECRET = "s3cr3t-value-never-in-a-ledger"
KEY_ID = "AKIA-SYNC-TEST"


class Killed(BaseException):
    pass


class FakeStore:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[int, dict[str, str]]] = {}
        self.uploads: list[str] = []
        self.heads = 0
        self.fail_with: BaseException | None = None
        self.corrupt = False

    def head_object(self, object_key: str) -> ObjectHead | None:
        self.heads += 1
        found = self.objects.get(object_key)
        return None if found is None else ObjectHead(found[0], "etag", dict(found[1]))

    def upload_file(
        self,
        local_path: Path,
        object_key: str,
        *,
        content_type: str = "",
        metadata: Mapping[str, str] | None = None,
        on_bytes: Callable[[int], None] | None = None,
    ) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        size = local_path.stat().st_size
        meta = dict(metadata or {})
        if self.corrupt:
            size += 1
        self.uploads.append(object_key)
        self.objects[object_key] = (size, meta)

    def download_file(self, object_key: str, dest: ByteSink) -> None:
        raise NotImplementedError

    def delete_object(self, object_key: str) -> None:
        self.objects.pop(object_key, None)


@pytest.fixture
def store() -> FakeStore:
    return FakeStore()


@pytest.fixture
def factory(store: FakeStore) -> Callable[[ObjectStoreConfig], SyncStore]:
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
    profiles: ByoProfileStore, store: FakeStore, monkeypatch: pytest.MonkeyPatch
) -> ByoProfileStore:
    monkeypatch.setattr(storage_sync, "ByoProfileStore", lambda: profiles)
    monkeypatch.setattr(storage_sync, "ObjectStoreClient", lambda _config: store)
    return profiles


def _make(tmp_workspace: Path, files: Mapping[str, bytes], *, hybrid: bool = True) -> Path:
    made = EpisodeProject.create("sync_episode", str(tmp_workspace))
    made.ensure_dirs()
    for name, data in files.items():
        (made.raw_dir() / name).write_bytes(data)
        made.sources.append(SourceRecording(id=name.split(".")[0], path=f"raw/{name}"))
    if hybrid:
        made.storage = ProjectStorage(mode=HYBRID, target=BYO, byo_profile="studio")
    return save_project(made)


@pytest.fixture
def project(tmp_workspace: Path) -> Path:
    return _make(tmp_workspace, {"a.wav": b"alpha" * 1000, "b.wav": b"bravo" * 2000})


def _tool_text(result: CallToolResult) -> str:
    content = result.content[0]
    assert isinstance(content, TextContent)
    return content.text


def _tool_json(result: CallToolResult) -> Any:
    return json.loads(_tool_text(result))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _ledger(project: Path) -> dict[str, Any]:
    return json.loads(ledger_path(load_project(project)).read_text(encoding="utf-8"))


def _snapshot(root: Path) -> dict[str, tuple[bool, str, int, int]]:
    out: dict[str, tuple[bool, str, int, int]] = {}
    for path in sorted((root).rglob("*")):
        if path.is_file() and "artifacts" not in path.parts:
            st = path.stat()
            out[str(path)] = (True, _sha(path.read_bytes()), st.st_mtime_ns, st.st_ino)
    return out


def _sync(project: Path, profiles: ByoProfileStore, factory: Any, **kw: Any) -> Any:
    return sync_project(str(project), profiles=profiles, client_factory=factory, **kw)


def test_sync_uploads_each_original_once_to_a_content_addressed_key(
    project: Path, profiles: ByoProfileStore, factory: Any, store: FakeStore
) -> None:
    result = _sync(project, profiles, factory)
    wire = result.wire()
    assert (wire["uploaded"], wire["failed"], wire["already_stored"]) == (2, 0, 0)
    keys = sorted(store.objects)
    prefix = keys[0].rsplit("/", 1)[0]
    assert prefix.startswith("originals/") and all(k.startswith(prefix + "/") for k in keys)
    assert {k.rsplit("/", 1)[1] for k in keys} == {
        _sha(b"alpha" * 1000) + ".wav",
        _sha(b"bravo" * 2000) + ".wav",
    }
    assert all(meta["sha256"] == k.rsplit("/", 1)[1][:64] for k, (_, meta) in store.objects.items())
    entries = _ledger(project)["entries"]
    assert {e["state"] for e in entries.values()} == {"stored"}
    assert all(e["verified_at"] for e in entries.values())


def test_i8_stored_only_after_the_bucket_shows_the_same_size_and_sha256(
    project: Path, profiles: ByoProfileStore, factory: Any, store: FakeStore
) -> None:
    store.corrupt = True
    result = _sync(project, profiles, factory)
    assert result.wire()["failed"] == 2
    entries = _ledger(project)["entries"]
    assert {e["state"] for e in entries.values()} == {"failed"}
    assert {e["error"] for e in entries.values()} == {"storage_sync_remote_mismatch"}
    assert all(e["verified_at"] is None for e in entries.values())
    assert store.objects


def test_i8_a_remote_object_with_another_sha256_is_a_mismatch_and_is_left_alone(
    project: Path, profiles: ByoProfileStore, factory: Any, store: FakeStore
) -> None:
    sha = _sha(b"alpha" * 1000)
    key = next(
        k for k in (_probe_keys(project, profiles, factory, store)) if k.endswith(sha + ".wav")
    )
    store.objects[key] = (5000, {"sha256": "0" * 64})
    store.uploads.clear()
    result = _sync(project, profiles, factory)
    states = {i["path"]: i["error"] for i in result.items}
    assert states["raw/a.wav"] == "storage_sync_remote_mismatch"
    assert key not in store.uploads
    assert store.objects[key] == (5000, {"sha256": "0" * 64})


def _probe_keys(project: Path, profiles: Any, factory: Any, store: FakeStore) -> list[str]:
    _sync(project, profiles, factory)
    keys = list(store.objects)
    store.objects.clear()
    ledger_path(load_project(project)).unlink()
    return keys


def test_i9_interrupted_sync_then_resume_leaves_one_key_per_file(
    project: Path, profiles: ByoProfileStore, factory: Any, store: FakeStore
) -> None:
    store.fail_with = Killed()
    with pytest.raises(Killed):
        _sync(project, profiles, factory)
    assert {e["state"] for e in _ledger(project)["entries"].values()} == {"uploading"}
    store.fail_with = None
    result = _sync(project, profiles, factory)
    assert result.wire()["uploaded"] + result.wire()["already_stored"] == 2
    assert len(store.objects) == 2
    assert len(store.uploads) == len(set(store.uploads)) == 2


def test_i9_two_files_with_the_same_content_share_one_key(
    tmp_workspace: Path, profiles: ByoProfileStore, factory: Any, store: FakeStore
) -> None:
    project = _make(tmp_workspace, {"a.wav": b"same", "b.wav": b"same"})
    result = _sync(project, profiles, factory)
    assert len(store.objects) == len(store.uploads) == 1
    assert result.wire()["uploaded"] == 1 and result.wire()["already_stored"] == 1


def test_a_second_run_uploads_nothing(
    project: Path, profiles: ByoProfileStore, factory: Any, store: FakeStore
) -> None:
    _sync(project, profiles, factory)
    store.uploads.clear()
    wire = _sync(project, profiles, factory).wire()
    assert store.uploads == []
    assert (wire["uploaded"], wire["already_stored"], wire["failed"]) == (0, 2, 0)


def test_deleting_the_ledger_recovers_by_head_without_uploading(
    project: Path, profiles: ByoProfileStore, factory: Any, store: FakeStore
) -> None:
    _sync(project, profiles, factory)
    ledger_path(load_project(project)).unlink()
    store.uploads.clear()
    wire = _sync(project, profiles, factory).wire()
    assert store.uploads == [] and wire["already_stored"] == 2
    assert {e["state"] for e in _ledger(project)["entries"].values()} == {"stored"}


def test_an_unreadable_ledger_degrades_with_a_coded_warning(
    project: Path, profiles: ByoProfileStore, factory: Any, store: FakeStore
) -> None:
    path = ledger_path(load_project(project))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ not json", encoding="utf-8")
    result = _sync(project, profiles, factory)
    assert any(w.startswith("storage_sync_ledger_unreadable") for w in result.warnings)
    assert result.wire()["uploaded"] == 2
    assert read_ledger(path)[1] == []


def test_a_failed_upload_is_recorded_and_a_rerun_retries_it(
    project: Path, profiles: ByoProfileStore, factory: Any, store: FakeStore
) -> None:
    store.fail_with = ConnectionError(f"boom {SECRET}")
    result = _sync(project, profiles, factory)
    assert result.wire()["failed"] == 2
    entries = _ledger(project)["entries"]
    assert {e["error"] for e in entries.values()} == {"storage_sync_upload_failed"}
    assert SECRET not in json.dumps(entries) and SECRET not in repr(result)
    store.fail_with = None
    assert _sync(project, profiles, factory).wire()["uploaded"] == 2
    assert {e["state"] for e in _ledger(project)["entries"].values()} == {"stored"}


def test_a_missing_original_fails_that_file_and_the_rest_continue(
    project: Path, profiles: ByoProfileStore, factory: Any, store: FakeStore
) -> None:
    (load_project(project).raw_dir() / "a.wav").unlink()
    result = _sync(project, profiles, factory)
    by_path = {i["path"]: i for i in result.items}
    assert by_path["raw/a.wav"]["error"] == "storage_sync_source_missing"
    assert by_path["raw/b.wav"]["action"] == "uploaded"


def test_a_file_that_changes_during_the_copy_is_not_marked_stored(
    project: Path, profiles: ByoProfileStore, store: FakeStore
) -> None:
    target = load_project(project).raw_dir() / "a.wav"

    class Racing(FakeStore):
        def upload_file(self, local_path: Path, object_key: str, **kw: Any) -> None:
            super().upload_file(local_path, object_key, **kw)
            if local_path == target.resolve():
                local_path.write_bytes(b"changed while uploading")

    racing = Racing()
    result = _sync(project, profiles, lambda _c: racing)
    assert {i["path"]: i["error"] for i in result.items}["raw/a.wav"] == (
        "storage_sync_source_changed"
    )
    stale = [k for k in racing.uploads if k not in racing.objects]
    assert len(stale) == 1


def test_verify_only_reheads_stored_entries_and_uploads_nothing(
    project: Path, profiles: ByoProfileStore, factory: Any, store: FakeStore
) -> None:
    _sync(project, profiles, factory)
    before = {k: v["verified_at"] for k, v in _ledger(project)["entries"].items()}
    store.uploads.clear()
    wire = _sync(project, profiles, factory, verify_only=True).wire()
    assert wire["verified"] == 2 and store.uploads == []
    after = {k: v["verified_at"] for k, v in _ledger(project)["entries"].items()}
    assert all(after[k] >= before[k] for k in before) and after != before


def test_verify_only_flags_a_remote_object_that_went_missing_and_skips_unsynced_files(
    project: Path, profiles: ByoProfileStore, factory: Any, store: FakeStore
) -> None:
    _sync(project, profiles, factory)
    victim = next(k for k in store.objects if k.endswith(_sha(b"alpha" * 1000) + ".wav"))
    del store.objects[victim]
    wire = _sync(project, profiles, factory, verify_only=True).wire()
    assert wire["failed"] == 1 and wire["verified"] == 1
    assert len(store.uploads) == 2


def test_verify_only_on_a_project_never_synced_leaves_every_file_pending(
    project: Path, profiles: ByoProfileStore, factory: Any, store: FakeStore
) -> None:
    wire = _sync(project, profiles, factory, verify_only=True).wire()
    assert (wire["pending"], wire["verified"], wire["failed"]) == (2, 0, 0)
    assert store.uploads == [] and not ledger_path(load_project(project)).exists()


def test_video_sources_are_listed_and_left_for_vault(
    tmp_workspace: Path, profiles: ByoProfileStore, factory: Any, store: FakeStore
) -> None:
    from podcast_mcp.models.video import VideoStreamInfo

    made = load_project(_make(tmp_workspace, {"a.wav": b"audio"}))
    (made.raw_dir() / "cam.mp4").write_bytes(b"video")
    made.sources.append(
        SourceRecording(
            id="cam",
            path="raw/cam.mp4",
            video=VideoStreamInfo(
                codec="h264", width=1920, height=1080, fps_num=30, duration_sec=1.0
            ),
        )
    )
    path = save_project(made)
    result = _sync(path, profiles, factory)
    assert result.skipped_video == ["raw/cam.mp4"]
    assert len(store.objects) == 1


def test_local_is_refused_with_a_code_and_makes_no_network_call(
    tmp_workspace: Path,
    profiles: ByoProfileStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _make(tmp_workspace, {"a.wav": b"audio"}, hybrid=False)
    calls: list[object] = []

    def spy(*args: object, **kwargs: object) -> None:
        calls.append(args)
        raise AssertionError("network used")

    def never(_config: ObjectStoreConfig) -> SyncStore:
        calls.append("factory")
        raise AssertionError("client built")

    monkeypatch.setattr(socket.socket, "connect", spy)
    monkeypatch.setattr(socket, "create_connection", spy)
    with pytest.raises(StorageSyncError) as err:
        _sync(project, profiles, never)
    assert err.value.code == "storage_sync_local"
    assert calls == [] and not ledger_path(load_project(project)).exists()


def test_a_hosted_project_keeps_the_existing_refusal(
    tmp_workspace: Path, profiles: ByoProfileStore, factory: Any
) -> None:
    made = EpisodeProject.create("hosted_episode", str(tmp_workspace))
    made.ensure_dirs()
    made.storage = ProjectStorage(mode=HYBRID, target=StorageTarget.HOSTED, workspace_id="ws-1")
    path = save_project(made)
    with pytest.raises(StorageSyncError) as err:
        _sync(path, profiles, factory)
    assert err.value.code == "storage_hosted_unavailable"


def test_a_byo_project_without_a_usable_profile_works_as_local_and_is_refused(
    project: Path, tmp_path: Path, factory: Any
) -> None:
    with pytest.raises(StorageSyncError) as err:
        sync_project(
            str(project), profiles=ByoProfileStore(tmp_path / "none"), client_factory=factory
        )
    assert err.value.code == "storage_sync_local"


def _spy_filesystem(monkeypatch: pytest.MonkeyPatch, guarded: set[Path]) -> list[str]:
    hits: list[str] = []

    def watch(name: str, original: Callable[..., Any], *, paths: int = 1) -> Callable[..., Any]:
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            for arg in args[:paths]:
                if isinstance(arg, (str, bytes, os.PathLike)):
                    try:
                        resolved = Path(os.fsdecode(arg)).resolve()
                    except OSError:
                        continue
                    if resolved in guarded:
                        hits.append(f"{name} {resolved.name}")
            return original(*args, **kwargs)

        return wrapper

    for name in ("unlink", "remove", "rmdir", "truncate"):
        monkeypatch.setattr(os, name, watch(f"os.{name}", getattr(os, name)))
    for name in ("rename", "replace"):
        monkeypatch.setattr(os, name, watch(f"os.{name}", getattr(os, name), paths=2))
    for name in ("move", "copyfile", "copy2"):
        monkeypatch.setattr(shutil, name, watch(f"shutil.{name}", getattr(shutil, name), paths=2))
    monkeypatch.setattr(shutil, "rmtree", watch("shutil.rmtree", shutil.rmtree))

    def write_open(original: Callable[..., Any]) -> Callable[..., Any]:
        def wrapper(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
            if isinstance(file, (str, bytes, os.PathLike)) and any(c in mode for c in "wax+"):
                try:
                    resolved = Path(os.fsdecode(file)).resolve()
                except OSError:
                    resolved = None
                if resolved in guarded:
                    hits.append(f"open[{mode}] {resolved.name}")
            return original(file, mode, *args, **kwargs)

        return wrapper

    monkeypatch.setattr(builtins, "open", write_open(builtins.open))
    monkeypatch.setattr(io, "open", write_open(io.open))
    return hits


def test_i7_no_entry_point_touches_a_local_original(
    tmp_workspace: Path,
    profiles: ByoProfileStore,
    store: FakeStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _make(tmp_workspace, {"a.wav": b"alpha" * 500, "b.wav": b"bravo" * 900})
    raw = load_project(project).raw_dir()
    guarded = {(raw / n).resolve() for n in ("a.wav", "b.wav")}
    hits = _spy_filesystem(monkeypatch, guarded)
    monkeypatch.setattr(storage_sync, "ByoProfileStore", lambda: profiles)
    monkeypatch.setattr(storage_sync, "ObjectStoreClient", lambda _config: store)
    before = _snapshot(raw)

    def runs() -> list[Callable[[], object]]:
        return [
            lambda: sync_project(str(project), profiles=profiles, client_factory=lambda _c: store),
            lambda: sync_project(str(project), profiles=profiles, client_factory=lambda _c: store),
            lambda: sync_project(
                str(project), profiles=profiles, client_factory=lambda _c: store, verify_only=True
            ),
            lambda: runner.invoke(app, ["storage", "sync", str(project), "--json"]),
            lambda: runner.invoke(app, ["storage", "sync", str(project), "--verify-only"]),
            lambda: storage_tools.storage_sync_tool(str(project)),
            lambda: storage_tools.storage_sync_tool(str(project), verify_only=True),
        ]

    for run in runs():
        run()
    store.corrupt = True
    store.objects.clear()
    ledger_path(load_project(project)).unlink()
    runs()[0]()
    store.corrupt = False
    store.fail_with = ConnectionError("down")
    store.objects.clear()
    runs()[0]()
    store.fail_with = Killed()
    with pytest.raises(Killed):
        runs()[0]()
    assert hits == []
    assert _snapshot(raw) == before


def test_i5_cli_and_mcp_call_the_one_service_and_agree(
    project: Path, host: ByoProfileStore, store: FakeStore
) -> None:
    cli = runner.invoke(app, ["storage", "sync", str(project), "--json"])
    assert cli.exit_code == 0
    first = json.loads(cli.output)
    assert first["uploaded"] == 2
    mcp = _tool_json(storage_tools.storage_sync_tool(str(project)))
    assert mcp["already_stored"] == 2 and mcp["uploaded"] == 0
    assert {k: v for k, v in first.items() if k not in ("uploaded", "already_stored", "items")} == {
        k: v for k, v in mcp.items() if k not in ("uploaded", "already_stored", "items")
    }
    verify_cli = json.loads(
        runner.invoke(app, ["storage", "sync", str(project), "--verify-only", "--json"]).output
    )
    verify_mcp = _tool_json(storage_tools.storage_sync_tool(str(project), verify_only=True))
    assert verify_cli["verified"] == verify_mcp["verified"] == 2


def test_the_cli_exits_non_zero_on_a_failed_file_and_names_its_code(
    project: Path, host: ByoProfileStore, store: FakeStore
) -> None:
    store.corrupt = True
    result = runner.invoke(app, ["storage", "sync", str(project)])
    assert result.exit_code == 1
    assert "storage_sync_remote_mismatch" in result.output


def test_the_cli_reports_the_local_refusal_with_its_code(
    tmp_workspace: Path, host: ByoProfileStore
) -> None:
    project = _make(tmp_workspace, {"a.wav": b"x"}, hybrid=False)
    result = runner.invoke(app, ["storage", "sync", str(project)])
    assert result.exit_code != 0 and "storage_sync_local" in result.output


def test_the_tool_is_registered_and_takes_no_secret() -> None:
    import asyncio
    import inspect

    assert "storage_sync_tool" in {t.name for t in asyncio.run(mcp_server.mcp.list_tools())}
    params = set(inspect.signature(storage_tools.storage_sync_tool).parameters)
    assert params == {"project_path", "verify_only"}


def test_no_credential_reaches_the_ledger_the_output_or_the_project(
    project: Path, host: ByoProfileStore, store: FakeStore
) -> None:
    set_mode(str(project), HYBRID, target=BYO, byo_profile="studio", apply=True, profiles=host)
    outputs = [
        runner.invoke(app, ["storage", "sync", str(project), "--json"]).output,
        runner.invoke(app, ["storage", "sync", str(project)]).output,
        _tool_text(storage_tools.storage_sync_tool(str(project))),
        ledger_path(load_project(project)).read_text(encoding="utf-8"),
        project.read_text(encoding="utf-8"),
        repr(sync_project(str(project), profiles=host, client_factory=lambda _c: store)),
    ]
    for text in outputs:
        assert SECRET not in text and KEY_ID not in text
