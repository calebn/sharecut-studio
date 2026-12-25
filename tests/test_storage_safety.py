"""Ways the storage commands could lose the only copy of an original, and the file summary."""

from __future__ import annotations

import contextlib
import json
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from tests.test_storage_restore import ALPHA, BRAVO, KEY_ID, SECRET, MemStore, _make
from typer.testing import CliRunner

from podcast_mcp import settings
from podcast_mcp.cli.main import app
from podcast_mcp.mcp.tools import storage as storage_tools
from podcast_mcp.models import EpisodeProject, load_project, save_project
from podcast_mcp.models.storage import ProjectStorage, ProjectStorageMode, StorageTarget
from podcast_mcp.models.timeline import Clip, MediaAsset, SourceRecording, Track
from podcast_mcp.models.video import MediaStorage, VideoStreamInfo
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app.move_project import move_episode_folder
from podcast_mcp.services.media import storage_release, storage_sync
from podcast_mcp.services.media.storage_modes import remove_profile, set_mode
from podcast_mcp.services.media.storage_profiles import (
    ByoCredentials,
    ByoProfile,
    ByoProfileError,
    ByoProfileStore,
)
from podcast_mcp.services.media.storage_release import release_local
from podcast_mcp.services.media.storage_restore import restore_local
from podcast_mcp.services.media.storage_sync import StorageSyncError, ledger_path, sync_project
from podcast_mcp.util.project_state import render_lock_path

STUDIO = ByoProfile("studio", "https://s3.example.test", "auto", "media")
CREDS = ByoCredentials(KEY_ID, SECRET)
STATES = ("here", "copied", "changed", "failed", "cloud_only", "missing", "outside")


@pytest.fixture(autouse=True)
def _dispatcher_grant() -> Iterator[None]:
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


@pytest.fixture
def profiles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ByoProfileStore:
    root = tmp_path / "config"
    monkeypatch.setattr(settings, "config_dir", lambda: root)
    made = ByoProfileStore()
    made.add(STUDIO, CREDS)
    return made


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> MemStore:
    made = MemStore()
    for module in (storage_sync, storage_release):
        monkeypatch.setattr(module, "ObjectStoreClient", lambda _config: made)
    return made


@pytest.fixture
def project(tmp_workspace: Path) -> Path:
    return _make(tmp_workspace, {"a.wav": ALPHA, "b.wav": BRAVO})


@pytest.fixture
def synced(project: Path, profiles: ByoProfileStore, store: MemStore) -> Path:
    assert sync_project(str(project)).wire()["uploaded"] == 2
    return project


def _release(project: Path) -> Any:
    return release_local(str(project), apply=True)


def _raw(project: Path) -> Path:
    return load_project(project).raw_dir()


def _here(project: Path) -> list[str]:
    return sorted(p.name for p in _raw(project).iterdir())


def _files(project: Path) -> Any:
    return _status(project)["files"]


def _status(project: Path) -> Any:
    return json.loads(storage_tools.storage_status_tool(str(project)))


def _counts(project: Path) -> dict[str, int]:
    files = _files(project)
    return {state: files[state]["count"] for state in STATES if files[state]["count"]}


def _before_first_head(
    store: MemStore, monkeypatch: pytest.MonkeyPatch, act: Callable[[], None]
) -> None:
    real = store.head_object
    done: list[bool] = []

    def head(key: str) -> Any:
        if not done:
            done.append(True)
            act()
        return real(key)

    monkeypatch.setattr(store, "head_object", head)


def test_replace_cannot_repoint_a_bucket_that_holds_the_only_copies(
    synced: Path, profiles: ByoProfileStore
) -> None:
    _release(synced)

    for moved in (
        ByoProfile("studio", "https://other.example.test", "auto", "media"),
        ByoProfile("studio", STUDIO.endpoint_url, "eu", "media"),
        ByoProfile("studio", STUDIO.endpoint_url, "auto", "other"),
    ):
        with pytest.raises(ByoProfileError) as raised:
            profiles.add(moved, CREDS, replace=True)
        assert raised.value.code == "storage_profile_in_use"
        assert profiles.get("studio") == STUDIO

    profiles.add(STUDIO, ByoCredentials("new-id", "new-secret"), replace=True)
    config = profiles.object_store_config("studio")
    assert config is not None and config.access_key_id == "new-id"


def test_replace_can_repoint_a_bucket_that_holds_nothing(profiles: ByoProfileStore) -> None:
    moved = ByoProfile("studio", "https://other.example.test", "auto", "other")

    profiles.add(moved, CREDS, replace=True)

    assert profiles.get("studio") == moved


