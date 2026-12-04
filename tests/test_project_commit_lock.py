"""Cross-process commit lock: history index + project JSON commit as one transaction."""

from __future__ import annotations

import contextlib
import multiprocessing as mp
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from filelock import FileLock, Timeout
from filelock._native import _windows

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import ReviewMixVersion, load_project
from podcast_mcp.project.history import HistoryManager
from podcast_mcp.project.store import ProjectStore
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import review_versions
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.document import CommentService
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.service import (
    document_db_path,
    document_server_seq,
    notify_document_changed,
)
from podcast_mcp.services.session_sync import sync_db_path
from podcast_mcp.services.session_sync.log import SyncStore
from podcast_mcp.util import host_platform, project_state
from podcast_mcp.util.file_locks import file_lock_holder_pid
from podcast_mcp.util.project_state import (
    LOCK_BUSY_MESSAGE,
    PROJECT_BUSY_CODE,
    LockContention,
    ProjectBusyError,
    RenderBusyError,
    busy_message,
    project_commit_lock,
    project_commit_lock_path,
)
from podcast_mcp.util.tool_refusal import guest_failure_detail, tool_refusal
from process_helpers import observe_failed_commit_lock_attempt, reap
from review_platform import requires_safe_failed_cleanup
from review_platform import (
    unmarked_tests_run_as_unsupported_platform as unmarked_tests_run_as_unsupported_platform,
)

_CTX = mp.get_context("spawn")


def _hold_lock(path: str, ready, release) -> None:
    with FileLock(path):
        ready.set()
        release.wait(20)


def _hold_lock_with_delayed_windows_cleanup(path, held, unlock, unlocked, delete, result):
    remove = _windows.unlink_without_oplock_wait

    def delayed_remove(name):
        unlocked.set()
        if not delete.wait(20):
            raise TimeoutError("parent did not release delayed lock cleanup")
        try:
            remove(name)
        except OSError as exc:
            result.put(f"refused WinError {exc.winerror}")
            raise
        result.put("removed")

    with patch.object(_windows, "unlink_without_oplock_wait", delayed_remove):
        with FileLock(path, timeout=0):
            held.set()
            if not unlock.wait(20):
                raise TimeoutError("parent did not release initial writer")


def _write_loaded_project(path, loaded, write):
    workspace = ProjectWorkspace.open(Path(path))
    loaded.set()
    if not write.wait(20):
        raise TimeoutError("parent did not release stale writer")
    workspace.mutate("before", "after", lambda project: setattr(project, "name", "Stale writer"))


def _fake_mp3(self, wav, mp3, *, bitrate_kbps):
    mp3.write_bytes(b"encoded")


def _child_failed_publish(project_path, publishing, may_clean, cleaned) -> None:
    import podcast_mcp.services.collaboration.review as review_service

    review_versions.FFmpegEngine.export_mp3 = _fake_mp3

    def fail_commit(self, project):
        publishing.set()
        raise RuntimeError("commit failed")

    real_clean = review_service.clean_created_version

    def slow_clean(*args, **kwargs):
        may_clean.wait(20)
        real_clean(*args, **kwargs)
        cleaned.set()

    ProjectStore.commit = fail_commit
    review_service.clean_created_version = slow_clean
    with contextlib.suppress(RuntimeError):
        ReviewService(ProjectWorkspace.open(project_path)).publish(label="doomed")


def _child_goto(project_path, index, blocked, result) -> None:
    """Adopt the failing publication's uncommitted index, then jump to its last entry."""
    ws = ProjectWorkspace.open(Path(project_path))
    try:
        with observe_failed_commit_lock_attempt(ws.project, blocked):
            ws.goto(index)
        result.put("ok")
    except Exception as exc:
        result.put(type(exc).__name__)


