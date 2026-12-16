"""Cross-process commit lock: history index + project JSON commit as one transaction."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import multiprocessing as mp
import os
import queue
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import traceback
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from filelock import FileLock, Timeout
from typer.testing import CliRunner
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import ClientConnection
from websockets.sync.client import connect as ws_connect

from actors import HOST_PERSON
from podcast_mcp.cli.main import app
from podcast_mcp.gui.routes import handoff
from podcast_mcp.gui.routes.ws_quiescence import WS_CLOSE_RELOCATING
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.tools.episode import episode_create
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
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
from podcast_mcp.services.app import (
    ProjectWorkspace,
    get_quiescence_coordinator,
    read_studio_host,
    recent_projects,
    reconcile_pending_relocations,
    studio_host_path,
)
from podcast_mcp.services.app import move_project as move_project_mod
from podcast_mcp.services.app.move_project import MoveRefused
from podcast_mcp.services.collaboration import review_versions
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.review_shares import (
    _load as _load_shares,
)
from podcast_mcp.services.collaboration.review_shares import (
    _save as _save_shares,
)
from podcast_mcp.services.collaboration.review_shares import (
    shares_path,
)
from podcast_mcp.services.collaboration.share import ShareService, workspace_from_share_row
from podcast_mcp.services.collaboration.share_registry import (
    SqliteShareRegistry,
    get_share_registry,
)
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
from podcast_mcp.services.jobs import JobManager
from podcast_mcp.services.jobs import setup_runs as setup_runs_mod
from podcast_mcp.services.jobs.setup_runs import SetupRunQueue
from podcast_mcp.services.record.participants import RecordParticipantStore
from podcast_mcp.services.record.service import (
    RecordSessionService,
    reset_record_runtime_for_tests,
)
from podcast_mcp.services.session_sync import (
    SessionSyncService,
    cached_sync_store_if_exists,
    drop_cached_stores_under,
    sync_db_path,
)
from podcast_mcp.services.session_sync.commands import SyncCommand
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
from podcast_mcp.util.relocation_intent import (
    clear_relocation_intent,
    list_relocation_intents,
    record_relocation_intent,
)
from podcast_mcp.util.tool_refusal import guest_failure_detail, tool_refusal
from podcast_mcp.util.workspace_admission import (
    StaleWorkspaceError,
    WorkspaceBusyError,
    WorkspaceRef,
    exclusive_relocation,
    operation,
    project_ref,
)
from process_helpers import close_queue, observe_failed_commit_lock_attempt, reap, reap_all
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
                ),
                actor=HOST_PERSON,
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
        reap(child, 15)
        close_queue(result)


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
        reap_all((renderer, drainer), 15)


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
        for _, _, release in phases:
            release.set()
        reap_all(children, 15)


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
    monkeypatch.setattr(project_state, "PROJECT_COMMIT_LOCK_TIMEOUT_SEC", 0.3)
    try:
        assert ready.wait(30)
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
    child = None
    try:
        assert ready.wait(30)
        child = _CTX.Process(target=_child_cli_undo, args=(str(minimal_project), out_queue))
        child.start()
        exit_code, output = out_queue.get(timeout=30)
        reap(child, 30)
    finally:
        release.set()
        reap_all([p for p in (child, holder) if p is not None], 15)
        close_queue(out_queue)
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
    monkeypatch.setattr(project_state, "PROJECT_COMMIT_LOCK_TIMEOUT_SEC", 0.3)
    try:
        assert ready.wait(30)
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
        assert ready.wait(30)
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
        assert publishing.wait(25)
        b.start()
        assert blocked.wait(25), "goto never made a busy project-lock attempt"
        may_clean.set()
        assert cleaned.wait(25)
        outcomes = result.get(timeout=10)
    finally:
        may_clean.set()
        reap_all((a, b), 15)
        close_queue(result)
    assert outcomes != "ok"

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
                ),
                actor=HOST_PERSON,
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
            svc.submit(cmd, actor=HOST_PERSON)
    finally:
        release.set()
        reap(holder, 60)
    assert load_project(minimal_project).comments == []
    assert svc.store.commands_after(0) == []
    assert svc.submit(cmd, actor=HOST_PERSON)["ok"]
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
    try:
        child.start()
        assert reap(child, 30), "the child hung and was killed"
        assert child.exitcode == 0
    finally:
        if child.pid is not None:
            reap(child, 15)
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
    try:
        for child in children:
            child.start()
        start.set()
        exited, lines = _join_with_reports(children, reports, 35)
    finally:
        start.set()
        reap_all(children, 15)
        close_queue(reports)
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
            ),
            actor=HOST_PERSON,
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
    try:
        for child in children:
            child.start()
        start.set()
        reap_all(children, 35)
        outcomes = sorted(results.get(timeout=10) for _ in children)
    finally:
        start.set()
        reap_all(children, 15)
        close_queue(results)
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
    try:
        child.start()
        assert reap(child, 30)
        assert child.exitcode == 0
    finally:
        if child.pid is not None:
            reap(child, 15)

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
                    if holder.pid is not None:
                        reap(holder, 15)
            if holder is not None:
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


# ---------------------------------------------------------------------------
# Native owned-NTFS real loopback TCP HTTP+WS Move acceptance suite (#5247)
# ---------------------------------------------------------------------------


def _assert_under_proof_root(path: Path) -> None:
    if proof_root := os.environ.get("SHARECUT_PROOF_ROOT"):
        assert path.resolve().is_relative_to(Path(proof_root).resolve())


def _reset_ntfs_move_state(*workspaces: Path) -> None:
    get_quiescence_coordinator().reset_for_tests()
    cross_process_bridge().stop_all()
    reset_record_runtime_for_tests()
    for workspace in workspaces:
        drop_cached_stores_under(workspace)
    for intent in list_relocation_intents():
        clear_relocation_intent(intent.intent_id)


@contextlib.contextmanager
def _run_loopback_studio(app_instance: Any) -> Iterator[tuple[str, str]]:
    """Run ``app_instance`` on a real loopback TCP socket via uvicorn with event-based startup."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = int(sock.getsockname()[1])
    app_instance.state.listen_port = port
    app_instance.state.listen_host = "127.0.0.1"
    started = threading.Event()
    startup_error: list[BaseException] = []

    class _ReadyServer(uvicorn.Server):
        async def startup(self, sockets: list[socket.socket] | None = None) -> None:
            try:
                await super().startup(sockets=sockets)
            except BaseException as exc:
                startup_error.append(exc)
                raise
            finally:
                started.set()

    server = _ReadyServer(
        uvicorn.Config(app_instance, host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        assert started.wait(timeout=20.0), "loopback Studio uvicorn failed to start"
        if startup_error:
            raise startup_error[0]
        assert server.started, "loopback Studio uvicorn did not enter started state"
        yield f"http://127.0.0.1:{port}", f"ws://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=20.0)
        sock.close()


def _ws_recv_json(ws: ClientConnection, *, timeout: float = 10.0) -> dict[str, Any]:
    raw = ws.recv(timeout=timeout)
    assert isinstance(raw, str)
    return json.loads(raw)


def _ws_send_json(ws: ClientConnection, payload: dict[str, Any]) -> None:
    ws.send(json.dumps(payload))


def _ws_hello(ws: ClientConnection) -> tuple[dict[str, Any], dict[str, Any]]:
    first, second = _ws_recv_json(ws), _ws_recv_json(ws)
    assert (first["plane"], first["type"]) == ("session", "Snapshot")
    assert (second["plane"], second["type"]) == ("document", "Snapshot")
    return first, second


def _ws_drain_until(
    ws: ClientConnection,
    predicate: Callable[[dict[str, Any]], bool],
    *,
    limit: int = 30,
) -> dict[str, Any]:
    for _ in range(limit):
        frame = _ws_recv_json(ws)
        if predicate(frame):
            return frame
    raise AssertionError("expected websocket frame not received")


def _ws_expect_relocating_close(ws: ClientConnection, *, limit: int = 20) -> None:
    with pytest.raises(ConnectionClosed) as closed:
        for _ in range(limit):
            ws.recv(timeout=10.0)
    assert closed.value.rcvd is not None
    assert closed.value.rcvd.code == WS_CLOSE_RELOCATING


def _sha256_relpaths(root: Path, rel_paths: Iterable[str]) -> dict[str, str]:
    digests: dict[str, str] = {}
    for rel in sorted(set(rel_paths)):
        target = root / rel
        assert target.is_file(), f"expected file {target}"
        digests[rel] = hashlib.sha256(target.read_bytes()).hexdigest()
    return digests


def _sqlite_logical_snapshot(
    db_path: Path, queries: tuple[str, ...]
) -> list[list[tuple[Any, ...]]]:
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        return [conn.execute(sql).fetchall() for sql in queries]


def _seed_ntfs_share(project: EpisodeProject, token: str) -> dict[str, Any]:
    row = {
        "id": f"id-{token}",
        "token": token,
        "project_workspace": str(Path(project.workspace_dir).resolve()),
        "review_version_id": "v1",
        "created_at": "2026-01-01T00:00:00+00:00",
        "last_used_at": "2026-01-01T00:00:00+00:00",
        "capabilities": ["play"],
    }
    get_share_registry().claim_active(row)
    path = shares_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    _save_shares(path, [*_load_shares(path), row])
    return row


def _make_ntfs_episode(folder: Path, name: str, wav_bytes: bytes) -> Path:
    (folder / "raw").mkdir(parents=True, exist_ok=True)
    (folder / "raw" / "host.wav").write_bytes(wav_bytes)
    project = EpisodeProject.create(name, str(folder))
    project.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=0.1, sample_rate=48000, channels=1),
        )
    )
    project.clips.append(
        Clip(id="host-clip", track_id="host", source_start=0, source_end=0.1, timeline_start=0)
    )
    project.ensure_dirs()
    return save_project(project).resolve()


