"""A project copied without its history folder starts with an empty history (#6580)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from podcast_mcp.models import load_project
from podcast_mcp.project.io import copy_relocated_workspace
from podcast_mcp.project.store import ProjectStore, WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HistoryService, TimelineService


@pytest.fixture(autouse=True)
def _dispatcher_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _chapter(project: Path, title: str) -> None:
    at_time = float(len(load_project(project).chapters) + 1)
    TimelineService(ProjectWorkspace.open(project)).add_chapter(at_time, title)


def _titles(project: Path) -> list[str]:
    return [chapter.title for chapter in load_project(project).chapters]


def _undo(project: Path) -> None:
    HistoryService(ProjectWorkspace.open(project)).undo()


def test_a_duplicate_edits_and_undoes_without_the_history_folder(
    minimal_project: Path, tmp_path: Path
) -> None:
    _chapter(minimal_project, "Intro")
    _chapter(minimal_project, "Two")
    assert not load_project(minimal_project).history.is_empty()

    copy = copy_relocated_workspace(minimal_project, tmp_path / "copy")

    assert not (copy.parent / "history").exists()
    assert load_project(copy).history.is_empty()
    _chapter(copy, "Three")
    _undo(copy)
    assert _titles(copy) == ["Intro", "Two"]
    # The source keeps its own steps.
    _undo(minimal_project)
    assert _titles(minimal_project) == ["Intro"]


def test_a_project_file_moved_without_its_history_folder_still_edits(
    minimal_project: Path, tmp_path: Path
) -> None:
    _chapter(minimal_project, "Intro")
    _chapter(minimal_project, "Two")
    moved = tmp_path / "unzipped"
    shutil.copytree(minimal_project.parent, moved, ignore=shutil.ignore_patterns("history"))
    target = moved / minimal_project.name

    _chapter(target, "Three")
    _undo(target)
    assert _titles(target) == ["Intro", "Two"]


def test_a_history_link_to_a_missing_drive_keeps_the_history(
    minimal_project: Path, tmp_path: Path
) -> None:
    _chapter(minimal_project, "Intro")
    history = minimal_project.parent / "history"
    parked = tmp_path / "parked-history"
    shutil.move(history, parked)
    history.symlink_to(tmp_path / "unmounted-drive", target_is_directory=True)

    assert not load_project(minimal_project).history.is_empty()
    assert not ProjectStore(minimal_project).load().history.is_empty()