def test_switching_to_local_during_a_release_frees_nothing(
    synced: Path, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _before_first_head(
        store,
        monkeypatch,
        lambda: set_mode(str(synced), ProjectStorageMode.LOCAL, apply=True),
    )

    result = _release(synced)

    assert load_project(synced).storage is None
    assert _here(synced) == ["a.wav", "b.wav"]
    assert result.wire()["released"] == 0
    assert all(s.storage is None or s.storage.remote is None for s in load_project(synced).sources)


def test_removing_the_profile_during_a_release_never_loses_both_copies(
    synced: Path, profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    removed: list[bool] = []
    _before_first_head(store, monkeypatch, lambda: removed.append(remove_profile("studio")))

    _release(synced)

    assert removed == [True]
    assert _here(synced) == ["a.wav", "b.wav"]
    assert profiles.holds("studio") == ()


def test_two_profile_writers_both_keep_their_row(
    profiles: ByoProfileStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = ByoProfileStore._read_secrets
    barrier = threading.Barrier(2)

    def read_then_meet(self: ByoProfileStore) -> Any:
        found = real(self)
        with contextlib.suppress(threading.BrokenBarrierError):
            barrier.wait(timeout=0.5)
        return found

    monkeypatch.setattr(ByoProfileStore, "_read_secrets", read_then_meet)
    threads = [
        threading.Thread(
            target=ByoProfileStore().add,
            args=(ByoProfile(name, STUDIO.endpoint_url, "auto", "media"), CREDS),
        )
        for name in ("one", "two")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert [p.name for p in profiles.list()] == ["one", "studio", "two"]


def test_a_new_bucket_under_an_old_name_does_not_count_as_copied(
    synced: Path, profiles: ByoProfileStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _counts(synced) == {"copied": 2}
    assert remove_profile("studio")
    profiles.add(ByoProfile("studio", STUDIO.endpoint_url, "auto", "fresh"), CREDS)
    fresh = MemStore()
    monkeypatch.setattr(storage_sync, "ObjectStoreClient", lambda _config: fresh)

    assert _counts(synced) == {"here": 2}
    assert sync_project(str(synced)).wire()["uploaded"] == 2
    assert _counts(synced) == {"copied": 2}


def test_an_old_ledger_without_a_bucket_id_heals_with_no_upload(
    synced: Path, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = ledger_path(load_project(synced))
    data = json.loads(path.read_text())
    for row in data["entries"].values():
        row.pop("bucket_id", None)
    path.write_text(json.dumps(data))
    assert _counts(synced) == {"here": 2}

    def no_upload(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("nothing is uploaded")

    monkeypatch.setattr(store, "upload_file", no_upload)

    assert sync_project(str(synced)).wire()["already_stored"] == 2
    assert _counts(synced) == {"copied": 2}


def test_get_back_after_a_move_lets_the_bucket_be_removed(
    synced: Path, profiles: ByoProfileStore, store: MemStore, tmp_path: Path
) -> None:
    _release(synced)
    dest = tmp_path / "elsewhere"
    dest.mkdir()

    moved = move_episode_folder(
        synced, str(dest), jobs=None, caller_client_id=None, serve=lambda _path: None
    ).project_path

    assert profiles.holds("studio") == (str(moved.resolve()),)
    restored = restore_local(str(moved), client_factory=lambda _c: store)
    assert restored.wire()["restored"] == 2
    assert profiles.holds("studio") == ()
    assert remove_profile("studio") is True


@pytest.mark.parametrize("verify_only", [False, True])
def test_a_second_sync_of_a_project_is_refused_while_one_runs(
    project: Path,
    profiles: ByoProfileStore,
    store: MemStore,
    monkeypatch: pytest.MonkeyPatch,
    verify_only: bool,
) -> None:
    real = store.upload_file
    refused: list[str] = []
    started: list[bool] = []

    def second() -> None:
        try:
            sync_project(str(project), verify_only=verify_only)
        except StorageSyncError as exc:
            refused.append(exc.code)

    def upload(*args: Any, **kwargs: Any) -> None:
        if not started:
            started.append(True)
            thread = threading.Thread(target=second)
            thread.start()
            thread.join(timeout=20)
        real(*args, **kwargs)

    monkeypatch.setattr(store, "upload_file", upload)

    assert sync_project(str(project)).wire()["uploaded"] == 2

    assert refused == ["storage_sync_running"]
    rows = json.loads(ledger_path(load_project(project)).read_text())["entries"]
    assert {name: row["state"] for name, row in rows.items()} == {
        "raw/a.wav": "stored",
        "raw/b.wav": "stored",
    }


_HOLD = """
import sys, filelock
with filelock.FileLock(sys.argv[1]):
    print("held", flush=True)
    sys.stdin.read()
"""


def test_release_frees_nothing_while_another_process_renders(
    synced: Path, profiles: ByoProfileStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage_release, "_RENDER_GRACE_SEC", 0.1)
    monkeypatch.setattr(storage_release, "_RENDER_WAIT_SEC", 0.1)
    lock = render_lock_path(load_project(synced))
    lock.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLD, str(lock)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "held"
        result = _release(synced)
    finally:
        holder.communicate(timeout=20)

    assert _here(synced) == ["a.wav", "b.wav"]
    assert {i["error"] for i in result.items} == {"storage_release_render_busy"}
    assert result.failed_run
    assert profiles.holds("studio") == ()
    assert _release(synced).wire()["released"] == 2


def _one_source(tmp_workspace: Path, **source: Any) -> Path:
    made = EpisodeProject.create("summary_episode", str(tmp_workspace))
    made.ensure_dirs()
    (made.raw_dir() / "a.wav").write_bytes(ALPHA)
    made.sources.append(SourceRecording(id="a", **{"path": "raw/a.wav", **source}))
    made.storage = ProjectStorage(
        mode=ProjectStorageMode.HYBRID, target=StorageTarget.BYO, byo_profile="studio"
    )
    return save_project(made)


def _nothing(_path: Path) -> None:
    return None


def _sync(path: Path) -> None:
    sync_project(str(path))


def _sync_then(change: Callable[[Path], None]) -> Callable[[Path], None]:
    def run(path: Path) -> None:
        sync_project(str(path))
        change(path)

    return run


def _fail_ledger(path: Path) -> None:
    ledger = ledger_path(load_project(path))
    data = json.loads(ledger.read_text())
    data["entries"]["raw/a.wav"]["state"] = "failed"
    ledger.write_text(json.dumps(data))


@pytest.mark.parametrize(
    ("prepare", "state", "size", "freeable"),
    [
        (_nothing, "here", len(ALPHA), 0),
        (_sync, "copied", len(ALPHA), len(ALPHA)),
        (_sync_then(lambda p: (_raw(p) / "a.wav").write_bytes(b"x")), "changed", 1, 0),
        (_sync_then(_fail_ledger), "failed", len(ALPHA), 0),
        (_sync_then(lambda p: (_raw(p) / "a.wav").unlink()), "cloud_only", len(ALPHA), 0),
        (_sync_then(lambda p: _release(p) and None), "cloud_only", len(ALPHA), 0),
        (lambda p: (_raw(p) / "a.wav").unlink(), "missing", 0, 0),
    ],
)
def test_each_original_has_one_state(
    tmp_workspace: Path,
    profiles: ByoProfileStore,
    store: MemStore,
    prepare: Callable[[Path], None],
    state: str,
    size: int,
    freeable: int,
) -> None:
    path = _one_source(tmp_workspace)
    prepare(path)

    files = _files(path)

    assert {s: files[s] for s in STATES if files[s]["count"]} == {
        state: {"count": 1, "bytes": size}
    }
    assert files["freeable_bytes"] == freeable
    assert (files["last_checked_at"] is not None) == (state == "copied")


def test_references_links_video_and_outside_files_are_counted_apart(
    tmp_workspace: Path, profiles: ByoProfileStore, store: MemStore, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.wav"
    outside.write_bytes(BRAVO)
    video = VideoStreamInfo(codec="h264", width=2, height=2, fps_num=30, duration_sec=1.0)
    path = _make(
        tmp_workspace,
        {"a.wav": ALPHA, "b.wav": BRAVO},
        extra=[
            SourceRecording(id="ref", path="raw/ref.wav", storage=MediaStorage(mode="reference")),
            SourceRecording(id="out", path=str(outside)),
            SourceRecording(id="cam", path="raw/video/cam.mp4", video=video),
        ],
    )
    raw = _raw(path)
    (raw / "ref.wav").write_bytes(ALPHA)
    (raw / "video").mkdir(exist_ok=True)
    (raw / "video" / "cam.mp4").write_bytes(b"picture")
    (raw.parent / "twin.wav").hardlink_to(raw / "b.wav")
    sync_project(str(path))

    files = _files(path)

    assert _counts(path) == {"copied": 3, "outside": 1}
    assert files["outside"]["bytes"] == len(BRAVO)
    assert files["video"] == {"count": 1, "bytes": len(b"picture")}
    assert sum(files[s]["count"] for s in STATES) == 4
    assert files["freeable_bytes"] == len(ALPHA)


def test_status_reads_no_file_and_opens_no_socket(
    synced: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def spy(name: str) -> Callable[..., Any]:
        def called(*_args: Any, **_kwargs: Any) -> Any:
            calls.append(name)
            raise AssertionError(name)

        return called

    for module in (storage_sync, storage_release):
        monkeypatch.setattr(module, "sha256_of", spy("hash"))
        monkeypatch.setattr(module, "ObjectStoreClient", spy("client"))
    monkeypatch.setattr(socket.socket, "connect", spy("connect"))
    monkeypatch.setattr(socket, "getaddrinfo", spy("resolve"))
    real_open = Path.open
    raw = _raw(synced)

    def open_guard(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.parent == raw:
            calls.append("read")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_guard)

    assert _counts(synced) == {"copied": 2}
    assert calls == []


@pytest.mark.parametrize(
    ("loosen", "reason"),
    [(False, "storage_profile_missing"), (True, "storage_secrets_not_private")],
)
def test_status_says_why_it_works_as_local(
    synced: Path, profiles: ByoProfileStore, loosen: bool, reason: str
) -> None:
    assert _status(synced)["reason"] is None
    if loosen:
        (settings.config_dir() / "storage-profile-secrets.json").chmod(0o644)
    else:
        assert profiles.remove("studio")

    status = _status(synced)

    assert (status["effective_mode"], status["reason"]) == ("local", reason)
    assert status["files"]["freeable_bytes"] == 0


def test_cli_and_mcp_report_the_same_summary(synced: Path) -> None:
    runner = CliRunner()

    as_json = runner.invoke(app, ["storage", "status", str(synced), "--json"])
    text = runner.invoke(app, ["storage", "status", str(synced)])

    assert json.loads(as_json.output) == _status(synced)
    size = len(ALPHA) + len(BRAVO)
    assert f"Originals: 2 copied. {size} bytes can be freed." in text.output


def _import_audio(project: Path, track_id: str, data: bytes) -> Path:
    """A track with media and no source, as Import audio and ``episode add-track`` leave it."""
    name = f"{track_id}.wav"
    (_raw(project) / name).write_bytes(data)
    made = load_project(project)
    made.tracks.append(Track(id=track_id, label=track_id, media=MediaAsset(path=f"raw/{name}")))
    save_project(made, project)
    return _raw(project) / name


def _status_line(project: Path) -> str:
    return CliRunner().invoke(app, ["storage", "status", str(project)]).output


def test_status_counts_audio_no_source_names_yet_as_not_copied(synced: Path) -> None:
    _import_audio(synced, "guest", b"guest" * 10)

    files = _status(synced)["files"]

    assert files["here"] == {"count": 1, "bytes": 50}
    assert files["copied"]["count"] == 2
    assert "1 not copied, 2 copied." in _status_line(synced)
    assert sync_project(str(synced)).wire()["uploaded"] == 1
    assert _status(synced)["files"]["copied"]["count"] == 3


def test_status_counts_a_missing_import_as_missing(synced: Path) -> None:
    _import_audio(synced, "guest", b"guest").unlink()

    files = _status(synced)["files"]

    assert (files["here"]["count"], files["missing"]["count"]) == (0, 1)


def test_status_counts_no_second_file_for_audio_a_source_covers(synced: Path) -> None:
    made = load_project(synced)
    first, second = made.sources[0], made.sources[1]
    second.video = VideoStreamInfo(codec="h264", width=2, height=2, fps_num=30, duration_sec=1.0)
    made.tracks.extend(
        [
            # The same file as a source, and a video file.
            Track(id="same", label="same", media=MediaAsset(path=first.path)),
            Track(id="video", label="video", media=MediaAsset(path=second.path)),
            # Consolidated ingest: every clip reads a source, not the track's mixdown.
            Track(id="mixed", label="mixed", media=MediaAsset(path="artifacts/mixed.wav")),
        ]
    )
    made.clips.append(
        Clip(
            id="c1",
            track_id="mixed",
            source_id=first.id,
            source_start=0,
            source_end=1,
            timeline_start=0,
        )
    )
    save_project(made, synced)

    assert _status(synced)["files"]["here"]["count"] == 0