def test_lock_is_reentrant_and_shared_per_workspace(minimal_project):
    project = load_project(minimal_project)
    with project_commit_lock(project), project_commit_lock(load_project(minimal_project)):
        assert project_commit_lock_path(project).is_file()
    assert project_commit_lock_path(project).parent.name == "artifacts"
    assert "history" not in project_commit_lock_path(project).parts


@pytest.fixture
def owned_episode_rename(minimal_project, tmp_path):
    kernel = host_platform.syscall_kernel()
    if kernel not in ("nt", "linux", "darwin"):
        pytest.skip("requires a native Windows or POSIX rename")
    if proof_root := os.environ.get("SHARECUT_PROOF_ROOT"):
        assert tmp_path.resolve().is_relative_to(Path(proof_root).resolve())
    source = minimal_project.resolve()
    destination = tmp_path / "elsewhere"
    destination.mkdir()
    assert source.parent.stat().st_dev == destination.stat().st_dev
    return kernel, source, destination


@pytest.mark.parametrize("opened", ["none", "commit", "render", "sqlite"])
def test_native_directory_rename_with_one_episode_handle(owned_episode_rename, opened, capsys):
    kernel, source, destination = owned_episode_rename
    target = destination / source.parent.name
    project = load_project(source)
    with contextlib.ExitStack() as handles:
        if opened == "commit":
            handles.enter_context(project_commit_lock(project))
        elif opened == "render":
            handles.enter_context(project_state.render_lock(project))
        elif opened == "sqlite":
            store = SyncStore(sync_db_path(project), enforce_command_ids=True)
            handles.callback(store.close)
        if kernel == "nt" and opened != "none":
            with pytest.raises(PermissionError) as refused:
                source.parent.rename(target)
            assert source.is_file()
            assert not target.exists()
            result = f"refused winerror={refused.value.winerror}"
        else:
            source.parent.rename(target)
            assert not source.parent.exists()
            result = "renamed"

    if kernel == "nt" and opened != "none":
        source.parent.rename(target)
    assert (target / source.name).is_file()
    with capsys.disabled():
        print(f"Episode rename with handle={opened}: {result}, succeeds after release")


_PROBE_FILE_LOCK = """
import sys
from filelock import FileLock, Timeout

try:
    with FileLock(sys.argv[1], timeout=0):
        print("acquired")
except Timeout:
    print("busy")
"""


def _probe_file_lock(path: Path) -> str:
    return subprocess.run(
        [sys.executable, "-c", _PROBE_FILE_LOCK, str(path)],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    ).stdout.strip()


@pytest.mark.parametrize("kind", ["commit", "render"])
def test_native_directory_rename_with_an_exterior_lock_alias(owned_episode_rename, kind, capsys):
    kernel, source, destination = owned_episode_rename
    project = load_project(source)
    lock_path = (
        project_commit_lock_path(project)
        if kind == "commit"
        else project_state.render_lock_path(project)
    )
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.touch()
    exterior = destination / f"exterior-{kind}.lock"
    os.link(lock_path, exterior)
    assert lock_path.samefile(exterior)

    target = destination / source.parent.name
    moved_lock = target / lock_path.relative_to(source.parent)
    original = source.read_bytes()
    with FileLock(exterior, timeout=0):
        assert _probe_file_lock(lock_path) == "busy"
        try:
            source.parent.rename(target)
        except PermissionError as refused:
            assert kernel == "nt"
            assert source.read_bytes() == original
            assert not target.exists()
            assert _probe_file_lock(lock_path) == "busy"
            outcome = f"refused winerror={refused.winerror} while old alias remained busy"
        else:
            assert not source.parent.exists()
            assert moved_lock.samefile(exterior)
            assert _probe_file_lock(moved_lock) == "busy"
            outcome = "renamed while old and destination aliases excluded independent contenders"

    if not target.exists():
        source.parent.rename(target)
    assert (target / source.name).read_bytes() == original
    assert _probe_file_lock(moved_lock) == "acquired"
    with capsys.disabled():
        print(f"Episode rename with exterior {kind} lock: {outcome}")