def _post_loopback_doc_cmd(
    client: httpx.Client,
    project_path: Path,
    *,
    cmd_type: str,
    payload: dict[str, Any],
    client_id: str,
    client_seq: int,
) -> dict[str, Any]:
    resp = client.post(
        "/api/document/command",
        params={"path": str(project_path)},
        json={
            "type": cmd_type,
            "payload": payload,
            "client_id": client_id,
            "role": "viewer",
            "client_seq": client_seq,
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _child_stale_mutate_after_ntfs_move(
    project_path_str: str,
    loaded: Any,
    write: Any,
    result_queue: Any,
) -> None:
    """Separate process that opens a workspace before Move and tries to mutate after Move."""
    ws = ProjectWorkspace.open(Path(project_path_str))
    loaded.set()
    if not write.wait(20):
        raise TimeoutError("parent did not signal stale write")
    try:
        with write_grant(WriteGrantKind.DISPATCHER):
            ws.mutate("stale", "Stale write", lambda p: setattr(p, "name", "Stale Overwrite"))
    except StaleWorkspaceError as exc:
        result_queue.put(f"stale:{exc.code}")
    except BaseException as exc:
        result_queue.put(f"error:{type(exc).__name__}:{exc}")
    else:
        result_queue.put("mutated")


_SYNC_SNAPSHOT_QUERIES = (
    "SELECT server_seq, command_id, client_id, client_seq, role, type, payload "
    "FROM commands ORDER BY server_seq",
    "SELECT id, server_seq, data FROM snapshot ORDER BY id",
)
_RECORD_PARTICIPANTS_QUERIES = (
    "SELECT participant_id, session_id, share_id, lease_hash, lease_expires_ns "
    "FROM record_participant_leases ORDER BY participant_id",
)


@pytest.mark.parametrize("host_connected", [False, True], ids=["idle", "own-host-socket"])
def test_native_ntfs_loopback_move_idle_and_own_host_socket_full_tree_and_second_move(
    tmp_path: Path,
    sample_wav: Path,
    monkeypatch: pytest.MonkeyPatch,
    host_connected: bool,
) -> None:
    _assert_under_proof_root(tmp_path)
    wav_bytes = sample_wav.read_bytes()
    source = _make_ntfs_episode(tmp_path / "full_tree_ep", "Full Tree NTFS", wav_bytes)
    _assert_under_proof_root(source)
    dest1 = (tmp_path / "dest_one").resolve()
    dest2 = (tmp_path / "dest_two").resolve()
    dest1.mkdir()
    dest2.mkdir()
    target1 = (dest1 / source.parent.name / source.name).resolve()
    target2 = (dest2 / source.parent.name / source.name).resolve()

    _reset_ntfs_move_state(source.parent, target1.parent, target2.parent)
    monkeypatch.setattr(setup_runs_mod, "_models_ready", lambda _entry: False)

    try:
        # 1. Seed rich episode tree: history, transcripts, premix, export, document.db, record DB.
        ws = ProjectWorkspace.open(source)
        with write_grant(WriteGrantKind.DISPATCHER):
            ws.mutate("edit1", "First history edit", lambda p: setattr(p, "name", "Full Tree v1"))
            ws.mutate("edit2", "Second history edit", lambda p: setattr(p, "name", "Full Tree v2"))
        (source.parent / "transcripts" / "host.json").write_text(
            json.dumps({"track": "host", "words": [{"word": "hello", "start": 0.0, "end": 0.1}]}),
            encoding="utf-8",
        )
        (source.parent / "artifacts" / "premix.wav").write_bytes(wav_bytes)
        (source.parent / "export" / "final.wav").write_bytes(wav_bytes)

        doc_seed = DocumentSyncService.open(source).submit(
            DocumentCommand(
                type="AddComment",
                payload={"body": "Seed comment", "author": "Host", "timeline_start": 0.05},
                client_id="seed-doc",
                role="viewer",
                client_seq=1,
            ),
            actor=HOST_PERSON,
        )
        assert doc_seed["ok"]

        proj = load_project(source)
        record_db_rel = Path("artifacts") / "record" / "participants.db"
        record_store = RecordParticipantStore(
            source.parent / record_db_rel, workspace_ref=project_ref(proj)
        )
        participant_id, lease = record_store.mint(session_id="rec-ntfs-1", share_id="share-rec-1")
        assert record_store.verify(
            participant_id, lease, share_id="share-rec-1", session_id="rec-ntfs-1"
        )

        # Active + cooldown shares in SqliteShareRegistry and shares.json sidecar.
        active_share = _seed_ntfs_share(proj, "ntfs-active-slug")
        cooldown_share = _seed_ntfs_share(proj, "ntfs-cooldown-slug")
        get_share_registry().demote_to_cooldown(cooldown_share["token"], reason="revoked")
        recent_projects.record_recent(source)

        studio_app = create_app(served_project=source)
        assert studio_app.state.setup_runs.enqueue(source)

        with (
            _run_loopback_studio(studio_app) as (http_base, ws_base),
            httpx.Client(base_url=http_base, timeout=20.0) as client,
        ):
            announced_before = read_studio_host(source)
            assert announced_before is not None
            assert announced_before.instance == studio_app.state.studio_host.instance

            get_before = client.get("/api/project", params={"path": str(source)})
            assert get_before.status_code == 200, get_before.text

            ws1_cm: Any = None
            ws1: ClientConnection | None = None
            expected_playhead = 4.25 if host_connected else 2.5
            try:
                if host_connected:
                    ws1_cm = ws_connect(
                        f"{ws_base}{_host_ws_query(source, client_id='ntfs-tab-1')}"
                    )
                    ws1 = ws1_cm.__enter__()
                    _ws_hello(ws1)
                    _ws_send_json(
                        ws1,
                        {
                            "plane": "session",
                            "type": "Command",
                            "command_type": "SetPlayhead",
                            "payload": {"playhead_sec": expected_playhead},
                            "client_seq": 1,
                        },
                    )
                    echo1 = _ws_drain_until(
                        ws1, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
                    )
                    assert echo1["snapshot"]["playhead_sec"] == expected_playhead
                else:
                    sync_svc = SessionSyncService(load_project(source))
                    sync_svc.submit(
                        SyncCommand(
                            type="SetPlayhead",
                            payload={"playhead_sec": expected_playhead},
                            client_id="seed-idle",
                            role="viewer",
                            client_seq=1,
                        ),
                    )
                    sync_svc.store.remove_client("seed-idle")

                # 2. Snapshot full immutable tree SHA-256 and logical SQLite state before Move #1.
                history_rels = [
                    p.relative_to(source.parent).as_posix()
                    for p in sorted((source.parent / "history").rglob("*"))
                    if p.is_file()
                ]
                assert history_rels, "expected history index and snapshots before Move"
                shares_rel = shares_path(load_project(source)).relative_to(source.parent).as_posix()
                immutable_rels = [
                    "raw/host.wav",
                    "transcripts/host.json",
                    "artifacts/premix.wav",
                    "export/final.wav",
                    shares_rel,
                    *history_rels,
                ]
                hashes_before = _sha256_relpaths(source.parent, immutable_rels)
                sync_before = _sqlite_logical_snapshot(
                    sync_db_path(load_project(source)), _SYNC_SNAPSHOT_QUERIES
                )
                doc_before = _sqlite_logical_snapshot(
                    document_db_path(load_project(source)), _SYNC_SNAPSHOT_QUERIES
                )
                record_before = _sqlite_logical_snapshot(
                    source.parent / record_db_rel, _RECORD_PARTICIPANTS_QUERIES
                )

                # 3. Execute Move #1 over real loopback TCP HTTP.
                move_body: dict[str, Any] = {"path": str(source), "dest_parent": str(dest1)}
                if host_connected:
                    move_body["client_id"] = "ntfs-tab-1"
                res1 = client.post("/api/project/move", json=move_body)
                assert res1.status_code == 200, res1.text
                assert res1.json() == {"project_path": str(target1), "previous_path": str(source)}

                if ws1 is not None:
                    _ws_expect_relocating_close(ws1)
            finally:
                if ws1_cm is not None:
                    ws1_cm.__exit__(None, None, None)

            # 4. Complete tree, SQLite integrity, registry, handoff, recents & setup_runs checks.
            assert not source.parent.exists()
            assert target1.is_file()
            assert not record_store._connection_finalizer.alive
            assert _sha256_relpaths(target1.parent, immutable_rels) == hashes_before

            moved1_proj = load_project(target1)
            assert (
                _sqlite_logical_snapshot(sync_db_path(moved1_proj), _SYNC_SNAPSHOT_QUERIES)
                == sync_before
            )
            assert (
                _sqlite_logical_snapshot(document_db_path(moved1_proj), _SYNC_SNAPSHOT_QUERIES)
                == doc_before
            )
            assert (
                _sqlite_logical_snapshot(
                    target1.parent / record_db_rel, _RECORD_PARTICIPANTS_QUERIES
                )
                == record_before
            )
            assert SessionSyncService(moved1_proj).snapshot()["clients"] == []

            registry = get_share_registry()
            active_row = registry.get_active(active_share["token"])
            assert active_row is not None
            assert active_row["project_workspace"] == str(target1.parent)
            assert workspace_from_share_row(active_row).path == target1
            assert isinstance(registry, SqliteShareRegistry)
            cooldown_ws = registry._conn.execute(
                "SELECT project_workspace FROM cooldown_shares WHERE token = ?",
                (cooldown_share["token"],),
            ).fetchone()[0]
            assert cooldown_ws == str(target1.parent)

            assert studio_app.state.served_project == target1
            assert studio_host_path(target1).is_file()
            announced_after = read_studio_host(target1)
            assert announced_after is not None
            assert announced_after.instance == studio_app.state.studio_host.instance
            assert announced_after.port == studio_app.state.studio_host.port
            assert [e.path for e in recent_projects.read_recent()] == [str(target1)]
            assert [e.path for e in studio_app.state.setup_runs._read()] == [target1]

            get_after = client.get("/api/project", params={"path": str(target1)})
            assert get_after.status_code == 200, get_after.text

            # 5. Fresh real WebSocket on target1: heartbeat, edit, undo, redo, render_lock -> Move #2.
            with ws_connect(f"{ws_base}{_host_ws_query(target1, client_id='ntfs-tab-2')}") as ws2:
                session_hello, _ = _ws_hello(ws2)
                assert session_hello["snapshot"]["playhead_sec"] == expected_playhead
                _ws_send_json(ws2, {"plane": "session", "type": "Presence", "playhead_sec": 5.0})
                _ws_send_json(
                    ws2,
                    {
                        "plane": "session",
                        "type": "Command",
                        "command_type": "SetPlayhead",
                        "payload": {"playhead_sec": 6.75},
                        "client_seq": 1,
                    },
                )
                echo2 = _ws_drain_until(
                    ws2, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
                )
                assert echo2["snapshot"]["playhead_sec"] == 6.75

                _post_loopback_doc_cmd(
                    client,
                    target1,
                    cmd_type="AddComment",
                    payload={"body": "Post-move edit", "author": "Host", "timeline_start": 0.1},
                    client_id="doc-ntfs-tab-2",
                    client_seq=1,
                )
                after_add = load_project(target1)
                assert len(after_add.review.comments) == 2
                head_after_add = after_add.history.entries[after_add.history.cursor].id

                _post_loopback_doc_cmd(
                    client,
                    target1,
                    cmd_type="UndoHistory",
                    payload={"expected_head_id": head_after_add},
                    client_id="doc-ntfs-tab-2",
                    client_seq=2,
                )
                after_undo = load_project(target1)
                assert len(after_undo.review.comments) == 1
                head_after_undo = after_undo.history.entries[after_undo.history.cursor].id

                _post_loopback_doc_cmd(
                    client,
                    target1,
                    cmd_type="RedoHistory",
                    payload={"expected_head_id": head_after_undo},
                    client_id="doc-ntfs-tab-2",
                    client_seq=3,
                )
                assert len(load_project(target1).review.comments) == 2

                with project_state.render_lock(ProjectWorkspace.open(target1).project):
                    assert project_state.render_lock_held(ProjectWorkspace.open(target1).project)

                # 6. Execute Move #2 on the SAME running loopback server with live host_ws connected!
                res2 = client.post(
                    "/api/project/move",
                    json={
                        "path": str(target1),
                        "dest_parent": str(dest2),
                        "client_id": "ntfs-tab-2",
                    },
                )
                assert res2.status_code == 200, res2.text
                assert res2.json() == {"project_path": str(target2), "previous_path": str(target1)}
                _ws_expect_relocating_close(ws2)

            assert not target1.parent.exists()
            assert target2.is_file()
            moved2_proj = load_project(target2)
            assert SessionSyncService(moved2_proj).snapshot()["clients"] == []
            assert len(moved2_proj.review.comments) == 2
            _check_sqlite_integrity(sync_db_path(moved2_proj))
            _check_sqlite_integrity(document_db_path(moved2_proj))
            _check_sqlite_integrity(target2.parent / record_db_rel)
            assert studio_app.state.served_project == target2
            assert [e.path for e in studio_app.state.setup_runs._read()] == [target2]

            with ws_connect(f"{ws_base}{_host_ws_query(target2, client_id='ntfs-tab-3')}") as ws3:
                session_hello3, _ = _ws_hello(ws3)
                assert session_hello3["snapshot"]["playhead_sec"] == 6.75
                _ws_send_json(
                    ws3,
                    {
                        "plane": "session",
                        "type": "Command",
                        "command_type": "SetPlayhead",
                        "payload": {"playhead_sec": 9.5},
                        "client_seq": 1,
                    },
                )
                echo3 = _ws_drain_until(
                    ws3, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
                )
                assert echo3["snapshot"]["playhead_sec"] == 9.5
    finally:
        _reset_ntfs_move_state(source.parent, target1.parent, target2.parent)


def test_native_ntfs_loopback_move_external_handle_refuses_and_recovers(
    tmp_path: Path,
    sample_wav: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _assert_under_proof_root(tmp_path)
    source = _make_ntfs_episode(
        tmp_path / "ext_handle_ep", "External Handle Ep", sample_wav.read_bytes()
    )
    _assert_under_proof_root(source)
    dest = (tmp_path / "dest_ext").resolve()
    dest.mkdir()
    target = (dest / source.parent.name / source.name).resolve()

    _reset_ntfs_move_state(source.parent, target.parent)
    ready, release = _CTX.Event(), _CTX.Event()
    holder: Any = None
    posix_block = {"armed": not host_platform.current().is_nt}
    real_rename = os.rename

    if not host_platform.current().is_nt:

        def _posix_simulated_in_use(
            src: os.PathLike[str] | str, dst: os.PathLike[str] | str
        ) -> None:
            if posix_block["armed"] and Path(src) == source.parent:
                raise PermissionError("simulated external handle on POSIX")
            real_rename(src, dst)

        monkeypatch.setattr(move_project_mod.os, "rename", _posix_simulated_in_use)

    studio_app = create_app(served_project=source)
    try:
        with (
            _run_loopback_studio(studio_app) as (http_base, ws_base),
            httpx.Client(base_url=http_base, timeout=20.0) as client,
        ):
            with ws_connect(f"{ws_base}{_host_ws_query(source, client_id='ext-tab-1')}") as ws1:
                _ws_hello(ws1)
                _ws_send_json(
                    ws1,
                    {
                        "plane": "session",
                        "type": "Command",
                        "command_type": "SetPlayhead",
                        "payload": {"playhead_sec": 3.25},
                        "client_seq": 1,
                    },
                )
                echo1 = _ws_drain_until(
                    ws1, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
                )
                assert echo1["snapshot"]["playhead_sec"] == 3.25

                if host_platform.current().is_nt:
                    held_file = source.parent / "artifacts" / "external_holder.bin"
                    holder = _CTX.Process(
                        target=_hold_file_open, args=(str(held_file), ready, release)
                    )
                    holder.start()
                    assert ready.wait(20)

                refused = client.post(
                    "/api/project/move",
                    json={
                        "path": str(source),
                        "dest_parent": str(dest),
                        "client_id": "ext-tab-1",
                    },
                )
                assert refused.status_code == 409, refused.text
                assert refused.headers.get("x-sharecut-error-code") == "move_in_use"
                _ws_expect_relocating_close(ws1)

            assert source.is_file()
            assert list(dest.iterdir()) == []
            assert studio_app.state.served_project == source
            _check_sqlite_integrity(sync_db_path(load_project(source)))

            # Release the external handle cleanly.
            if holder is not None:
                release.set()
                assert reap(holder, 15)
                assert holder.exitcode == 0
                holder = None
            else:
                posix_block["armed"] = False

            # Fresh real host_ws heartbeat succeeds (no closed-SQLite bug), then retry Move succeeds!
            with ws_connect(f"{ws_base}{_host_ws_query(source, client_id='ext-tab-2')}") as ws2:
                session_hello, _ = _ws_hello(ws2)
                assert session_hello["snapshot"]["playhead_sec"] == 3.25
                _ws_send_json(ws2, {"plane": "session", "type": "Presence", "playhead_sec": 4.0})
                _ws_send_json(
                    ws2,
                    {
                        "plane": "session",
                        "type": "Command",
                        "command_type": "SetPlayhead",
                        "payload": {"playhead_sec": 5.5},
                        "client_seq": 2,
                    },
                )
                echo2 = _ws_drain_until(
                    ws2, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
                )
                assert echo2["snapshot"]["playhead_sec"] == 5.5

                recovered = client.post(
                    "/api/project/move",
                    json={
                        "path": str(source),
                        "dest_parent": str(dest),
                        "client_id": "ext-tab-2",
                    },
                )
                assert recovered.status_code == 200, recovered.text
                assert recovered.json() == {
                    "project_path": str(target),
                    "previous_path": str(source),
                }
                _ws_expect_relocating_close(ws2)

            assert not source.parent.exists()
            assert target.is_file()
            assert studio_app.state.served_project == target
            _check_sqlite_integrity(sync_db_path(load_project(target)))
    finally:
        release.set()
        if holder is not None and holder.pid is not None:
            reap(holder, 15)
        _reset_ntfs_move_state(source.parent, target.parent)


def test_native_ntfs_move_fences_stale_loaded_process_and_allows_vacated_path_reuse(
    tmp_path: Path,
    sample_wav: Path,
) -> None:
    _assert_under_proof_root(tmp_path)
    source = _make_ntfs_episode(
        tmp_path / "stale_proc_ep", "Original Stale Ep", sample_wav.read_bytes()
    )
    _assert_under_proof_root(source)
    dest = (tmp_path / "dest_stale").resolve()
    dest.mkdir()
    target = (dest / source.parent.name / source.name).resolve()

    _reset_ntfs_move_state(source.parent, target.parent)
    loaded, write = _CTX.Event(), _CTX.Event()
    result_queue: Any = _CTX.Queue()
    child = _CTX.Process(
        target=_child_stale_mutate_after_ntfs_move,
        args=(str(source), loaded, write, result_queue),
    )
    studio_app = create_app(served_project=source)
    try:
        child.start()
        assert loaded.wait(20)

        with (
            _run_loopback_studio(studio_app) as (http_base, _ws_base),
            httpx.Client(base_url=http_base, timeout=20.0) as client,
        ):
            res = client.post(
                "/api/project/move",
                json={"path": str(source), "dest_parent": str(dest)},
            )
            assert res.status_code == 200, res.text
            assert res.json() == {"project_path": str(target), "previous_path": str(source)}

        assert not source.parent.exists()
        assert target.is_file()

        write.set()
        outcome = result_queue.get(timeout=20)
        assert reap(child, 15)
        assert child.exitcode == 0
        assert outcome == "stale:project_not_found"
        assert not source.parent.exists()
        assert load_project(target).name == "Original Stale Ep"

        # Reuse vacated source.parent path for a brand-new episode (reactivate_vacated).
        with write_grant(WriteGrantKind.DISPATCHER):
            fresh_ws = ProjectWorkspace.create(source.parent, name="Vacated Reborn")
        assert ProjectWorkspace.open(fresh_ws.path).project.name == "Vacated Reborn"

        reborn_app = create_app(served_project=fresh_ws.path)
        with _run_loopback_studio(reborn_app) as (_reborn_http, reborn_ws):
            with ws_connect(
                f"{reborn_ws}{_host_ws_query(fresh_ws.path, client_id='reborn-tab')}"
            ) as ws_reborn:
                _ws_hello(ws_reborn)
                _ws_send_json(
                    ws_reborn,
                    {
                        "plane": "session",
                        "type": "Command",
                        "command_type": "SetPlayhead",
                        "payload": {"playhead_sec": 8.25},
                        "client_seq": 1,
                    },
                )
                echo = _ws_drain_until(
                    ws_reborn, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
                )
                assert echo["snapshot"]["playhead_sec"] == 8.25

        # Moved episode at target remains completely independent.
        assert load_project(target).name == "Original Stale Ep"
        assert SessionSyncService(load_project(target)).snapshot()["playhead_sec"] != 8.25
        _check_sqlite_integrity(sync_db_path(load_project(fresh_ws.path)))
    finally:
        write.set()
        if child.pid is not None:
            reap(child, 15)
        close_queue(result_queue)
        _reset_ntfs_move_state(source.parent, target.parent)


def test_native_ntfs_move_rollback_eliminates_closed_sqlite_heartbeat_and_preserves_squatter(
    tmp_path: Path,
    sample_wav: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _assert_under_proof_root(tmp_path)
    wav_bytes = sample_wav.read_bytes()
    source_a = _make_ntfs_episode(tmp_path / "rollback_ep", "Rollback Ep", wav_bytes)
    dest_a = (tmp_path / "dest_rollback").resolve()
    dest_a.mkdir()
    target_a = (dest_a / source_a.parent.name / source_a.name).resolve()

    source_b = _make_ntfs_episode(tmp_path / "squatter_ep", "Squatter Ep", wav_bytes)
    dest_b = (tmp_path / "dest_squatter").resolve()
    dest_b.mkdir()
    target_b = (dest_b / source_b.parent.name / source_b.name).resolve()

    _reset_ntfs_move_state(source_a.parent, target_a.parent, source_b.parent, target_b.parent)
    real_rebase = SqliteShareRegistry.rebase_workspace
    fail_once = {"armed": True}

    def _flaky_rebase(self: SqliteShareRegistry, old: str, new: str) -> int:
        if fail_once["armed"]:
            fail_once["armed"] = False
            raise RuntimeError("injected post-rename registry fault")
        return real_rebase(self, old, new)

    try:
        # Part A: Post-rename rollback + live host_ws heartbeat/edit recovery + retry succeeds.
        monkeypatch.setattr(SqliteShareRegistry, "rebase_workspace", _flaky_rebase)
        app_a = create_app(served_project=source_a)
        with (
            _run_loopback_studio(app_a) as (http_base, ws_base),
            httpx.Client(base_url=http_base, timeout=20.0) as client,
        ):
            with ws_connect(f"{ws_base}{_host_ws_query(source_a, client_id='rb-tab-1')}") as ws1:
                _ws_hello(ws1)
                _ws_send_json(
                    ws1,
                    {
                        "plane": "session",
                        "type": "Command",
                        "command_type": "SetPlayhead",
                        "payload": {"playhead_sec": 2.75},
                        "client_seq": 1,
                    },
                )
                echo1 = _ws_drain_until(
                    ws1, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
                )
                assert echo1["snapshot"]["playhead_sec"] == 2.75

                failed = client.post(
                    "/api/project/move",
                    json={
                        "path": str(source_a),
                        "dest_parent": str(dest_a),
                        "client_id": "rb-tab-1",
                    },
                )
                assert failed.status_code == 500, failed.text
                assert failed.headers.get("x-sharecut-error-code") == "move_failed"
                _ws_expect_relocating_close(ws1)

            assert source_a.is_file()
            assert list(dest_a.iterdir()) == []
            assert app_a.state.served_project == source_a
            _check_sqlite_integrity(sync_db_path(load_project(source_a)))

            # Fresh real host_ws heartbeat + document edit succeed cleanly (no closed-SQLite bug).
            with ws_connect(f"{ws_base}{_host_ws_query(source_a, client_id='rb-tab-2')}") as ws2:
                session_hello, _ = _ws_hello(ws2)
                assert session_hello["snapshot"]["playhead_sec"] == 2.75
                _ws_send_json(ws2, {"plane": "session", "type": "Presence", "playhead_sec": 3.5})
                _ws_send_json(
                    ws2,
                    {
                        "plane": "session",
                        "type": "Command",
                        "command_type": "SetPlayhead",
                        "payload": {"playhead_sec": 5.25},
                        "client_seq": 2,
                    },
                )
                echo2 = _ws_drain_until(
                    ws2, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
                )
                assert echo2["snapshot"]["playhead_sec"] == 5.25

                _post_loopback_doc_cmd(
                    client,
                    source_a,
                    cmd_type="AddComment",
                    payload={
                        "body": "After rollback edit",
                        "author": "Host",
                        "timeline_start": 0.1,
                    },
                    client_id="doc-rb-tab-2",
                    client_seq=1,
                )
                assert len(load_project(source_a).review.comments) == 1

                retried = client.post(
                    "/api/project/move",
                    json={
                        "path": str(source_a),
                        "dest_parent": str(dest_a),
                        "client_id": "rb-tab-2",
                    },
                )
                assert retried.status_code == 200, retried.text
                assert retried.json() == {
                    "project_path": str(target_a),
                    "previous_path": str(source_a),
                }
                _ws_expect_relocating_close(ws2)

            assert not source_a.parent.exists()
            assert target_a.is_file()
            assert len(load_project(target_a).review.comments) == 1
            _check_sqlite_integrity(sync_db_path(load_project(target_a)))
            _check_sqlite_integrity(document_db_path(load_project(target_a)))

        # Part B: Squatter written into reserved destination before rename survives untouched.
        monkeypatch.setattr(SqliteShareRegistry, "rebase_workspace", real_rebase)
        real_reserve = move_project_mod._reserve_owned

        def _reserve_with_squatter(
            parent: Path, name: str, *, deadline: float
        ) -> tuple[Path, WorkspaceRef]:
            reserved_dir, ref = real_reserve(parent, name, deadline=deadline)
            (reserved_dir / "squatter.txt").write_text("keep-squatter-intact", encoding="utf-8")
            return reserved_dir, ref

        monkeypatch.setattr(move_project_mod, "_reserve_owned", _reserve_with_squatter)
        app_b = create_app(served_project=source_b)
        with (
            _run_loopback_studio(app_b) as (http_b, _ws_b),
            httpx.Client(base_url=http_b, timeout=20.0) as client_b,
        ):
            squatted = client_b.post(
                "/api/project/move",
                json={"path": str(source_b), "dest_parent": str(dest_b)},
            )
            assert squatted.status_code == 409, squatted.text
            assert squatted.headers.get("x-sharecut-error-code") == "move_dest_exists"

        assert source_b.is_file()
        assert (target_b.parent / "squatter.txt").read_text(encoding="utf-8") == (
            "keep-squatter-intact"
        )
    finally:
        _reset_ntfs_move_state(source_a.parent, target_a.parent, source_b.parent, target_b.parent)


def test_native_ntfs_move_crash_reconciliation_on_owned_volume(
    tmp_path: Path,
    sample_wav: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _assert_under_proof_root(tmp_path)
    wav_bytes = sample_wav.read_bytes()
    ep1 = _make_ntfs_episode(tmp_path / "crash_repoint_ep", "Crash Repoint Ep", wav_bytes)
    dest1 = (tmp_path / "dest_crash_1").resolve()
    dest1.mkdir()
    target1_dir = (dest1 / ep1.parent.name).resolve()
    target1_file = (target1_dir / ep1.name).resolve()

    ep2 = _make_ntfs_episode(tmp_path / "crash_ambig_ep", "Crash Ambiguous Ep", wav_bytes)
    dest2 = (tmp_path / "dest_crash_2").resolve()
    dest2.mkdir()
    conflict_dir = (dest2 / ep2.parent.name).resolve()

    _reset_ntfs_move_state(ep1.parent, target1_dir, ep2.parent, conflict_dir)
    monkeypatch.setattr(setup_runs_mod, "_models_ready", lambda _entry: False)

    try:
        # Case 1: Repointing crash -> authority, shares, recents, and setup runs reconcile idempotently.
        ws1 = ProjectWorkspace.open(ep1)
        assert ws1.project.workspace_ref is not None
        source_gen1 = ws1.project.workspace_ref.generation
        source_id1 = workspace_admission._directory_identity(ep1.parent, require_birth=True)
        assert source_id1 is not None

        share1 = _seed_ntfs_share(ws1.project, "ntfs-crash-repoint")
        recent_projects.record_recent(ep1)
        setup_queue = SetupRunQueue(JobManager(), tmp_path / "ntfs-setup-runs.json")
        assert setup_queue.enqueue(ep1)

        drop_cached_stores_under(ep1.parent)
        os.rename(ep1.parent, target1_dir)
        record_relocation_intent(
            source_path=ep1.parent,
            target_path=target1_dir,
            directory_identity=source_id1,
            source_generation=source_gen1,
            target_generation="ntfs-recovered-gen",
            reservation_identity=None,
            phase="repointing",
        )

        assert reconcile_pending_relocations(setup_runs=setup_queue) == []
        assert list_relocation_intents() == []
        reopened1 = ProjectWorkspace.open(target1_file)
        assert reopened1.project.workspace_ref is not None
        assert reopened1.project.workspace_ref.generation == "ntfs-recovered-gen"
        row1 = get_share_registry().get_active(share1["token"])
        assert row1 is not None and row1["project_workspace"] == str(target1_dir)
        assert [e.path for e in recent_projects.read_recent()] == [str(target1_file)]
        [queued] = setup_queue._read()
        assert queued.path == target1_file
        assert queued.generation == "ntfs-recovered-gen"

        # Second reconciliation is an idempotent no-op.
        assert reconcile_pending_relocations(setup_runs=setup_queue) == []
        assert [e.path for e in recent_projects.read_recent()] == [str(target1_file)]

        # Case 2: Ambiguous state -> fails closed, deletes nothing, blocks subsequent Move.
        ws2 = ProjectWorkspace.open(ep2)
        assert ws2.project.workspace_ref is not None
        source_id2 = workspace_admission._directory_identity(ep2.parent, require_birth=True)
        assert source_id2 is not None

        conflict_dir.mkdir()
        conflict_file = conflict_dir / "conflicting.txt"
        conflict_file.write_text("keep-ntfs-conflict", encoding="utf-8")

        record_relocation_intent(
            source_path=ep2.parent,
            target_path=conflict_dir,
            directory_identity=source_id2,
            source_generation=ws2.project.workspace_ref.generation,
            target_generation="unused-ambig-gen",
            reservation_identity=None,
            phase="renamed",
        )

        ambiguous = reconcile_pending_relocations()
        assert len(ambiguous) == 1
        assert ambiguous[0].phase == "ambiguous"
        assert ep2.is_file()
        assert conflict_file.read_text(encoding="utf-8") == "keep-ntfs-conflict"

        app2 = create_app(served_project=ep2)
        with (
            _run_loopback_studio(app2) as (http_base, _ws_base),
            httpx.Client(base_url=http_base, timeout=20.0) as client,
        ):
            blocked = client.post(
                "/api/project/move",
                json={"path": str(ep2), "dest_parent": str(dest2)},
            )
            assert blocked.status_code == 500, blocked.text
            assert blocked.headers.get("x-sharecut-error-code") == "move_failed"

        assert ep2.is_file()
        assert conflict_file.read_text(encoding="utf-8") == "keep-ntfs-conflict"
    finally:
        _reset_ntfs_move_state(ep1.parent, target1_dir, ep2.parent, conflict_dir)


def test_native_ntfs_real_cross_volume_refusal(
    tmp_path: Path,
    sample_wav: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _assert_under_proof_root(tmp_path)
    source = _make_ntfs_episode(tmp_path / "xvol_ep", "Cross Volume Ep", sample_wav.read_bytes())
    _assert_under_proof_root(source)
    _reset_ntfs_move_state(source.parent)

    is_nt = host_platform.current().is_nt
    proof_root = os.environ.get("SHARECUT_PROOF_ROOT")
    created_external_dir: Path | None = None

    try:
        if is_nt:
            other_root = Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()).resolve()
            created_external_dir = Path(
                tempfile.mkdtemp(prefix="sharecut-xvol-", dir=str(other_root))
            ).resolve()
            other_vol_dir = created_external_dir
            same_volume = source.parent.stat().st_dev == other_vol_dir.stat().st_dev
            if proof_root:
                # On Windows CI with mounted SHARECUT_PROOF_ROOT (Z:\proof vs C:\), MUST be real cross-volume.
                assert not same_volume, (
                    f"expected distinct volumes for SHARECUT_PROOF_ROOT ({source.parent}) "
                    f"and temp root ({other_vol_dir})"
                )
            elif same_volume:
                monkeypatch.setattr(
                    move_project_mod,
                    "_device_of",
                    lambda path: 2 if Path(path).resolve() == other_vol_dir else 1,
                )
        else:
            other_vol_dir = (tmp_path / "other_volume").resolve()
            other_vol_dir.mkdir()
            monkeypatch.setattr(
                move_project_mod,
                "_device_of",
                lambda path: 2 if Path(path).resolve() == other_vol_dir else 1,
            )

        studio_app = create_app(served_project=source)
        with (
            _run_loopback_studio(studio_app) as (http_base, _ws_base),
            httpx.Client(base_url=http_base, timeout=20.0) as client,
        ):
            refused = client.post(
                "/api/project/move",
                json={"path": str(source), "dest_parent": str(other_vol_dir)},
            )
            assert refused.status_code == 409, refused.text
            assert refused.headers.get("x-sharecut-error-code") == "move_cross_volume"

        assert source.is_file()
        assert list(other_vol_dir.iterdir()) == []
        assert studio_app.state.served_project == source
    finally:
        _reset_ntfs_move_state(source.parent)
        if created_external_dir is not None:
            shutil.rmtree(created_external_dir, ignore_errors=True)
