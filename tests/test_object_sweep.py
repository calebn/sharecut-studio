"""Mark and sweep of objects/ (#6495)."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

from podcast_mcp.models import load_project
from podcast_mcp.project.object_store import OBJECTS_DIRNAME, ObjectStore, ObjectUnavailableError
from podcast_mcp.project.object_sweep import (
    GRACE_SEC,
    referenced_hashes,
    sweep_if_due,
    sweep_objects,
    sweep_state_path,
)
from podcast_mcp.project.store import ProjectStore
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.history import HistoryService
from test_stored_project import _blobs, _workspace

pytestmark = pytest.mark.unscoped_ok

HOUR = GRACE_SEC


def _age(workspace: Path, seconds: float = 2 * HOUR) -> None:
    old = time.time() - seconds
    for path in (workspace / OBJECTS_DIRNAME).iterdir():
        os.utime(path, (old, old))


def _roots(workspace: Path) -> set[str]:
    found = referenced_hashes((workspace / "episode.sharecut").read_bytes())
    for folder in ("snapshots", "saved"):
        for path in (workspace / "history" / folder).glob("*.json"):
            found |= referenced_hashes(path.read_bytes())
    return found


def _edit(ws: ProjectWorkspace, step: int) -> None:
    def correct(project) -> None:
        project.transcripts[0].words[0].text = f"word{step}"

    ws.mutate(f"before {step}", f"after {step}", correct)


def _sweep(ws: ProjectWorkspace) -> None:
    sweep_objects(ws.path, ws.project.history)


def test_twenty_edit_and_undo_rounds_leave_only_referenced_objects(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    workspace = ws.path.parent
    for step in range(20):
        _edit(ws, step)
        ws.undo()
    before = len(_blobs(workspace))
    _age(workspace)
    _sweep(ws)
    kept = _blobs(workspace)
    assert kept == _roots(workspace)
    assert len(kept) <= 8 < before
    assert load_project(ws.path).transcripts[0].words[0].text != "word19"


def test_orphaned_snapshot_files_are_removed_so_their_objects_can_go(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    workspace = ws.path.parent
    for step in range(5):
        _edit(ws, step)
        ws.undo()
    snapshots = list((workspace / "history" / "snapshots").glob("*.json"))
    named = {Path(e.snapshot_file).name for e in ws.project.history.entries}
    assert {p.name for p in snapshots} - named
    _age(workspace)
    _sweep(ws)
    assert {p.name for p in (workspace / "history" / "snapshots").glob("*.json")} == named


def test_orphans_behind_a_linked_snapshot_folder_are_not_deleted(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    workspace = ws.path.parent
    _edit(ws, 0)
    outside = tmp_path / "other-project-snapshots"
    snapshots = workspace / "history" / "snapshots"
    snapshots.rename(outside)
    try:
        snapshots.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    stranger = outside / "0123456789ab.json"
    stranger.write_text("{}")
    _sweep(ws)
    assert stranger.exists()


def test_an_object_newer_than_the_grace_survives(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    workspace = ws.path.parent
    fresh = ObjectStore(workspace).put(b"unreferenced but fresh")
    stale = ObjectStore(workspace).put(b"unreferenced and old")
    old = time.time() - 2 * HOUR
    os.utime(ObjectStore(workspace).path(stale), (old, old))
    _sweep(ws)
    assert fresh in _blobs(workspace) and stale not in _blobs(workspace)


def test_a_blob_published_before_its_reference_survives_until_grace_passes(
    tmp_path: Path,
) -> None:
    ws = _workspace(tmp_path)
    workspace = ws.path.parent
    crashed = ObjectStore(workspace).put(b"writer died before the project named me")
    _sweep(ws)
    assert crashed in _blobs(workspace)
    _age(workspace)
    _sweep(ws)
    assert crashed not in _blobs(workspace)


def test_saved_snapshots_keep_their_objects(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    workspace = ws.path.parent
    _edit(ws, 0)
    HistoryService(ws).save_snapshot("keep me")
    saved_file = next((workspace / "history" / "saved").glob("*.json"))
    saved_refs = referenced_hashes(saved_file.read_bytes())
    for step in range(1, 6):
        _edit(ws, step)
    for _ in range(6):
        ws.undo()
    for step in range(10, 14):
        _edit(ws, step)
    _age(workspace)
    _sweep(ws)
    on_disk = _blobs(workspace)
    assert saved_refs & on_disk
    assert _roots(workspace) - on_disk == set()


def test_restoring_then_pruning_keeps_what_history_names(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    workspace = ws.path.parent
    for step in range(4):
        _edit(ws, step)
    ws.undo()
    ws.undo()
    ws.redo()
    _age(workspace)
    _sweep(ws)
    assert _roots(workspace) - _blobs(workspace) == set()
    ws.undo()
    ws.undo()
    assert ws.project.transcripts[0].words[0].text != "word3"


def test_a_symlinked_objects_folder_is_refused_and_nothing_is_deleted(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    workspace = ws.path.parent
    real = tmp_path / "elsewhere"
    (workspace / OBJECTS_DIRNAME).rename(real)
    (workspace / OBJECTS_DIRNAME).symlink_to(real, target_is_directory=True)
    junk = real / ("0" * 64)
    junk.write_bytes(b"x")
    os.utime(junk, (0, 0))
    with pytest.raises(ObjectUnavailableError):
        _sweep(ws)
    assert sweep_if_due(ws.path, ws.project.history) is None
    assert junk.exists()


def test_an_unreadable_root_aborts_before_any_deletion(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    workspace = ws.path.parent
    junk = ObjectStore(workspace).put(b"junk")
    _age(workspace)
    path = ws.path
    path.rename(workspace / "moved")
    path.mkdir()
    with pytest.raises(ObjectUnavailableError):
        _sweep(ws)
    assert junk in _blobs(workspace)


def test_the_sweep_runs_at_most_hourly_from_commit(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    workspace = ws.path.parent
    ObjectStore(workspace).put(b"junk")
    _age(workspace)
    os.utime(sweep_state_path(workspace), (0, 0))
    ProjectStore(ws.path).commit(ws.project)
    assert sweep_state_path(workspace).exists()
    assert len(_blobs(workspace)) == len(_roots(workspace))
    junk = ObjectStore(workspace).put(b"more junk")
    os.utime(ObjectStore(workspace).path(junk), (0, 0))
    ProjectStore(ws.path).commit(ws.project)
    assert junk in _blobs(workspace)
    state = sweep_state_path(workspace)
    os.utime(state, (0, 0))
    ProjectStore(ws.path).commit(ws.project)
    assert junk not in _blobs(workspace)


def test_loads_during_sweeping_commits_never_error(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    workspace = ws.path.parent
    stop = threading.Event()
    errors: list[BaseException] = []

    def commits() -> None:
        try:
            for step in range(40):
                _edit(ws, step)
                _age(workspace)
                os.utime(sweep_state_path(workspace), (0, 0))
        except BaseException as exc:
            errors.append(exc)
        finally:
            stop.set()

    thread = threading.Thread(target=commits)
    thread.start()
    loads = 0
    while not stop.is_set() or loads < 2000:
        try:
            load_project(ws.path)
        except Exception as exc:
            errors.append(exc)
            break
        loads += 1
        if loads >= 2000 and stop.is_set():
            break
    thread.join()
    assert not errors, errors[:1]