def test_native_legacy_cleanup_while_exterior_alias_is_locked(owned_episode_rename, capsys):
    kernel, source, destination = owned_episode_rename
    if kernel != "nt":
        pytest.skip("native Windows FileLock releases its original pathname")
    lock_path = project_commit_lock_path(load_project(source))
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.touch()
    exterior = destination / "exterior.lock"
    os.link(lock_path, exterior)
    held, unlock, unlocked, delete = (_CTX.Event() for _ in range(4))
    result = _CTX.Queue()
    process = _CTX.Process(
        target=_hold_lock_with_delayed_windows_cleanup,
        args=(str(lock_path), held, unlock, unlocked, delete, result),
    )
    process.start()
    try:
        assert held.wait(15)
        assert _probe_file_lock(exterior) == "busy"
        unlock.set()
        assert unlocked.wait(15)
        with FileLock(exterior, timeout=0):
            assert lock_path.samefile(exterior)
            delete.set()
            cleanup = result.get(timeout=15)
            contender = _probe_file_lock(lock_path)
            if cleanup == "removed":
                assert contender == "acquired"
            else:
                assert cleanup.startswith("refused")
                assert lock_path.samefile(exterior)
                assert contender == "busy"
            with capsys.disabled():
                print(
                    f"Exterior lock with delayed legacy cleanup: {cleanup}; contender {contender}"
                )
    finally:
        unlock.set()
        delete.set()
        assert reap(process, 10)
        assert process.exitcode == 0
        result.close()


def test_native_exterior_alias_does_not_fence_a_loaded_old_path_writer(
    owned_episode_rename, capsys
):
    _, source, destination = owned_episode_rename
    lock_path = project_commit_lock_path(load_project(source))
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.touch()
    exterior = destination / "exterior.lock"
    os.link(lock_path, exterior)
    target = destination / source.parent.name
    moved = target / source.name
    moved_lock = target / lock_path.relative_to(source.parent)
    original = source.read_bytes()
    loaded, write = _CTX.Event(), _CTX.Event()
    process = _CTX.Process(target=_write_loaded_project, args=(str(source), loaded, write))
    process.start()
    try:
        assert loaded.wait(15)
        with FileLock(exterior, timeout=0):
            source.parent.rename(target)
            assert not source.parent.exists()
            assert _probe_file_lock(moved_lock) == "busy"
            write.set()
            assert reap(process, 15)
            assert process.exitcode == 0
            assert load_project(source).name == "Stale writer"
            assert moved.read_bytes() == original
            assert _probe_file_lock(moved_lock) == "busy"
    finally:
        if process.is_alive():
            process.terminate()
        assert reap(process, 10)
    with capsys.disabled():
        print("Exterior lock did not fence a writer loaded before rename at the old path")


@pytest.mark.parametrize("host_connected", [False, True], ids=["idle", "own-host-socket"])
def test_native_api_moves_a_whole_episode(owned_episode_rename, host_connected):
    _, source, destination = owned_episode_rename
    target = destination / source.parent.name / source.name
    project_data = source.read_bytes()
    media = Path("raw") / "host.wav"
    media_data = (source.parent / media).read_bytes()
    app = create_app(served_project=source)
    body = {"path": str(source), "dest_parent": str(destination)}

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        socket_context = contextlib.nullcontext()
        if host_connected:
            body["client_id"] = "tab-a"
            query = urlencode(
                {"path": str(source), "client_id": "tab-a", "document_client_id": "document-a"}
            )
            socket_context = client.websocket_connect(f"/api/host/ws?{query}")
        with socket_context as socket:
            if socket is not None:
                assert socket.receive_json()["plane"] == "session"
                assert socket.receive_json()["plane"] == "document"
            response = client.post("/api/project/move", json=body)
            if response.status_code != 200:
                assert source.read_bytes() == project_data
                assert (source.parent / media).read_bytes() == media_data
                assert not list(destination.iterdir())
                assert app.state.served_project == source
            assert response.status_code == 200, (
                response.headers.get("x-sharecut-error-code"),
                response.text,
            )
            assert response.json() == {
                "project_path": str(target),
                "previous_path": str(source),
            }
            assert not source.parent.exists()
            assert target.read_bytes() == project_data
            assert (target.parent / media).read_bytes() == media_data
            assert ProjectWorkspace.open(target, adopt=False).path == target
            assert app.state.served_project == target


