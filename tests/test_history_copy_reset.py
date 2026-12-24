"""A project copied without all of its history still edits and undoes (#6580)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from history_helpers import snapshot_document
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord, load_project
from podcast_mcp.project.io import copy_relocated_workspace
from podcast_mcp.project.store import ProjectStore, WriteGrantKind, write_grant
from podcast_mcp.project.transcript_objects import referenced_objects
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HistoryService, TimelineService
from podcast_mcp.services.document.play import PlayRequest, PlayService
from podcast_mcp.util.coded_error import CodedValueError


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


def _drop_snapshot(project: Path, index: int) -> None:
    entry = load_project(project).history.entries[index]
    (project.parent / entry.snapshot_file).unlink()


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


def test_an_edit_records_after_the_current_steps_file_went_missing(minimal_project: Path) -> None:
    _chapter(minimal_project, "Intro")
    _chapter(minimal_project, "Two")
    _drop_snapshot(minimal_project, load_project(minimal_project).history.cursor)

    _chapter(minimal_project, "Three")
    _undo(minimal_project)

    assert _titles(minimal_project) == ["Intro", "Two"]


def test_undo_into_a_step_whose_file_is_missing_is_refused_in_words(
    minimal_project: Path,
) -> None:
    _chapter(minimal_project, "Intro")
    _chapter(minimal_project, "Two")
    history = load_project(minimal_project).history
    _drop_snapshot(minimal_project, history.cursor - 1)

    with pytest.raises(CodedValueError) as refused:
        _undo(minimal_project)

    assert refused.value.code == "history_step_missing"
    assert _titles(minimal_project) == ["Intro", "Two"]
    assert load_project(minimal_project).history.cursor == history.cursor


def test_the_host_route_answers_a_missing_step_with_its_code(minimal_project: Path) -> None:
    _chapter(minimal_project, "Intro")
    _chapter(minimal_project, "Two")
    history = load_project(minimal_project).history
    _drop_snapshot(minimal_project, history.cursor - 1)

    response = TestClient(create_app()).post(
        "/api/document/command",
        params={"path": str(minimal_project)},
        json={
            "type": "UndoHistory",
            "payload": {"expected_head_id": history.head_id()},
            "client_id": "tab",
            "role": "viewer",
            "client_seq": 1,
        },
    )

    assert response.status_code == 400, response.text
    assert response.headers["X-Sharecut-Error-Code"] == "history_step_missing"


def test_a_refused_jump_to_a_missing_step_leaves_the_cursor_and_later_steps(
    minimal_project: Path,
) -> None:
    _chapter(minimal_project, "Intro")
    _chapter(minimal_project, "Two")
    _drop_snapshot(minimal_project, 0)
    ws = ProjectWorkspace.open(minimal_project)
    cursor = ws.project.history.cursor
    steps = len(ws.project.history.entries)

    with pytest.raises(CodedValueError) as refused:
        HistoryService(ws).goto(0)

    assert refused.value.code == "history_step_missing"
    assert ws.project.history.cursor == cursor
    TimelineService(ws).add_chapter(9.0, "Three")
    assert len(load_project(minimal_project).history.entries) > steps
    assert _titles(minimal_project) == ["Intro", "Two", "Three"]


def _say(project: Path, word: str) -> None:
    def apply(p: EpisodeProject) -> None:
        said = TranscriptWord(text=word, start=0.0, end=0.4)
        p.transcripts = [Transcript(track_id="host", words=[said])]

    ProjectWorkspace.open(project).mutate("before say", "say", apply)


def _drop_words(project: Path, index: int) -> None:
    """Delete the word blobs that only the step at ``index`` names."""
    entries = load_project(project).history.entries
    step = snapshot_document(project.parent / entries[index].snapshot_file)
    current = json.loads(project.read_text())
    for sha256 in referenced_objects(step) - referenced_objects(current):
        (project.parent / "objects" / sha256).unlink()


@pytest.mark.parametrize("move", ["undo", "goto", "ab"])
def test_a_step_whose_words_are_gone_is_refused_before_anything_moves(
    minimal_project: Path, move: str
) -> None:
    for word in ("one", "two", "three"):
        _say(minimal_project, word)
    history = load_project(minimal_project).history
    _drop_words(minimal_project, history.cursor - 1)
    ws = ProjectWorkspace.open(minimal_project)

    with pytest.raises(CodedValueError) as refused:
        if move == "undo":
            HistoryService(ws).undo()
        elif move == "goto":
            HistoryService(ws).goto(history.cursor - 1)
        else:
            PlayService(ws).play_history_ab(
                history.cursor,
                history.cursor - 1,
                PlayRequest(source="mix", start_sec=0.0, end_sec=0.5),
                dry_run=True,
            )

    assert refused.value.code == "history_step_missing"
    after = load_project(minimal_project)
    assert after.history.cursor == history.cursor
    assert after.transcripts[0].words[0].text == "three"


def test_a_diff_against_a_missing_step_is_refused_in_words(minimal_project: Path) -> None:
    _chapter(minimal_project, "Intro")
    _chapter(minimal_project, "Two")
    _drop_snapshot(minimal_project, 0)

    with pytest.raises(CodedValueError) as refused:
        HistoryService(ProjectWorkspace.open(minimal_project)).diff(from_index=0, to_index=1)

    assert refused.value.code == "history_step_missing"


@pytest.mark.parametrize("view", ["listen", "review"])
def test_share_views_that_reload_from_disk_drop_a_missing_history(
    minimal_project: Path, tmp_path: Path, view: str
) -> None:
    from podcast_mcp.services.collaboration import listen_link
    from podcast_mcp.services.collaboration.review import ReviewService

    _chapter(minimal_project, "Intro")
    moved = tmp_path / "unzipped"
    shutil.copytree(minimal_project.parent, moved, ignore=shutil.ignore_patterns("history"))
    target = moved / minimal_project.name
    assert not load_project(target).history.is_empty()  # the file alone still lists steps
    ws = ProjectWorkspace.open(target)
    gone = tmp_path / "never-created"

    # Both reload the saved project into the workspace before deciding what to clean.
    if view == "listen":
        listen_link._clean_uncommitted(ws, "no-such-version", gone, None)  # type: ignore[arg-type]
    else:
        ReviewService(ws)._clean_uncommitted_media("no-such-version", gone, None)  # type: ignore[arg-type]

    assert ws.project.history.is_empty()
    _chapter(target, "Two")
    _undo(target)
    assert _titles(target) == ["Intro"]


@pytest.mark.parametrize("missing", ["before", "after", "out_of_range"])
def test_ab_play_against_a_missing_step_is_refused_before_anything_moves(
    minimal_project: Path, missing: str
) -> None:
    for title in ("Intro", "Two", "Three"):
        _chapter(minimal_project, title)
    cursor = load_project(minimal_project).history.cursor
    before, after = 1, cursor - 1
    if missing == "before":
        _drop_snapshot(minimal_project, before)
    elif missing == "after":
        _drop_snapshot(minimal_project, after)
    else:
        after = cursor + 5
    ws = ProjectWorkspace.open(minimal_project)

    with pytest.raises(CodedValueError) as refused:
        PlayService(ws).play_history_ab(
            before, after, PlayRequest(source="mix", start_sec=0.0, end_sec=0.5), dry_run=True
        )

    expected = "history_entry_not_found" if missing == "out_of_range" else "history_step_missing"
    assert refused.value.code == expected
    assert load_project(minimal_project).history.cursor == cursor
    assert _titles(minimal_project) == ["Intro", "Two", "Three"]
