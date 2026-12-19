from __future__ import annotations

from pathlib import Path

import pytest
from tests.video_fixtures import cut_shots, talk_project

from podcast_mcp.models import EpisodeProject, Program, Shot, load_project, save_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from ripple_helpers import ripple_cut

WINDOW = 12.0
WORD = (450.1, 450.4)


@pytest.fixture(autouse=True)
def _dispatcher_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _saved(root: Path, project: EpisodeProject) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    project.meta.workspace_dir = str(root.resolve())
    return save_project(project)


def _pair(tmp_path: Path, shots: list[Shot] | None = None) -> tuple[Path, Path]:
    return (
        _saved(tmp_path / "auto", talk_project(shots)),
        _saved(tmp_path / "manual", talk_project(shots, enabled=False)),
    )


def _cut(path: Path, start: float, end: float) -> None:
    ProjectWorkspace.open(path).mutate(
        "before cut", "after cut", lambda p: ripple_cut(p, start, end, use_inaudible_opt=False)
    )


def _program(path: Path) -> Program:
    return load_project(path).timeline.program


def _outside(program: Program, lo: float, hi: float) -> list[Shot]:
    return [s for s in program.shots if s.end <= lo or s.start >= hi]


def _assert_one_window(got: Program, ref: Program, seam: float) -> None:
    lo, hi = seam - WINDOW, seam + WINDOW
    assert _outside(got, lo, hi) == _outside(ref, lo, hi)
    changed = [s for s in got.shots if s not in ref.shots]
    assert changed
    assert all(s.start < hi and s.end > lo for s in changed)


def test_an_edit_that_changes_nothing_adds_no_history_entry(tmp_path: Path) -> None:
    path = _saved(tmp_path, talk_project())
    ws = ProjectWorkspace.open(path)
    ws.mutate("before seed", "after seed", lambda p: None)
    history = load_project(path).history
    entries, head = len(history.entries), history.head_id()

    ws.mutate("before noop", "after noop", lambda p: None)

    def same_shots(project: EpisodeProject) -> None:
        project.timeline.program.shots = [s.model_copy() for s in project.timeline.program.shots]

    ws.mutate("before same", "after same", same_shots)
    history = load_project(path).history
    assert (len(history.entries), history.head_id()) == (entries, head)


def test_a_one_word_cut_re_cuts_only_the_window_around_it(tmp_path: Path) -> None:
    auto, manual = _pair(tmp_path)
    _cut(auto, *WORD)
    _cut(manual, *WORD)
    _assert_one_window(_program(auto), _program(manual), WORD[0])


def test_a_program_hole_far_from_the_cut_stays_empty(tmp_path: Path) -> None:
    shots = cut_shots(0.0, 100.0, 6.0, ("camA", "camB")) + cut_shots(
        130.0, 590.0, 6.0, ("camB", "camA")
    )
    shots = [s.model_copy(update={"id": f"shot-{i + 1:04d}"}) for i, s in enumerate(shots)]
    auto, manual = _pair(tmp_path, shots)
    _cut(auto, *WORD)
    _cut(manual, *WORD)
    got = _program(auto)
    assert not [s for s in got.shots if s.start < 130.0 and s.end > 100.0]
    _assert_one_window(got, _program(manual), WORD[0])


def test_the_cut_and_its_re_cut_are_one_undo_step(tmp_path: Path) -> None:
    auto, manual = _pair(tmp_path)
    before = _program(auto).model_dump_json()
    _cut(auto, *WORD)
    _cut(manual, *WORD)
    after = _program(auto).model_dump_json()
    assert _program(auto).shots != _program(manual).shots

    ProjectWorkspace.open(auto).undo()
    assert _program(auto).model_dump_json() == before
    ProjectWorkspace.open(auto).redo()
    assert _program(auto).model_dump_json() == after
