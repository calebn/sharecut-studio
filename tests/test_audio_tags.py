"""The title and album that an exported file carries."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from feed_helpers import StubShow, complete_show, make_project, pin
from podcast_mcp.feed.audio_tags import audio_tags
from podcast_mcp.feed.model import ShowId, ShowSummary


class Shows:
    def __init__(self, *shows: StubShow) -> None:
        self._shows = {show.id: show for show in shows}

    def shows(self) -> Sequence[ShowSummary]:
        return [ShowSummary(id=show_id, title=show_id) for show_id in self._shows]

    def profile(self, show_id: ShowId) -> StubShow | None:
        return self._shows[show_id]


@pytest.fixture
def project(tmp_path: Path):
    return make_project(tmp_path)


def test_the_listing_names_the_file(project) -> None:
    project.feed.show_id = "long-river"
    project.feed.pins["item.title"] = pin("12: Nobody\0 asked\nthe river")
    assert audio_tags(project, Shows(complete_show())) == {
        "title": "12: Nobody asked the river",
        "album": "The Long River",
    }


def test_the_project_name_stands_in(project) -> None:
    named = {"title": project.name, "album": project.name}
    assert audio_tags(project, Shows()) == named
    # The only show on the computer may be another one's.
    assert audio_tags(project, Shows(complete_show())) == named
    project.feed.show_id = "long-river"
    assert audio_tags(project, Shows(StubShow())) == named


def test_a_show_that_cannot_be_read_fails_no_export(project) -> None:
    project.feed.show_id = "gone"
    assert audio_tags(project, Shows(complete_show()))["album"] == project.name
