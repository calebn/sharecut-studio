from __future__ import annotations

import pytest

from podcast_mcp.edits.chapters import (
    add_chapter,
    delete_chapter,
    has_chapter_at,
    list_chapters,
    remove_chapter,
    update_chapter,
)
from podcast_mcp.models import ChapterMarker, EpisodeProject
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


def test_has_chapter_at_matches_title_and_time_within_a_millisecond():
    project = EpisodeProject.create("chapters", "/tmp/ws")
    add_chapter(project, 2.0, "Caf\u00e9 open")
    assert has_chapter_at(project, "Caf\u00e9 open", 2.0)
    assert has_chapter_at(project, " CAFE\u0301 OPEN ", 2.001)
    assert has_chapter_at(project, "Caf\u00e9 open", 1.999)
    assert not has_chapter_at(project, "Caf\u00e9 open", 2.0011)
    assert not has_chapter_at(project, "Other", 2.0)
    assert has_chapter_at(project, "Caf\u00e9 open", 2.0009)
    assert not has_chapter_at(project, "Caf\u00e9 open", 2.0015)


def test_a_title_key_folds_case_the_full_way() -> None:
    project = EpisodeProject.create("fold", "/tmp/ws3")
    add_chapter(project, 2.0, "Stra\u00dfe")
    assert has_chapter_at(project, "STRASSE", 2.0)


def test_add_refuses_blank_title_with_chapter_title_required() -> None:
    project = EpisodeProject.create("blank", "/tmp/ws4")
    with pytest.raises(CodedValueError) as caught:
        add_chapter(project, 5.0, "   ")
    assert caught.value.code == "chapter_title_required"
    assert str(caught.value) == "A chapter needs a title"
    assert project.chapters == []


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
