"""A history folder that is a link: its files may belong to another project (#6495).

Every command that rewrites or deletes history files runs here against real links, and the
linked files must come out byte-identical.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from podcast_mcp.models import load_project
from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME
from podcast_mcp.project.history.rollback import (
    HistoryRollbackPolicy,
    roll_back_history,
    take_history_checkpoint,
)
from podcast_mcp.project.io import copy_relocated_workspace, rewrite_workspace_dir
from podcast_mcp.project.object_store import OBJECTS_DIRNAME, ObjectStore, ObjectUnavailableError
from podcast_mcp.project.object_sweep import SweepResult, sweep_objects
from podcast_mcp.project.store import ProjectStore, remove_saved_snapshot
from podcast_mcp.project.upgrade import upgrade_workspace
from podcast_mcp.project.workspace_folders import HISTORY_FOLDERS, owned_folder
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.golden_ear_workspace import copy_relocated_project
from podcast_mcp.services.document.history import HistoryService
from podcast_mcp.util.coded_error import CodedValueError
from test_object_sweep import _age, _edit
from test_stored_project import _blobs, _workspace

pytestmark = pytest.mark.unscoped_ok

PROJECT = EPISODE_PROJECT_FILENAME
RELEASED = Path(__file__).resolve().parent / "fixtures/project_compat/released"

every_link = pytest.mark.parametrize("name", HISTORY_FOLDERS)


def _link(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")


def _link_out(workspace: Path, name: str, *, relative: bool = False) -> Path:
    """Move ``workspace/name`` beside the workspace and leave a link to it; return its new place."""
    outside = workspace.parent / f"kept-{name.replace('/', '-')}"
    folder = workspace / name
    folder.rename(outside)
    _link(folder, Path(os.path.relpath(outside, folder.parent)) if relative else outside)
    return outside


def _bytes(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file()
    }


def _old_source(tmp_path: Path, release: str) -> Path:
    source = tmp_path / "source"
    shutil.copytree(RELEASED / release, source)
    return source


def _undo_text(project: Path) -> list[str]:
    ws = ProjectWorkspace.open(project)
    ws.undo()
    return [word.text for transcript in ws.project.transcripts for word in transcript.words]


@pytest.mark.parametrize("release", ["v0-1-6", "develop-2-27"])
@pytest.mark.parametrize("relative", [False, True])
@every_link
def test_an_upgrade_leaves_a_linked_history_alone_and_the_copy_owns_its_own(
    tmp_path: Path, release: str, relative: bool, name: str
) -> None:
    source = _old_source(tmp_path, release)
    plain = tmp_path / "plain"
    upgrade_workspace(source / PROJECT, plain)
    outside = _link_out(source, name, relative=relative)
    before = _bytes(outside)

    output = tmp_path / "deeper" / "out"
    upgrade_workspace(source / PROJECT, output)

    assert _bytes(outside) == before
    assert not (source / OBJECTS_DIRNAME).exists()
    assert all(owned_folder(output, folder) for folder in HISTORY_FOLDERS)
    assert _bytes(output / "history") == _bytes(plain / "history")

    undone = _undo_text(output / PROJECT)
    assert undone and _bytes(outside) == before, "editing the copy reached the source's history"
    assert _undo_text(source / PROJECT) == undone


@every_link
def test_an_upgrade_drops_a_history_link_that_leads_nowhere(tmp_path: Path, name: str) -> None:
    source = _old_source(tmp_path, "develop-2-27")
    outside = _link_out(source, name)
    outside.rename(tmp_path / "unplugged")
    output = tmp_path / "out"
    upgrade_workspace(source / PROJECT, output)
    assert owned_folder(output, name) is not None
    assert load_project(output / PROJECT).transcripts


def test_an_upgrade_refuses_a_history_link_to_a_folder_that_holds_the_output(
    tmp_path: Path,
) -> None:
    source = _old_source(tmp_path, "develop-2-27")
    shutil.rmtree(source / "history")
    _link(source / "history", tmp_path)
    with pytest.raises(CodedValueError) as refusal:
        upgrade_workspace(source / PROJECT, tmp_path / "out")
    assert refusal.value.code == "upgrade_source_invalid"
    assert [path.name for path in tmp_path.iterdir()] == ["source"]


def test_an_upgrade_through_linked_files_rewrites_only_the_copy(tmp_path: Path) -> None:
    source = _old_source(tmp_path, "develop-2-27")
    outside = tmp_path / "files"
    outside.mkdir()
    linked = [source / PROJECT, *sorted((source / "history").rglob("*.json"))]
    for number, path in enumerate(linked):
        kept = outside / f"{number}.json"
        path.rename(kept)
        _link(path, kept)
    before = _bytes(outside)
    upgrade_workspace(source / PROJECT, tmp_path / "out")
    assert _bytes(outside) == before


def test_an_upgrade_copies_a_json_file_that_is_not_a_snapshot(tmp_path: Path) -> None:
    source = _old_source(tmp_path, "develop-2-27")
    (source / "history" / "saved" / "notes.json").write_text("{}")
    upgrade_workspace(source / PROJECT, tmp_path / "out")
    assert (tmp_path / "out" / "history" / "saved" / "notes.json").read_text() == "{}"


@pytest.mark.parametrize("copy", [copy_relocated_workspace, copy_relocated_project])
@every_link
def test_a_duplicate_leaves_the_history_behind_and_never_reaches_it(
    tmp_path: Path, copy: Callable[[Path, Path], Path], name: str
) -> None:
    ws = _workspace(tmp_path)
    _edit(ws, 0)
    HistoryService(ws).save_snapshot("keep me")
    outside = _link_out(ws.path.parent, name)
    before, project_bytes = _bytes(outside), ws.path.read_bytes()

    copied = copy(ws.path, tmp_path / "copy")
    assert not os.path.lexists(copied.parent / "history")
    ProjectWorkspace.open(copied).save()

    assert _bytes(outside) == before
    assert ws.path.read_bytes() == project_bytes


def test_repointing_a_copy_replaces_a_linked_project_file(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    before = ws.path.read_bytes()
    copy = tmp_path / "copy"
    copy.mkdir()
    _link(copy / PROJECT, ws.path)
    rewrite_workspace_dir(copy / PROJECT, name="Copy")
    assert ws.path.read_bytes() == before
    assert json.loads((copy / PROJECT).read_text())["meta"]["name"] == "Copy"


@every_link
def test_the_sweep_deletes_nothing_when_history_is_a_link(tmp_path: Path, name: str) -> None:
    ws = _workspace(tmp_path)
    workspace = ws.path.parent
    HistoryService(ws).save_snapshot("keep me")
    for step in range(3):
        _edit(ws, step)
        ws.undo()
    outside = _link_out(workspace, name)
    before, blobs = _bytes(outside), _blobs(workspace)
    _age(workspace)
    assert sweep_objects(ws.path, ws.project.history) == SweepResult(0, 0, 0, 0)
    assert (_bytes(outside), _blobs(workspace)) == (before, blobs)

    # The drive that holds the history is unplugged: no snapshot can be read to keep its blobs.
    outside.rename(tmp_path / "unplugged")
    assert sweep_objects(ws.path, ws.project.history) == SweepResult(0, 0, 0, 0)
    assert _blobs(workspace) == blobs


def test_the_sweep_aborts_on_a_snapshot_file_link_that_leads_nowhere(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    workspace = ws.path.parent
    _edit(ws, 0)
    entry = ws.project.history.entries[0]
    snapshot = workspace / entry.snapshot_file
    snapshot.unlink()
    _link(snapshot, tmp_path / "unplugged.json")
    blobs = _blobs(workspace)
    _age(workspace)
    with pytest.raises(ObjectUnavailableError):
        sweep_objects(ws.path, ws.project.history)
    assert _blobs(workspace) == blobs


@pytest.mark.parametrize("name", ["history", "history/saved"])
def test_purging_a_saved_snapshot_leaves_a_linked_file(
    tmp_path: Path, name: str, caplog: pytest.LogCaptureFixture
) -> None:
    ws = _workspace(tmp_path)
    HistoryService(ws).save_snapshot("shared")
    (saved,) = ws.project.history.snapshots
    outside = _link_out(ws.path.parent, name)
    before = _bytes(outside)
    remove_saved_snapshot(ws.project, saved.id)
    assert _bytes(outside) == before
    assert "behind a linked history folder" in caplog.text


@pytest.mark.parametrize("name", ["history", "history/snapshots"])
def test_a_rollback_leaves_snapshots_another_project_wrote_to_a_shared_folder(
    tmp_path: Path, name: str
) -> None:
    ws = _workspace(tmp_path)
    _edit(ws, 0)
    outside = _link_out(ws.path.parent, name)
    checkpoint = take_history_checkpoint(
        ProjectStore(ws.path), ws.project, policy=HistoryRollbackPolicy.LOCKED_CALL
    )
    snapshots = outside if name.endswith("snapshots") else outside / "snapshots"
    stranger = snapshots / "0123456789ab.json"
    stranger.write_text("{}")
    roll_back_history(ws.project, checkpoint)
    assert stranger.exists()


def test_history_keeps_working_through_a_link(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    outside = _link_out(ws.path.parent, "history")
    _edit(ws, 0)
    _edit(ws, 1)
    assert list((outside / "snapshots").glob("*.json"))
    ws.undo()
    assert ProjectWorkspace.open(ws.path).project.transcripts[0].words[0].text == "word0"


def test_a_workspace_reached_through_a_link_owns_its_folders(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    alias = tmp_path / "alias"
    _link(alias, ws.path.parent)
    assert all(owned_folder(alias, name) for name in (*HISTORY_FOLDERS, OBJECTS_DIRNAME))
    assert load_project(alias / PROJECT).transcripts


def test_a_link_loop_is_not_an_owned_folder(tmp_path: Path) -> None:
    _link(tmp_path / OBJECTS_DIRNAME, tmp_path / OBJECTS_DIRNAME)
    assert owned_folder(tmp_path, OBJECTS_DIRNAME) is None
    with pytest.raises(ObjectUnavailableError):
        ObjectStore(tmp_path).put(b"x")
