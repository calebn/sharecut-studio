from __future__ import annotations

import pytest

from podcast_mcp.edits.chapters import (
    add_chapter,
    delete_chapter,
    list_chapters,
    remove_chapter,
    update_chapter,
)
from podcast_mcp.edits.pending_ops import propose_chapter
from podcast_mcp.models import ChapterMarker, EpisodeProject
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_host_command_result
from podcast_mcp.util.coded_error import CodedValueError


def test_chapter_add_list_remove():
    project = EpisodeProject.create("chapters", "/tmp/ws")
    ch1 = add_chapter(project, 30.0, "Intro")
    add_chapter(project, 10.0, "Cold open")
    assert ch1.title == "Intro"
    chapters = list_chapters(project)
    assert [c.title for c in chapters] == ["Cold open", "Intro"]
    assert remove_chapter(project, "Intro") is True
    assert remove_chapter(project, "missing") is False
    assert [c.title for c in list_chapters(project)] == ["Cold open"]


def test_chapter_update_and_delete_by_time_title():
    project = EpisodeProject.create("chapters2", "/tmp/ws2")
    add_chapter(project, 10.0, "A")
    add_chapter(project, 20.0, "B")
    updated = update_chapter(project, 10.0, "A", time=12.5, title="A'")
    assert updated.time == 12.5
    assert updated.title == "A'"
    assert [c.title for c in list_chapters(project)] == ["A'", "B"]
    assert delete_chapter(project, 12.5, "A'") is True
    assert [c.title for c in list_chapters(project)] == ["B"]


def test_add_refuses_blank_title_with_chapter_title_required() -> None:
    project = EpisodeProject.create("blank", "/tmp/ws4")
    for blank in ("   ", "\u200b\u2060\u00ad", " \u200b \u00ad "):
        with pytest.raises(CodedValueError) as caught:
            add_chapter(project, 5.0, blank)
        assert caught.value.code == "chapter_title_required"
        assert str(caught.value) == "A chapter needs a title"
        with pytest.raises(CodedValueError) as staged:
            propose_chapter(project, time=5.0, title=blank)
        assert staged.value.code == "chapter_title_required"
        assert str(staged.value) == "A chapter needs a title"
    assert project.chapters == []
    assert project.edit_decisions == []
    added = add_chapter(project, 5.0, "\u200bIntro\u00ad")
    assert added.title == "Intro"


def test_add_refuses_taken_second() -> None:
    project = EpisodeProject.create("taken", "/tmp/ws5")
    add_chapter(project, 12.3, "Intro")
    with pytest.raises(CodedValueError) as caught:
        add_chapter(project, 12.9, "Second")
    assert caught.value.code == "chapter_time_taken"
    assert str(caught.value) == "Intro already starts at 0:12"
    assert [c.title for c in project.chapters] == ["Intro"]


def test_add_allows_the_next_printed_second() -> None:
    project = EpisodeProject.create("next", "/tmp/ws6")
    add_chapter(project, 12.3, "Intro")
    add_chapter(project, 12.95, "Next")
    assert [c.title for c in project.chapters] == ["Intro", "Next"]


def test_delete_is_never_refused_in_a_legacy_pair() -> None:
    project = EpisodeProject.create("legacy", "/tmp/ws7")
    project.chapters = [ChapterMarker(time=900.2, title="A"), ChapterMarker(time=900.7, title="B")]
    assert delete_chapter(project, 900.7, "B") is True
    assert [c.title for c in project.chapters] == ["A"]


def test_a_time_of_exactly_1e12_is_accepted(tmp_path) -> None:
    project = EpisodeProject.create("limit", str(tmp_path))
    add_chapter(project, 1e12, "Far")
    update_chapter(project, 1e12, "Far", time=1e12, title="Farther")
    assert [(c.time, c.title) for c in project.chapters] == [(1e12, "Farther")]


@pytest.mark.parametrize("huge", [1e308, 1e12 + 1])
def test_add_update_and_propose_refuse_a_time_over_the_limit_with_invalid_chapter(
    tmp_path, huge: float
) -> None:
    project = EpisodeProject.create("huge", str(tmp_path / "domain"))
    add_chapter(project, 5.0, "Intro")
    for write in (
        lambda: add_chapter(project, huge, "Later"),
        lambda: update_chapter(project, 5.0, "Intro", time=huge, title="Intro"),
        lambda: propose_chapter(project, time=huge, title="Later"),
    ):
        with pytest.raises(CodedValueError) as caught:
            write()
        assert caught.value.code == "invalid_chapter"
        assert str(caught.value) == "chapter time must be at most 1e12 seconds"
    assert [(c.time, c.title) for c in project.chapters] == [(5.0, "Intro")]
    assert project.edit_decisions == []

    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(tmp_path / "episode", "huge")
        ws.mutate("before seed", "after seed", lambda p: add_chapter(p, 5.0, "Intro"))
    path = str(ws.path)
    before = ws.path.read_bytes()
    history = len(ProjectWorkspace.open(path).project.history.entries)
    for command, payload in (
        ("AddChapter", {"time": huge, "title": "Later"}),
        ("UpdateChapter", {"old_time": 5.0, "old_title": "Intro", "time": huge, "title": "Intro"}),
        ("ProposeChapter", {"time": huge, "title": "Later"}),
    ):
        with pytest.raises(CodedValueError) as caught:
            submit_host_command_result(path, command, payload)
        assert caught.value.code == "invalid_chapter"
    assert ws.path.read_bytes() == before
    assert len(ProjectWorkspace.open(path).project.history.entries) == history
