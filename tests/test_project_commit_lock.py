"""Cross-process commit lock: history index + project JSON commit as one transaction."""

from __future__ import annotations

import asyncio
import contextlib
import multiprocessing as mp
import os
import queue
import shutil
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from filelock import FileLock, Timeout
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.gui.routes import handoff
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.tools.episode import episode_create
from podcast_mcp.models import (
    MediaAsset,
    ReviewMixVersion,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.project.history import HistoryManager
from podcast_mcp.project.io import RETIRED_PROJECT_FILENAME
from podcast_mcp.project.store import ProjectStore, WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace, get_quiescence_coordinator
from podcast_mcp.services.app.move_project import MoveRefused
from podcast_mcp.services.collaboration import review_versions
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.document import (
    CommentService,
    cross_process_bridge,
    queue_room_tone_pools,
)
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.service import (
    document_db_path,
    document_server_seq,
    notify_document_changed,
)
from podcast_mcp.services.record.service import (
    RecordSessionService,
    reset_record_runtime_for_tests,
)
from podcast_mcp.services.session_sync import (
    SessionSyncService,
    cached_sync_store_if_exists,
    sync_db_path,
)
from podcast_mcp.services.session_sync.log import SyncStore
from podcast_mcp.util import host_platform, project_state, workspace_admission
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.file_locks import file_lock_holder_pid
from podcast_mcp.util.progress import CancelledProgress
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
from podcast_mcp.util.workspace_admission import WorkspaceBusyError, exclusive_relocation, operation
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


def _operate_on_open_workspace(path: str, operation: str, ready, proceed, result) -> None:
    workspace = ProjectWorkspace.open(path, adopt=False)
    ready.set()
    if not proceed.wait(20):
        raise TimeoutError("parent did not release the workspace operation")
    try:
        if operation == "save":
            workspace.project.name = "Stale writer"
            workspace.save()
        elif operation == "transaction":
            workspace.mutate(
                "before", "after", lambda project: setattr(project, "name", "Stale writer")
            )
        elif operation == "render":
            with project_state.render_lock(workspace.project):
                pass
        elif operation == "session":
            SessionSyncService(workspace.project).claim_client("stale-client")
        elif operation == "document":
            DocumentSyncService(workspace).submit(
                DocumentCommand(
                    type="AddComment",
                    payload={"body": "Stale writer", "author": "stale", "timeline_start": 1.0},
                    client_id="stale-client",
                    role="viewer",
                    client_seq=1,
                )
            )
        else:
            raise AssertionError(operation)
    except (CodedError, FileNotFoundError) as exc:
        result.put(f"refused:{getattr(exc, 'code', type(exc).__name__)}")
    else:
        result.put("entered")


def _workspace_contents(folder: Path) -> dict[str, bytes | None]:
    return {
        str(path.relative_to(folder)): path.read_bytes() if path.is_file() else None
        for path in folder.rglob("*")
    }


@pytest.mark.parametrize("operation", ["save", "transaction", "render", "session", "document"])
@pytest.mark.parametrize("location", ["absent", "reused", "recreated"])
def test_loaded_workspace_refuses_stale_location(minimal_project, operation, location):
    if host_platform.syscall_kernel() not in ("nt", "linux", "darwin"):
        pytest.skip("requires a native filesystem with independent project writers")
    source = minimal_project.resolve()
    if proof_root := os.environ.get("SHARECUT_PROOF_ROOT"):
        assert source.is_relative_to(Path(proof_root).resolve())
    original_folder = source.parent
    relocated = original_folder.with_name("relocated")
    original_contents = _workspace_contents(original_folder)
    ready, proceed = _CTX.Event(), _CTX.Event()
    result = _CTX.Queue()
    child = _CTX.Process(
        target=_operate_on_open_workspace,
        args=(str(source), operation, ready, proceed, result),
    )
    child.start()
    try:
        assert ready.wait(20)
        if location == "recreated":
            folder_before = original_folder.stat()
            ProjectWorkspace.create(original_folder, "Different episode")
            assert os.path.samestat(folder_before, original_folder.stat())
        else:
            original_folder.rename(relocated)
            assert not original_folder.exists()
            if location == "reused":
                ProjectWorkspace.create(original_folder, "Different episode")
        prior_contents = _workspace_contents(original_folder)
        proceed.set()
        entered = result.get(timeout=20)
        assert reap(child, 15)
        assert child.exitcode == 0
        if location != "recreated":
            assert _workspace_contents(relocated) == original_contents
        assert entered == "refused:project_not_found"
        assert original_folder.exists() is (location != "absent")
        assert _workspace_contents(original_folder) == prior_contents
    finally:
        proceed.set()
        assert reap(child, 15)
        result.close()


def test_loaded_workspace_refuses_recycled_directory_inode(minimal_project, tmp_path):
    if host_platform.syscall_kernel() != "linux":
        pytest.skip("exercise the Linux allocator and statx birth time")
    source = tmp_path / "recycled" / minimal_project.name
    saved = minimal_project.read_bytes()
    previous = None
    for _ in range(64):
        source.parent.mkdir()
        source.write_bytes(saved)
        info = source.parent.stat()
        if previous is not None and os.path.samestat(info, previous[0]):
            loaded = previous[1]
            break
        previous = info, ProjectWorkspace.open(source, adopt=False)
        shutil.rmtree(source.parent)
    else:
        pytest.skip("the test filesystem did not recycle a directory inode")
    with pytest.raises(FileNotFoundError):
        loaded.reload()
    assert source.read_bytes() == saved


def test_portable_copy_checks_loaded_source_without_rebinding(minimal_project, tmp_path):
    loaded = load_project(minimal_project)
    source_ref = loaded.workspace_ref
    copy = tmp_path / "portable" / minimal_project.name
    save_project(loaded, copy)
    assert load_project(copy).name == loaded.name
    assert loaded.workspace_ref == source_ref

    minimal_project.parent.rename(tmp_path / "relocated source")
    refused = tmp_path / "refused" / minimal_project.name
    with pytest.raises(FileNotFoundError):
        save_project(loaded, refused)
    assert not refused.parent.exists()
    assert load_project(copy).name == loaded.name


def _hold_workspace_render(path: str, ready, release) -> None:
    workspace = ProjectWorkspace.open(path, adopt=False)
    with project_state.render_lock(workspace.project):
        ready.set()
        if not release.wait(20):
            raise TimeoutError("parent did not release the render")


def _drain_workspace(source_ref, destination, waiting, owned, release) -> None:
    waiting.set()
    with exclusive_relocation(source_ref, destination):
        owned.set()
        if not release.wait(20):
            raise TimeoutError("parent did not release the exclusive ownership")


def test_exclusive_admission_drains_process_and_closes_both_paths(minimal_project, tmp_path):
    source = ProjectWorkspace.open(minimal_project, adopt=False)
    source_ref = source.project.workspace_ref
    assert source_ref is not None
    destination = tmp_path / "new location"
    unrelated = ProjectWorkspace.create(tmp_path / "unrelated", "Unrelated project")
    rendering, finish_render, waiting, owned, release = (_CTX.Event() for _ in range(5))
    renderer = _CTX.Process(
        target=_hold_workspace_render, args=(str(minimal_project), rendering, finish_render)
    )
    drainer = _CTX.Process(
        target=_drain_workspace, args=(source_ref, destination, waiting, owned, release)
    )
    renderer.start()
    try:
        assert rendering.wait(20)
        drainer.start()
        assert waiting.wait(20)
        assert not owned.is_set()
        # Wait for the drainer to close admission while the existing render remains active.
        deadline = time.monotonic() + 10

        def destination_or_source_closed(location):
            try:
                with operation(location, timeout=0.02):
                    return False
            except WorkspaceBusyError:
                return True
            except FileNotFoundError:
                return False  # The unreserved destination only refuses after checking admission.

        while not (
            destination_or_source_closed(source_ref) and destination_or_source_closed(destination)
        ):
            assert time.monotonic() < deadline
        unrelated_ref = unrelated.project.workspace_ref
        assert unrelated_ref is not None
        with operation(unrelated_ref, timeout=0.02):
            assert not owned.is_set()
        finish_render.set()
        assert owned.wait(15)
        release.set()
        assert reap(renderer, 15)
        assert reap(drainer, 15)
        assert renderer.exitcode == drainer.exitcode == 0
        with operation(source_ref, timeout=0.02):
            assert not destination.exists()
    finally:
        finish_render.set()
        release.set()
        assert reap(renderer, 15)
        if drainer.pid is not None:
            assert reap(drainer, 15)


def test_exclusive_cancel_reopens_both_paths(minimal_project, tmp_path):
    source = ProjectWorkspace.open(minimal_project, adopt=False)
    target = ProjectWorkspace.create(tmp_path / "other project", "Other project")
    source_ref, target_ref = source.project.workspace_ref, target.project.workspace_ref
    assert source_ref is not None and target_ref is not None
    rendering, finish_render = _CTX.Event(), _CTX.Event()
    renderer = _CTX.Process(
        target=_hold_workspace_render, args=(str(minimal_project), rendering, finish_render)
    )
    renderer.start()
    try:
        assert rendering.wait(20)
        cancel_at = time.monotonic() + 0.2
        with (
            pytest.raises(CancelledProgress),
            exclusive_relocation(
                source_ref,
                target_ref.path,
                timeout=2,
                cancel_check=lambda: time.monotonic() >= cancel_at,
            ),
        ):
            pytest.fail("exclusive relocation passed a still-admitted render")
        for ref in (source_ref, target_ref):
            with operation(ref, timeout=0.1):
                assert not finish_render.is_set()
    finally:
        finish_render.set()
        assert reap(renderer, 15)


@pytest.mark.parametrize("rollback", [False, True], ids=["complete", "rollback"])
def test_exclusive_relocation_owner_reopens_only_original_instance(
    minimal_project, tmp_path, rollback
):
    workspace = ProjectWorkspace.open(minimal_project, adopt=False)
    source_ref = workspace.project.workspace_ref
    assert source_ref is not None
    destination = tmp_path / "destination"
    with exclusive_relocation(source_ref, destination) as owner:
        source_ref.path.rename(destination)
        with pytest.raises(FileNotFoundError), owner.episode_at(source_ref.path):
            pytest.fail("owner reopened the retired location")
        with owner.episode_at(destination) as destination_ref:
            reopened = ProjectWorkspace.open(destination / minimal_project.name, adopt=False)
            assert reopened.project.workspace_ref == destination_ref
        if rollback:
            destination.rename(source_ref.path)
            with owner.episode_at(source_ref.path):
                assert (
                    ProjectWorkspace.open(minimal_project, adopt=False).project.workspace_ref
                    == source_ref
                )
    if rollback:
        with operation(source_ref):
            assert not destination.exists()
    else:
        with pytest.raises(FileNotFoundError), operation(source_ref):
            pytest.fail("the old workspace still has admission")
        resumed = ProjectWorkspace.open(destination / minimal_project.name, adopt=False)
        assert resumed.project.workspace_ref == destination_ref
        resumed.project.name = "Still writable"
        resumed.save()
        assert ProjectWorkspace.open(resumed.path, adopt=False).project.name == "Still writable"


@pytest.mark.asyncio
@pytest.mark.parametrize("inherited", [False, True], ids=["sibling", "child"])
async def test_async_task_enters_workspace_admission_independently(minimal_project, inherited):
    workspace = ProjectWorkspace.open(minimal_project, adopt=False)
    ref = workspace.project.workspace_ref
    assert ref is not None
    gate = workspace_admission._gate(workspace_admission._authority_root(), ref.path, 0)

    async def assert_not_admitted():
        with pytest.raises(WorkspaceBusyError), operation(ref, timeout=0):
            pytest.fail("a new task entered before workspace admission reopened")

    if inherited:
        with operation(ref), gate:
            with operation(ref, timeout=0):
                await asyncio.create_task(assert_not_admitted())
    else:
        entered, release = asyncio.Event(), asyncio.Event()

        async def hold_operation():
            with operation(ref):
                entered.set()
                await release.wait()

        holder = asyncio.create_task(hold_operation())
        try:
            await entered.wait()
            with gate:
                await assert_not_admitted()
        finally:
            release.set()
            await holder


@pytest.mark.asyncio
async def test_private_relocation_owner_stays_with_its_async_task(minimal_project, tmp_path):
    workspace = ProjectWorkspace.open(minimal_project, adopt=False)
    ref = workspace.project.workspace_ref
    assert ref is not None
    with exclusive_relocation(ref, tmp_path / "destination") as owner:

        async def assert_not_the_owner():
            with (
                pytest.raises(RuntimeError, match="no longer available"),
                owner.episode_at(ref.path),
            ):
                pytest.fail("a child task used private relocation ownership")

        await asyncio.create_task(assert_not_the_owner())
        with owner.episode_at(ref.path) as owner_ref:
            assert owner_ref == ref


def test_windows_authority_profile_ignores_process_environment(tmp_path, monkeypatch):
    if host_platform.syscall_kernel() != "nt":
        pytest.skip("uses the Windows account token")
    profile = workspace_admission._windows_account_dir()
    assert profile.is_absolute()
    for key in ("USERPROFILE", "HOME", "LOCALAPPDATA", "PODCAST_CONFIG_DIR"):
        monkeypatch.setenv(key, str(tmp_path / key))
    assert workspace_admission._windows_account_dir() == profile


def test_workspace_alias_and_process_death_keep_one_authority(minimal_project, tmp_path):
    source = ProjectWorkspace.open(minimal_project, adopt=False)
    source_ref = source.project.workspace_ref
    assert source_ref is not None
    if host_platform.syscall_kernel() == "nt":
        alias = minimal_project.parent.with_name(minimal_project.parent.name.swapcase())
    else:
        alias = tmp_path / "workspace-alias"
        alias.symlink_to(minimal_project.parent, target_is_directory=True)
    assert alias.samefile(minimal_project.parent)
    with operation(alias) as alias_ref:
        assert alias_ref == source_ref
    root = workspace_admission._authority_root()
    scope = workspace_admission._scope(source_ref.path)
    gate = root / f"{scope}.gate"
    lease = root / f"{scope}.lease"
    before = gate.stat(), lease.stat()
    rendering, finish_render = _CTX.Event(), _CTX.Event()
    renderer = _CTX.Process(
        target=_hold_workspace_render,
        args=(str(alias / minimal_project.name), rendering, finish_render),
    )
    renderer.start()
    try:
        assert rendering.wait(20)
        with (
            pytest.raises(WorkspaceBusyError),
            exclusive_relocation(source_ref, tmp_path / "destination", timeout=0.05),
        ):
            pytest.fail("the alias used a competing workspace authority")
        renderer.terminate()
        assert reap(renderer, 15)
        assert renderer.exitcode not in (0, None)
        with exclusive_relocation(source_ref, tmp_path / "destination", timeout=0.5):
            assert os.path.samestat(gate.stat(), before[0])
            assert os.path.samestat(lease.stat(), before[1])
        with project_state.render_lock(source.project, timeout=0.5):
            assert project_state.render_lock_held(source.project)
    finally:
        if renderer.is_alive():
            finish_render.set()
        assert reap(renderer, 15)


def test_reverse_direction_relocation_uses_the_same_gate_order(minimal_project, tmp_path):
    source = ProjectWorkspace.open(minimal_project, adopt=False)
    other = ProjectWorkspace.create(tmp_path / "other", "Other")
    source_ref, other_ref = source.project.workspace_ref, other.project.workspace_ref
    assert source_ref is not None and other_ref is not None
    refs = source_ref, other_ref
    phases = [(_CTX.Event(), _CTX.Event(), _CTX.Event()) for _ in range(2)]
    children = [
        _CTX.Process(target=_drain_workspace, args=(left, right.path, *phase))
        for left, right, phase in zip(refs, reversed(refs), phases, strict=True)
    ]
    try:
        for child in children:
            child.start()
        assert all(waiting.wait(15) for waiting, _, _ in phases)
        deadline = time.monotonic() + 10
        while not any(owned.is_set() for _, owned, _ in phases):
            assert time.monotonic() < deadline
            phases[0][1].wait(0.02)
        first = 0 if phases[0][1].is_set() else 1
        second = 1 - first
        assert not phases[second][1].is_set()
        phases[first][2].set()
        assert phases[second][1].wait(15)
        phases[second][2].set()
        assert all(reap(child, 15) and child.exitcode == 0 for child in children)
    finally:
        for (_, _, release), child in zip(phases, children, strict=True):
            release.set()
            if child.pid is not None:
                assert reap(child, 15)


@pytest.mark.parametrize(
    ("existing_folder", "wait_for_release"),
    [(False, False), (False, True), (True, True)],
    ids=["busy", "now_occupied", "selected_folder_now_occupied"],
)
def test_explicit_create_keeps_the_episode_published_by_another_owner(
    minimal_project, tmp_path, monkeypatch, existing_folder, wait_for_release
):
    workspace = ProjectWorkspace.open(minimal_project, adopt=False)
    source_ref = workspace.project.workspace_ref
    assert source_ref is not None
    original = minimal_project.read_bytes()
    target = tmp_path / "new episode"
    if existing_folder:
        target.mkdir()
    create_ready, continue_create = threading.Event(), threading.Event()

    def timed_creation(path, **kwargs):
        assert path == target
        assert kwargs["require_absent"] is not existing_folder
        create_ready.set()
        assert continue_create.wait(5)
        return workspace_admission.creation(path, timeout=0.05, **kwargs)

    monkeypatch.setattr("podcast_mcp.services.app.workspace.creation", timed_creation)

    def create_episode():
        with TestClient(create_app(), client=("127.0.0.1", 12345)) as client:
            return client.post("/api/project/create", json={"workspace_dir": str(target)})

    with ThreadPoolExecutor(max_workers=1) as pool:
        with exclusive_relocation(source_ref, target) as owner:
            request = pool.submit(create_episode)
            assert create_ready.wait(5)
            if existing_folder:
                target.rmdir()
            source_ref.path.rename(target)
            with owner.episode_at(target) as target_ref:
                pass
            if not wait_for_release:
                continue_create.set()
                assert request.result(timeout=10).status_code == 400
        if wait_for_release:
            continue_create.set()
            assert request.result(timeout=10).status_code == 400

    assert not source_ref.path.exists()
    published = target / minimal_project.name
    assert published.read_bytes() == original
    assert ProjectWorkspace.open(published).project.workspace_ref == target_ref


@pytest.mark.parametrize("adapter", ["cli", "mcp"])
@pytest.mark.parametrize("retired", [False, True], ids=["current", "retired"])
def test_episode_creation_refuses_an_occupied_entry(minimal_project, adapter, retired):
    parent = minimal_project.parent
    if retired:
        entry = minimal_project.with_name(RETIRED_PROJECT_FILENAME)
        minimal_project.rename(entry)
    else:
        entry = minimal_project
    original = entry.read_bytes()
    prior = ProjectWorkspace.open(entry, adopt=False).project.workspace_ref
    if adapter == "cli":
        result = CliRunner().invoke(app, ["episode", "init", "--dir", str(parent)])
        assert result.exit_code != 0
        assert "already in use" in result.output
    else:
        with pytest.raises(CodedValueError, match="already in use") as refusal:
            episode_create(str(parent), name="New episode")
        assert refusal.value.code == "project_create_failed"
    assert entry.read_bytes() == original
    assert ProjectWorkspace.open(entry, adopt=False).project.workspace_ref == prior
    if retired:
        assert not minimal_project.exists()


@pytest.mark.parametrize("adapter", ["cli", "mcp"])
def test_episode_creation_keeps_unrelated_files_in_selected_folder(tmp_path, adapter):
    folder = tmp_path / "notes"
    folder.mkdir()
    sentinel = folder / "notes.txt"
    sentinel.write_text("Keep these notes.", encoding="utf-8")
    if adapter == "cli":
        result = CliRunner().invoke(app, ["episode", "init", "--dir", str(folder)])
        assert result.exit_code == 0, result.output
    else:
        assert Path(episode_create(str(folder))).is_file()
    assert ProjectWorkspace.open(folder).project.name == "episode"
    assert sentinel.read_text(encoding="utf-8") == "Keep these notes."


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
    token = ShareService(ws).create(
        review_version_id=version.id, capabilities=["play", "view"], follow_latest=True
    )["token"]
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


def _hold_file_open(path: str, ready, release) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as handle:
        handle.write(b"external-holder")
        handle.flush()
        ready.set()
        release.wait(20)


def _check_sqlite_integrity(db_path: Path) -> None:
    import sqlite3

    conn = sqlite3.connect(str(db_path))
    try:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


def _host_ws_query(project_path: Path, client_id: str = "ntfs-owner") -> str:
    from urllib.parse import urlencode

    return "/api/host/ws?" + urlencode(
        {
            "path": str(project_path),
            "client_id": client_id,
            "document_client_id": f"doc-{client_id}",
        }
    )


def _recv_host_hello(socket) -> tuple[dict, dict]:
    first, second = socket.receive_json(), socket.receive_json()
    assert (first["plane"], first["type"]) == ("session", "Snapshot")
    assert (second["plane"], second["type"]) == ("document", "Snapshot")
    return first, second


def _recv_until(socket, predicate, *, limit: int = 20) -> dict:
    for _ in range(limit):
        frame = socket.receive_json()
        if predicate(frame):
            return frame
    raise AssertionError("expected websocket frame not received")


def test_quiesced_workspace_with_live_host_ws_allows_direct_rename_and_reopen(
    minimal_project, sample_wav, tmp_path
):
    if host_platform.syscall_kernel() not in ("nt", "linux", "darwin"):
        pytest.skip("requires a native filesystem with workspace admission")
    source_file = minimal_project.resolve()
    if proof_root := os.environ.get("SHARECUT_PROOF_ROOT"):
        assert source_file.is_relative_to(Path(proof_root).resolve())
    source_dir = source_file.parent
    target_dir = tmp_path / "relocated_live_ws"

    # Seed real media, track, history entry, idle record service, room-tone pool, and announcement.
    raw_wav = source_dir / "raw" / "host.wav"
    raw_wav.parent.mkdir(parents=True, exist_ok=True)
    media_bytes = sample_wav.read_bytes()
    raw_wav.write_bytes(media_bytes)
    proj = load_project(source_file)
    proj.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=0.1, sample_rate=48000, channels=1),
        )
    )
    save_project(proj, source_file)

    ws = ProjectWorkspace.open(source_file)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("rename", "Before NTFS rename", lambda p: setattr(p, "name", "Moved NTFS Ep"))
    history_before = len(HistoryManager(ProjectStore(source_file)).list_entries(ws.project))
    source_ref = ws.project.workspace_ref
    assert source_ref is not None

    get_quiescence_coordinator().reset_for_tests()
    app = create_app(served_project=source_file)
    app.state.studio_host.port = 9998
    handoff.keep_announced(app)
    queue_room_tone_pools(source_file)
    idle_record = RecordSessionService(load_project(source_file), session_id="idle-room")
    idle_record_store = idle_record._store

    try:
        with TestClient(app) as client:
            old_cm = client.websocket_connect(_host_ws_query(source_file))
            old_ws = old_cm.__enter__()
            try:
                _recv_host_hello(old_ws)
                old_ws.send_json(
                    {
                        "plane": "session",
                        "type": "Command",
                        "command_type": "SetPlayhead",
                        "payload": {"playhead_sec": 4.5},
                        "client_seq": 10,
                    }
                )
                sess_echo = _recv_until(
                    old_ws, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
                )
                doc_resp = client.post(
                    "/api/document/command",
                    params={"path": str(source_file)},
                    json={
                        "type": "AddComment",
                        "payload": {"body": "NTFS move", "author": "Host", "timeline_start": 0.25},
                        "client_id": "doc-ntfs-owner",
                        "role": "viewer",
                        "client_seq": 1,
                    },
                )
                assert doc_resp.status_code == 200
                doc_applied = doc_resp.json()

                live_proj = load_project(source_file)
                sync_store = cached_sync_store_if_exists(
                    sync_db_path(live_proj), enforce_command_ids=True
                )
                doc_store = cached_sync_store_if_exists(
                    document_db_path(live_proj), enforce_command_ids=False
                )
                assert sync_store is not None and doc_store is not None
                assert sync_store._connection_finalizer.alive
                assert doc_store._connection_finalizer.alive

                with get_quiescence_coordinator().prepare_and_drain(
                    source_dir, timeout_sec=5.0
                ) as quiesced:
                    assert not sync_store._connection_finalizer.alive
                    assert not doc_store._connection_finalizer.alive
                    assert not idle_record_store._connection_finalizer.alive
                    assert not cross_process_bridge().watching(str(source_dir))

                    # Direct folder rename while the FastAPI host app stays alive (real NTFS on Win).
                    with exclusive_relocation(source_ref, target_dir) as ownership:
                        os.rename(source_dir, target_dir)
                        with ownership.episode_at(target_dir):
                            quiesced.rebind(target_dir)
                        target_file = target_dir / source_file.name
                        handoff.set_served_project(app, target_file)
            finally:
                old_cm.__exit__(None, None, None)

            assert not source_dir.exists()
            assert target_file.is_file()
            assert (target_dir / "raw" / "host.wav").read_bytes() == media_bytes

            moved_proj = load_project(target_file)
            assert moved_proj.name == "Moved NTFS Ep"
            assert (
                len(HistoryManager(ProjectStore(target_file)).list_entries(moved_proj))
                == history_before + 1
            )
            _check_sqlite_integrity(sync_db_path(moved_proj))
            _check_sqlite_integrity(document_db_path(moved_proj))

            reopened_sync = SessionSyncService(moved_proj).store
            reopened_doc = DocumentSyncService.open(target_file).store
            assert (
                reopened_sync.command_at(sess_echo["server_seq"])["command_id"]
                == sess_echo["command"]["command_id"]
            )
            assert (
                reopened_doc.command_at(doc_applied["server_seq"])["command_id"]
                == doc_applied["command"]["command_id"]
            )

            with client.websocket_connect(_host_ws_query(target_file)) as fresh_ws:
                session_hello, doc_hello = _recv_host_hello(fresh_ws)
                assert session_hello["snapshot"]["playhead_sec"] == 4.5
                assert doc_hello["snapshot"]["server_seq"] == doc_applied["server_seq"]
                fresh_ws.send_json(
                    {
                        "plane": "session",
                        "type": "Command",
                        "command_type": "SetPlayhead",
                        "payload": {"playhead_sec": 7.25},
                        "client_seq": 11,
                    }
                )
                after_echo = _recv_until(
                    fresh_ws, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
                )
                assert after_echo["snapshot"]["playhead_sec"] == 7.25
    finally:
        get_quiescence_coordinator().reset_for_tests()
        cross_process_bridge().stop_all()
        reset_record_runtime_for_tests()


