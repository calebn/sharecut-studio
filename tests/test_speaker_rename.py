"""What was set for a person by name stays theirs when their name is corrected."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.models import (
    EpisodeProject,
    SocialClipCandidate,
    SpeakerSplit,
    SpeakerTurnRecord,
    save_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.feed import FeedService
from podcast_mcp.services.document_sync import submit_host_document_command
from podcast_mcp.services.media._lower_third_name import lower_third_name
from video_fixtures import talk_project


class Episode:
    def __init__(self, folder: Path) -> None:
        self.path = folder / "episode.sharecut"
        project = talk_project()
        self.first, self.second = (track.id for track in project.tracks[:2])
        project.social_clip_candidates = [
            SocialClipCandidate(id="s", track_id=self.first, start=1.0, end=2.0, speaker="Ana")
        ]
        save_project(project, self.path)
        self.rename(self.first, "Ana")
        self.rename(self.second, "Ben")

    def send(self, command: str, **payload: Any) -> None:
        submit_host_document_command(self.path, command, payload)

    def rename(self, track_id: str, name: str) -> None:
        self.send("SetTrackMeta", track_id=track_id, speaker=name)

    @property
    def project(self) -> EpisodeProject:
        return ProjectWorkspace.open(self.path).project

    def listed(self) -> list[tuple[str, str]]:
        xml = FeedService(ProjectWorkspace.open(self.path)).present("item_xml")
        assert isinstance(xml, str)
        return re.findall(r'<podcast:person role="(\w+)"[^>]*>([^<]+)<', xml)

    def titles(self) -> list[str]:
        project = self.project
        return [lower_third_name(project, o) for o in project.timeline.program.overlays]


@pytest.fixture
def episode(tmp_path: Path) -> Episode:
    folder = tmp_path / "ep"
    folder.mkdir()
    return Episode(folder)


def test_the_podcast_listing_keeps_what_was_chosen_for_a_person(episode: Episode) -> None:
    episode.send("SetFeedField", key="item.person[Ben].exclude", value=True)
    episode.send("SetFeedField", key="item.person[Ana].role", value="host")
    assert episode.listed() == [("host", "Ana")]
    episode.rename(episode.first, "Anna")
    episode.rename(episode.second, "Ben Li")
    assert episode.listed() == [("host", "Anna")]
    assert sorted(episode.project.feed.pins) == [
        "item.person[Anna].role",
        "item.person[Ben Li].exclude",
    ]


def test_a_title_and_a_clip_show_the_new_name(episode: Episode) -> None:
    episode.send("AddOverlay", kind="lower_third", ref="Ana", start=1.0, end=2.0)
    assert episode.titles() == ["Ana"]
    episode.rename(episode.first, "Anna Reyes")
    assert episode.titles() == ["Anna Reyes"]
    assert episode.project.social_clip_candidates[0].speaker == "Anna Reyes"
    episode.rename(episode.first, "Anna")
    assert episode.titles() == ["Anna"]


def test_a_name_that_another_track_still_has_keeps_its_choices(episode: Episode) -> None:
    episode.rename(episode.second, "Ana")
    episode.send("SetFeedField", key="item.person[Ana].role", value="host")
    episode.send("AddOverlay", kind="lower_third", ref="Ana", start=1.0, end=2.0)
    episode.rename(episode.second, "Ben")
    assert episode.titles() == ["Ana"]
    assert ("host", "Ana") in episode.listed()
    assert ("host", "Ben") not in episode.listed()


def test_a_track_given_to_someone_else_leaves_the_choices_with_their_names(
    episode: Episode,
) -> None:
    """Two swapped microphones, put right one after the other."""
    episode.send("SetFeedField", key="item.person[Ana].exclude", value=True)
    episode.send("AddOverlay", kind="lower_third", ref="Ana", start=1.0, end=2.0)
    episode.rename(episode.first, "Ben")
    assert [name for _role, name in episode.listed()] == ["Ben"]
    episode.rename(episode.second, "Ana")
    assert [name for _role, name in episode.listed()] == ["Ben"]
    assert episode.titles() == ["Ana"]


def test_another_spelling_of_the_name_keeps_them_too(episode: Episode) -> None:
    episode.rename(episode.second, "ana")
    episode.send("SetFeedField", key="item.person[Ana].exclude", value=True)
    episode.rename(episode.first, "Bo")
    assert "Bo" in [name for _role, name in episode.listed()]


def test_undo_puts_the_choices_back(episode: Episode) -> None:
    episode.send("SetFeedField", key="item.person[Ana].role", value="host")
    episode.rename(episode.first, "Anna")
    episode.send("UndoHistory", expected_head_id=episode.project.history.head_id())
    assert ("host", "Ana") in episode.listed()


def test_a_split_lane_is_called_what_its_speaker_is(episode: Episode) -> None:
    def names() -> list[tuple[str, str | None]]:
        return [(track.label, track.speaker) for track in episode.project.tracks[:2]]

    def split(project: EpisodeProject) -> None:
        for number, track in enumerate(project.tracks[:2], start=1):
            track.label = track.speaker = f"Speaker {number}"
        turn = SpeakerTurnRecord(start_s=0.0, end_s=1.0, speakers=[episode.first], confidence=0.9)
        project.editorial.speaker_splits = [
            SpeakerSplit(
                id="split",
                media_path="raw/room.wav",
                lanes=[episode.first, episode.second],
                turns=[turn],
                crosstalk_mode="owner",
                backend="test",
                method="cluster",
            )
        ]

    # Before any split a track keeps its label.
    episode.send("SetTrackMeta", track_id=episode.first, label="Ana")
    episode.rename(episode.first, "Anna")
    assert names()[0] == ("Ana", "Anna")

    project = episode.project
    split(project)
    save_project(project, episode.path)
    episode.rename(episode.first, "Maya")
    assert names() == [("Maya", "Maya"), ("Speaker 2", "Speaker 2")]
    episode.send("UndoHistory", expected_head_id=episode.project.history.head_id())
    assert names()[0] == ("Speaker 1", "Speaker 1")
    # A label given by hand stays, also where the speaker is renamed again.
    episode.send("SetTrackMeta", track_id=episode.first, label="Desk mic")
    episode.rename(episode.first, "Maya")
    assert names()[0] == ("Desk mic", "Maya")
