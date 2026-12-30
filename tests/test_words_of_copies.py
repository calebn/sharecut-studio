"""The Script keeps a word for as long as any copy of its audio plays (#1449)."""

from __future__ import annotations

from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.timeline_ops import copy_segment, duplicate_segment, paste_segment
from podcast_mcp.models import EditMode, EpisodeProject, load_project, save_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService, TimelineService
from ripple_restore_helpers import WORDS, build

_ALL = [word for word, _, _ in WORDS]


def _words(project: EpisodeProject) -> list[str]:
    return [word.text for word in project.transcripts[0].words]


@pytest.fixture(autouse=True)
def _dispatcher_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return save_project(build(tmp_path))


def _cut(path: Path, start: float, end: float, mode: EditMode = EditMode.RIPPLE) -> list[str]:
    service = EditService(ProjectWorkspace.open(path))
    service.cut_range(start, end, mode=mode, track_ids=["host", "guest"], use_inaudible_opt=False)
    return _words(load_project(path))


@pytest.mark.parametrize("paste", list(EditMode))
@pytest.mark.parametrize("at", [0.0, 5.0])
def test_a_part_cut_and_pasted_elsewhere_brings_its_words_along(
    path: Path, at: float, paste: EditMode
) -> None:
    clipboard = TimelineService(ProjectWorkspace.open(path)).copy_segment(2.5, 3.8).model_dump()
    assert _cut(path, 2.5, 3.8) == [word for word in _ALL if word != "uh"]
    TimelineService(ProjectWorkspace.open(path)).paste_segment(
        at, clipboard["duration"], clipboard["extracts"], mode=paste
    )
    assert "uh" in _words(load_project(path))


def test_a_part_pasted_over_itself_keeps_its_words(tmp_path: Path) -> None:
    project = build(tmp_path)
    copied = copy_segment(project, 2.5, 5.0)
    paste_segment(
        project,
        2.5,
        copied["duration"],
        copied["extracts"],
        mode=EditMode.GAP,
        defaults=load_defaults(),
    )
    assert _words(project) == _ALL


def test_a_paste_over_a_line_takes_its_words(tmp_path: Path) -> None:
    project = build(tmp_path)
    copied = copy_segment(project, 7.0, 8.0)
    paste_segment(
        project,
        3.8,
        copied["duration"],
        copied["extracts"],
        mode=EditMode.GAP,
        defaults=load_defaults(),
    )
    assert _words(project) == [word for word in _ALL if word != "gamma"]


@pytest.mark.parametrize("mode", list(EditMode))
def test_a_line_leaves_the_script_with_its_last_copy(path: Path, mode: EditMode) -> None:
    project = load_project(path)
    duplicate_segment(project, 3.8, 5.0, 0.0, defaults=load_defaults())
    save_project(project)
    assert _cut(path, 0.0, 1.2, mode) == _ALL
    original = 5.0 if mode is EditMode.GAP else 3.8
    assert _cut(path, original, original + 1.2, mode) == [w for w in _ALL if w != "gamma"]


def test_words_follow_moves_skips_take_along_when_staying_on_same_track(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.edits import handed_words

    project = build(tmp_path)
    clip = project.clips[-1]
    called = False

    def fail_take_along(*_args, **_kwargs):
        nonlocal called
        called = True
        return set()

    monkeypatch.setattr(handed_words, "_take_along", fail_take_along)
    before_words = _words(project)

    TimelineService(ProjectWorkspace.open(save_project(project))).move_clips(
        [
            {
                "clip_id": clip.id,
                "track_id": clip.track_id,
                "timeline_start": clip.timeline_start + 1.0,
            }
        ]
    )
    assert called is False
    assert _words(load_project(project.workspace_path() / "episode.sharecut")) == before_words