def test_quiesced_workspace_external_uncooperative_handle_refuses_rename_and_resumes(
    minimal_project, tmp_path
):
    if host_platform.syscall_kernel() not in ("nt", "linux", "darwin"):
        pytest.skip("requires a native filesystem with workspace admission")
    source_file = minimal_project.resolve()
    if proof_root := os.environ.get("SHARECUT_PROOF_ROOT"):
        assert source_file.is_relative_to(Path(proof_root).resolve())
    source_dir = source_file.parent
    target_dir = tmp_path / "relocated_blocked"

    ws = ProjectWorkspace.open(source_file)
    source_ref = ws.project.workspace_ref
    assert source_ref is not None

    get_quiescence_coordinator().reset_for_tests()
    app = create_app(served_project=source_file)
    ready, release = _CTX.Event(), _CTX.Event()
    holder = None

    try:
        with TestClient(app) as client:
            old_cm = client.websocket_connect(_host_ws_query(source_file, client_id="blocked-ws"))
            old_ws = old_cm.__enter__()
            try:
                _recv_host_hello(old_ws)
                old_ws.send_json(
                    {
                        "plane": "session",
                        "type": "Command",
                        "command_type": "SetPlayhead",
                        "payload": {"playhead_sec": 3.0},
                        "client_seq": 10,
                    }
                )
                _recv_until(
                    old_ws, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
                )

                if host_platform.current().is_nt:
                    held_file = source_dir / "artifacts" / "external_holder.bin"
                    holder = _CTX.Process(
                        target=_hold_file_open, args=(str(held_file), ready, release)
                    )
                    holder.start()
                    assert ready.wait(20)

                def _attempt_rename() -> None:
                    try:
                        if host_platform.current().is_nt:
                            os.rename(source_dir, target_dir)
                        else:
                            raise PermissionError("simulated external uncooperative handle")
                    except PermissionError as exc:
                        raise MoveRefused(
                            "Another program is using this episode's files.", code="move_in_use"
                        ) from exc

                with get_quiescence_coordinator().prepare_and_drain(
                    source_dir, timeout_sec=5.0
                ) as quiesced:
                    with pytest.raises(MoveRefused) as refused:
                        try:
                            with exclusive_relocation(source_ref, target_dir):
                                _attempt_rename()
                        finally:
                            if not target_dir.exists():
                                quiesced.resume_original()
                    assert refused.value.code == "move_in_use"
            finally:
                old_cm.__exit__(None, None, None)

            if holder is not None:
                release.set()
                assert reap(holder, 15)
                assert holder.exitcode == 0
                holder = None

            assert source_dir.is_dir()
            assert not target_dir.exists()
            _check_sqlite_integrity(sync_db_path(load_project(source_file)))

            with client.websocket_connect(
                _host_ws_query(source_file, client_id="resumed-ws")
            ) as fresh_ws:
                session_hello, _ = _recv_host_hello(fresh_ws)
                assert session_hello["snapshot"]["playhead_sec"] == 3.0
                fresh_ws.send_json(
                    {
                        "plane": "session",
                        "type": "Command",
                        "command_type": "SetPlayhead",
                        "payload": {"playhead_sec": 6.5},
                        "client_seq": 11,
                    }
                )
                echo = _recv_until(
                    fresh_ws, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
                )
                assert echo["snapshot"]["playhead_sec"] == 6.5
    finally:
        release.set()
        if holder is not None and holder.pid is not None:
            reap(holder, 15)
        get_quiescence_coordinator().reset_for_tests()
        cross_process_bridge().stop_all()
        reset_record_runtime_for_tests()