def test_commit_lock_acquire_timeout_raises_project_busy_error(minimal_project, monkeypatch):
    """Only the acquire is rewrapped (#488): a busy lock raises ``ProjectBusyError``."""
    project = load_project(minimal_project)
    lock_path = project_commit_lock_path(project)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    ready, release = _CTX.Event(), _CTX.Event()
    proc = _CTX.Process(target=_hold_lock, args=(str(lock_path), ready, release))
    proc.start()
    assert ready.wait(30)
    monkeypatch.setattr(project_state, "PROJECT_COMMIT_LOCK_TIMEOUT_SEC", 0.3)
    try:
        with pytest.raises(ProjectBusyError) as excinfo:
            with project_commit_lock(project):
                pass
    finally:
        release.set()
        reap(proc, 30)
    assert str(lock_path) not in str(excinfo.value)
    contention = excinfo.value.contention
    assert contention is not None
    assert contention.waited_seconds >= 0
    if sys.platform == "linux":
        assert contention.holder_pid == proc.pid
        assert file_lock_holder_pid(lock_path) is None


def test_commit_lock_does_not_rewrap_a_timeout_raised_in_the_held_body(minimal_project):
    """A ``Timeout`` raised once the lock is held (e.g. a nested lock) is not rewrapped."""
    project = load_project(minimal_project)
    inner = Timeout(str(project_commit_lock_path(project).with_name("other.lock")))
    with pytest.raises(Timeout) as excinfo:
        with project_commit_lock(project):
            raise inner
    assert excinfo.value is inner
    assert type(excinfo.value) is Timeout


def test_busy_message_never_leaks_the_lock_path():
    secret_path = "/workspace/artifacts/episode.sharecut.lock"
    assert secret_path not in busy_message(ProjectBusyError(secret_path))
    assert secret_path not in busy_message(RenderBusyError(secret_path))
    generic = busy_message(Timeout(secret_path))
    assert secret_path not in generic
    assert generic == LOCK_BUSY_MESSAGE


def test_busy_message_distinguishes_project_and_render_busy():
    assert busy_message(ProjectBusyError("x")) != busy_message(RenderBusyError("x"))
    assert "render" in busy_message(RenderBusyError("x"))


def _child_cli_undo(project_path: str, out_queue) -> None:
    from typer.testing import CliRunner

    from podcast_mcp.cli.main import app
    from podcast_mcp.util import project_state as ps

    ps.PROJECT_COMMIT_LOCK_TIMEOUT_SEC = 0.3
    result = CliRunner().invoke(app, ["undo", "--project", project_path])
    out_queue.put((result.exit_code, result.output))


def test_cli_undo_reports_busy_project_across_real_processes(minimal_project):
    """A real, separate CLI process reports the busy lock cleanly, not a traceback (#488)."""
    project = load_project(minimal_project)
    lock_path = project_commit_lock_path(project)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    ready, release = _CTX.Event(), _CTX.Event()
    holder = _CTX.Process(target=_hold_lock, args=(str(lock_path), ready, release))
    holder.start()
    out_queue = _CTX.Queue()
    try:
        assert ready.wait(30)
        child = _CTX.Process(target=_child_cli_undo, args=(str(minimal_project), out_queue))
        child.start()
        exit_code, output = out_queue.get(timeout=30)
        reap(child, 30)
    finally:
        release.set()
        reap(holder, 30)
    assert exit_code == 1
    assert "busy" in output.lower()


def test_unmarked_tests_run_with_publication_support_forced_off():
    """The autouse fixture imported from review_platform applies in this module too."""
    assert review_versions._SAFE_STALE_CLEANUP_SUPPORTED is False
    assert review_versions._SAFE_FAILED_CLEANUP_SUPPORTED is False


def test_commit_waits_for_lock_held_by_another_process(minimal_project, monkeypatch):
    project = load_project(minimal_project)
    lock_path = project_commit_lock_path(project)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    ready, release = _CTX.Event(), _CTX.Event()
    proc = _CTX.Process(target=_hold_lock, args=(str(lock_path), ready, release))
    proc.start()
    assert ready.wait(30)
    monkeypatch.setattr(project_state, "PROJECT_COMMIT_LOCK_TIMEOUT_SEC", 0.3)
    try:
        with pytest.raises(Timeout):
            ProjectStore(minimal_project).commit(project)
    finally:
        release.set()
        reap(proc, 30)
    ProjectStore(minimal_project).commit(project)


@requires_safe_failed_cleanup
def test_publication_encodes_while_another_process_holds_lock(
    minimal_project, sample_wav, monkeypatch
):
    project = load_project(minimal_project)
    art = Path(project.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    ready, release = _CTX.Event(), _CTX.Event()
    proc = _CTX.Process(
        target=_hold_lock, args=(str(project_commit_lock_path(project)), ready, release)
    )
    proc.start()
    assert ready.wait(30)
    monkeypatch.setattr(project_state, "PROJECT_COMMIT_LOCK_TIMEOUT_SEC", 0.3)
    encoded: list[str] = []
    hashed: list[str] = []
    original_hash = review_versions._hash_stage_wav

    def spy_hash(stage, identity):
        hashed.append(stage.name)
        return original_hash(stage, identity)

    def spy(self, wav, mp3, *, bitrate_kbps):
        encoded.append(mp3.name)
        _fake_mp3(self, wav, mp3, bitrate_kbps=bitrate_kbps)

    monkeypatch.setattr(review_versions.FFmpegEngine, "export_mp3", spy)
    monkeypatch.setattr(review_versions, "_hash_stage_wav", spy_hash)
    try:
        with pytest.raises(Timeout):
            ReviewService(ProjectWorkspace.open(minimal_project)).publish(label="x")
    finally:
        release.set()
        reap(proc, 30)
    assert encoded == ["mix.mp3"]
    assert len(hashed) == 1
    review_root = art / "review"
    assert not review_root.exists() or not any(review_root.iterdir())
    assert load_project(minimal_project).review.versions == []


@requires_safe_failed_cleanup
def test_failed_publication_cleanup_is_not_raced_by_history_goto(minimal_project, sample_wav):
    project = load_project(minimal_project)
    art = Path(project.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    original = review_versions.FFmpegEngine.export_mp3
    review_versions.FFmpegEngine.export_mp3 = _fake_mp3
    try:
        ReviewService(ProjectWorkspace.open(minimal_project)).publish(label="kept")
    finally:
        review_versions.FFmpegEngine.export_mp3 = original
    persisted = load_project(minimal_project)
    kept_ids = [v.id for v in persisted.review.versions]
    doomed_index = len(HistoryManager(ProjectStore(minimal_project)).list_entries(persisted))

    publishing, may_clean, cleaned = _CTX.Event(), _CTX.Event(), _CTX.Event()
    a = _CTX.Process(
        target=_child_failed_publish, args=(minimal_project, publishing, may_clean, cleaned)
    )
    blocked, result = _CTX.Event(), _CTX.Queue()
    b = _CTX.Process(target=_child_goto, args=(minimal_project, doomed_index, blocked, result))
    try:
        a.start()
        assert publishing.wait(60)
        b.start()
        assert blocked.wait(60), "goto never made a busy project-lock attempt"
        may_clean.set()
        assert cleaned.wait(60)
    finally:
        may_clean.set()
        if a.pid is not None:
            reap(a, 60)
        if b.pid is not None:
            reap(b, 60)
    assert result.get(timeout=10) != "ok"

    persisted = load_project(minimal_project)
    assert [v.id for v in persisted.review.versions] == kept_ids
    for ver in persisted.review.versions:
        assert (Path(persisted.workspace_dir) / ver.audio_relpath).is_file()
    review_root = art / "review"
    assert sorted(p.name for p in review_root.iterdir()) == sorted(kept_ids)


def _child_add_comment(path, body) -> None:
    CommentService(ProjectWorkspace.open(path)).add(body=body, author="child", timeline_start=1.0)


def _child_notify(path) -> None:
    notify_document_changed(path)


def _child_submit_comments(path, client_id, start, count, reports) -> None:
    began = submit_began = time.monotonic()
    seq = 0
    try:
        svc = DocumentSyncService.open(path)
        start.wait(60)
        for seq in range(1, count + 1):
            submit_began = time.monotonic()
            reports.put(f"{client_id} submitting {seq} at +{submit_began - began:.1f}s")
            svc.submit(
                DocumentCommand(
                    type="AddComment",
                    payload={
                        "body": f"{client_id}-{seq}",
                        "author": client_id,
                        "timeline_start": 1.0,
                    },
                    client_id=client_id,
                    role="viewer",
                    client_seq=seq,
                )
            )
    except BaseException as exc:
        reports.put(_failure_report(client_id, seq, exc, time.monotonic() - submit_began))
        raise


def _failure_report(client_id, seq, exc, submit_sec) -> str:
    """Why a submit failed. The seconds it ran before failing tell a 30 s lock timeout
    (contention) from a fail-fast near zero (a broken re-entrant acquire); a bare
    ``filelock.Timeout`` has no ``contention``, and its ``holder_pid`` is None off Linux."""
    return (
        f"{client_id} submit {seq} FAILED after {submit_sec:.1f}s "
        f"pid={os.getpid()} thread={threading.get_ident()} {type(exc).__name__} "
        f"contention={getattr(exc, 'contention', None)}\n"
        + "".join(traceback.format_exception(exc))
    )


def _join_with_reports(children, reports, timeout):
    """Join ``children`` while draining ``reports`` (a full pipe would stall a child), then
    return ``(all exited on their own, report lines)``."""
    lines: list[str] = []
    deadline = time.monotonic() + timeout

    def drain(wait: float) -> None:
        while True:
            try:
                lines.append(reports.get(timeout=wait))
            except queue.Empty:
                return

    while any(c.is_alive() for c in children) and time.monotonic() < deadline:
        drain(0.5)
    exited = [reap(child, 0) for child in children]
    drain(1)
    return all(exited), lines


def test_mutate_takes_the_lock_before_running_the_mutation(minimal_project, monkeypatch):
    project = load_project(minimal_project)
    lock_path = project_commit_lock_path(project)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    ws = ProjectWorkspace.open(minimal_project)
    monkeypatch.setattr(project_state, "PROJECT_COMMIT_LOCK_TIMEOUT_SEC", 0.3)
    ready, release = _CTX.Event(), _CTX.Event()
    holder = _CTX.Process(target=_hold_lock, args=(str(lock_path), ready, release))
    holder.start()
    try:
        assert ready.wait(60)
        called: list[int] = []
        with pytest.raises(Timeout):
            ws.mutate("b", "a", lambda _p: called.append(1))
        assert called == []
    finally:
        release.set()
        reap(holder, 60)
    assert load_project(minimal_project).comments == []


def test_document_submit_waits_for_another_process_holding_the_commit_lock(
    minimal_project, monkeypatch
):
    project = load_project(minimal_project)
    lock_path = project_commit_lock_path(project)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    svc = DocumentSyncService.open(minimal_project)
    cmd = DocumentCommand(
        type="AddComment",
        payload={"body": "wait", "author": "v", "timeline_start": 1.0},
        client_id="v",
        role="viewer",
        client_seq=1,
    )
    monkeypatch.setattr(project_state, "PROJECT_COMMIT_LOCK_TIMEOUT_SEC", 0.3)
    ready, release = _CTX.Event(), _CTX.Event()
    holder = _CTX.Process(target=_hold_lock, args=(str(lock_path), ready, release))
    holder.start()
    try:
        assert ready.wait(60)
        with pytest.raises(Timeout):
            svc.submit(cmd)
    finally:
        release.set()
        reap(holder, 60)
    assert load_project(minimal_project).comments == []
    assert svc.store.commands_after(0) == []
    assert svc.submit(cmd)["ok"]
    assert [c.body for c in load_project(minimal_project).comments] == ["wait"]


def test_guest_project_reads_saved_history_during_another_process_commit(
    minimal_project, sample_wav, monkeypatch
):
    ws = ProjectWorkspace.open(minimal_project)
    lock_path = project_commit_lock_path(ws.project)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    version = ReviewMixVersion(
        id="guest-view",
        label="Guest view",
        created_at="2026-01-01T00:00:00Z",
        audio_relpath="artifacts/review.wav",
    )
    (ws.project.workspace_path() / version.audio_relpath).write_bytes(sample_wav.read_bytes())
    with ws.transaction() as project:
        project.review.versions.append(version)
        project.review.active_version_id = version.id
        ws.history().record(project, "start")
        ws.save()
    token = ShareService(ws).create(review_version_id=version.id, capabilities=["play", "view"])[
        "token"
    ]
    head = ws.project.history.head_id()
    monkeypatch.setattr(project_state, "PROJECT_COMMIT_LOCK_TIMEOUT_SEC", 0.3)
    ready, release = _CTX.Event(), _CTX.Event()
    holder = _CTX.Process(target=_hold_lock, args=(str(lock_path), ready, release))
    holder.start()
    try:
        assert ready.wait(30)
        response = TestClient(create_app()).get(f"/api/review/{token}/daw/project")
        assert response.status_code == 200
        history = response.json()["history"]
        assert history["head_id"] == head
        assert not history["can_undo"] and not history["can_redo"]
    finally:
        release.set()
        reap(holder, 30)


def test_stale_workspace_keeps_a_commit_from_another_process(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    child = _CTX.Process(target=_child_add_comment, args=(str(minimal_project), "theirs"))
    child.start()
    assert reap(child, 60), "the child hung and was killed"
    assert child.exitcode == 0
    CommentService(ws).add(body="ours", author="me", timeline_start=1.0)
    assert {c.body for c in load_project(minimal_project).comments} == {"theirs", "ours"}


def test_document_commands_from_two_processes_keep_every_edit(minimal_project):
    start, reports = _CTX.Event(), _CTX.Queue()
    children = [
        _CTX.Process(
            target=_child_submit_comments, args=(str(minimal_project), cid, start, 5, reports)
        )
        for cid in ("a", "b")
    ]
    for child in children:
        child.start()
    start.set()
    exited, lines = _join_with_reports(children, reports, 120)
    detail = "\n".join(lines)
    assert exited, f"a submitting child hung and was killed\n{detail}"
    assert [child.exitcode for child in children] == [0, 0], detail
    project = load_project(minimal_project)
    bodies = {c.body for c in project.comments}
    assert len(project.comments) == 10
    store = SyncStore(document_db_path(project))
    try:
        rows = store.commands_after(0)
    finally:
        store.close()
    assert len(rows) == 10
    seqs = [r["server_seq"] for r in rows]
    assert seqs == sorted(set(seqs))
    assert {r["payload"]["body"] for r in rows} == bodies


def _child_submit_one(path, body, start, results) -> None:
    svc = DocumentSyncService.open(path)
    start.wait(60)
    try:
        svc.submit(
            DocumentCommand(
                type="AddComment",
                payload={"body": body, "author": "x", "timeline_start": 1.0},
                client_id="shared",
                role="viewer",
                client_seq=1,
            )
        )
        results.put("ok")
    except Exception as exc:
        results.put(type(exc).__name__)


def test_same_sequence_race_across_processes_journals_only_the_applied_edit(minimal_project):
    start, results = _CTX.Event(), _CTX.Queue()
    children = [
        _CTX.Process(target=_child_submit_one, args=(str(minimal_project), body, start, results))
        for body in ("left", "right")
    ]
    for child in children:
        child.start()
    start.set()
    for child in children:
        reap(child, 120)
    outcomes = sorted(results.get(timeout=10) for _ in children)
    assert outcomes == ["DocumentSequenceConflictError", "ok"]
    project = load_project(minimal_project)
    assert len(project.comments) == 1
    store = SyncStore(document_db_path(project))
    try:
        rows = store.commands_after(0)
    finally:
        store.close()
    assert len(rows) == 1
    assert rows[0]["payload"]["body"] == project.comments[0].body


def test_external_mutate_from_another_process_advances_meta_server_seq(minimal_project):
    from podcast_mcp.gui import poll_meta

    p = Path(minimal_project)
    DocumentSyncService.open(p).document_snapshot(projection="comments")
    assert document_server_seq(p) == 0

    child = _CTX.Process(target=_child_notify, args=(str(p),))
    child.start()
    assert reap(child, 120)
    assert child.exitcode == 0

    assert document_server_seq(p) == 1
    assert poll_meta.project_meta(p)["server_seq"] == 1

    project = load_project(p)
    store = SyncStore(document_db_path(project))
    try:
        rows = store.commands_after(0)
    finally:
        store.close()
    assert len(rows) == 1
    assert rows[0]["type"] == "ExternalMutate"


@pytest.mark.parametrize("error", [ProjectBusyError, RenderBusyError])
def test_contention_diagnostics_stay_out_of_shared_and_guest_refusals(error):
    fixed = error("/private/host/episode.sharecut.lock")
    observed = error("/private/host/episode.sharecut.lock", contention=LockContention(30.25, 4242))
    assert str(observed) == str(fixed)
    assert busy_message(observed) == busy_message(fixed)
    for for_guest in (False, True):
        refusal = tool_refusal(observed, for_guest=for_guest)
        assert refusal == tool_refusal(fixed, for_guest=for_guest)
        assert refusal is not None
        assert refusal.code == PROJECT_BUSY_CODE
        for private_detail in ("4242", "30.25", "/private/host"):
            assert private_detail not in refusal.message
    assert guest_failure_detail(observed) == guest_failure_detail(fixed)


@pytest.mark.parametrize("timeout_seconds, waited_seconds", [(30.0, 3.0), (0.3, 0.297)])
def test_commit_contention_measures_only_file_lock_wait(
    minimal_project, monkeypatch, timeout_seconds, waited_seconds
):
    project = load_project(minimal_project)
    clock = [-20.0]

    @contextlib.contextmanager
    def state_lock(_project):
        clock[0] += 20
        yield

    def acquire(*, timeout):
        assert timeout == timeout_seconds
        clock[0] += waited_seconds
        raise Timeout("busy.lock")

    def observe(_path):
        clock[0] += 10
        return 4242

    monkeypatch.setattr(project_state, "PROJECT_COMMIT_LOCK_TIMEOUT_SEC", timeout_seconds)
    monkeypatch.setattr(project_state, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(project_state, "project_state_lock", state_lock)
    monkeypatch.setattr(
        project_state, "shared_file_lock", lambda _path: SimpleNamespace(acquire=acquire)
    )
    monkeypatch.setattr(project_state, "file_lock_holder_pid", observe)
    with pytest.raises(ProjectBusyError) as info:
        with project_commit_lock(project):
            pytest.fail("contended body ran")
    assert info.value.contention == LockContention(waited_seconds=waited_seconds, holder_pid=4242)
