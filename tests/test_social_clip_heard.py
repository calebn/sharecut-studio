"""A social clip is published with the words it plays now, by the person who says them."""

from __future__ import annotations

import re

import pytest

from late_view import Show
from podcast_mcp.clips.heard import clips_as_heard
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.speaker_split import (
    LaneSpanMove,
    SplitMediaIdentity,
    move_lane_span,
    split_track_by_speaker,
)
from podcast_mcp.engines.speaker_split import SpeakerAttribution, SpeakerTurn
from podcast_mcp.models import (
    EpisodeProject,
    SocialClipCandidate,
    SpeakerSplitCrosstalk,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.collaboration.guest_insight_ops import guest_social_clip_view
from podcast_mcp.services.document import ClipService
from podcast_mcp.services.document.feed import FeedService
from podcast_mcp.services.document_sync.projection_mapper import social_clips_for_view
from test_speaker_split_restore import _split, project

__all__ = ["project"]

SAID = "Why is this the secret mistake everybody makes?"


@pytest.fixture
def show(minimal_project) -> Show:
    made = Show(minimal_project)
    words = [
        TranscriptWord(text=text, start=2.0 + at, end=2.6 + at)
        for at, text in enumerate(SAID.split())
    ]
    ws = made.sync.ws

    def add(project: EpisodeProject) -> None:
        project.transcripts = [Transcript(track_id="host", words=words)]
        project.social_clip_candidates = [
            SocialClipCandidate(
                id=name,
                track_id="host",
                start=1.0,
                end=15.0,
                title_suggestion=title,
                caption_suggestion=SAID,
                transcript_excerpt=SAID,
                approved=True,
                review_required=False,
            )
            for name, title in (("found", SAID), ("named", "The secret"))
        ]

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before clips", "after clips", add)
    return made


def _shown(show: Show) -> list[tuple[str | None, ...]]:
    """The title of the found clip, then of the named one, wherever they are read."""
    ws = ProjectWorkspace.open(show.sync.ws.project.workspace_path() / "episode.sharecut")
    guest = guest_social_clip_view(ws, approved=None, review_required=None)["clips"]
    feed = re.findall(r"<podcast:soundbite[^>]*>(.*?)<", FeedService(ws).present("item_xml"))
    listed = ClipService(ws).list()
    assert {clip["caption_suggestion"] for clip in guest} == {listed[0].caption_suggestion}
    assert {clip["transcript_excerpt"] for clip in guest} == {listed[0].transcript_excerpt}
    return [
        tuple(clip["title_suggestion"] for clip in guest),
        tuple(feed),
        tuple(clip.title_suggestion for clip in listed),
        tuple(row["title_suggestion"] for row in social_clips_for_view(ws.project)),
    ]


def test_a_found_clip_drops_words_that_were_cut_or_muted(show: Show) -> None:
    assert _shown(show) == [(SAID, "The secret")] * 4
    show.send(
        "SetTranscriptWordsIgnored",
        {"track_id": "host", "start_word_index": 4, "end_word_index": 5, "ignored": True},
    )
    assert _shown(show) == [("Why is this the everybody makes?", "The secret")] * 4
    show.send("CorrectTranscriptWord", {"track_id": "host", "word_index": 6, "text": "somebody"})
    assert _shown(show) == [("Why is this the somebody makes?", "The secret")] * 4


def test_a_title_written_after_a_cut_stays_as_written(show: Show) -> None:
    ignored = {"track_id": "host", "start_word_index": 4, "end_word_index": 5, "ignored": True}
    show.send("SetTranscriptWordsIgnored", ignored)
    heard = "Why is this the everybody makes?"
    show.send("UpdateSocialClipDetails", {"id": "found", "title": SAID})
    assert _shown(show) == [(SAID, "The secret")] * 4
    show.send("SetTranscriptWordsIgnored", ignored | {"ignored": False})
    assert _shown(show) == [(SAID, "The secret")] * 4
    show.send("UpdateSocialClipDetails", {"id": "named", "title": heard})
    assert _shown(show) == [(SAID, heard)] * 4


def _clip(name: str, start: float, end: float, excerpt: str | None) -> SocialClipCandidate:
    return SocialClipCandidate(
        id=name,
        track_id="room",
        start=start,
        end=end,
        speaker="Ana" if excerpt else None,
        transcript_excerpt=excerpt,
    )


def test_a_split_by_speaker_gives_a_clip_to_who_says_it(project: EpisodeProject) -> None:
    project.social_clip_candidates = [
        _clip("ana", 0.5, 4.5, "ann ate"),
        _clip("ben", 3.0, 9.0, "ate ben bit"),
        _clip("made by hand", 5.0, 9.0, None),
    ]
    _split(project)

    def owners() -> list[tuple[str, str | None]]:
        return [(clip.track_id, clip.speaker) for clip in project.social_clip_candidates]

    ana, ben = (project.track_by_id(lane).speaker for lane in ("room", "room_ben"))
    assert owners() == [("room", ana), ("room_ben", ben), ("room", None)]
    move_lane_span(
        project,
        LaneSpanMove(from_lane="room_ben", to_lane="room", source_start=4.0, source_end=10.0),
        defaults=load_defaults(),
    )
    assert owners()[1] == ("room", ana)


@pytest.mark.parametrize("mode", ["owner", "both", "lane"])
def test_words_said_over_each_other_stay_with_their_clip(
    project: EpisodeProject, mode: SpeakerSplitCrosstalk
) -> None:
    project.social_clip_candidates = [_clip("both", 3.2, 5.5, "ate ben")]
    media = project.tracks[0].media
    assert media is not None
    turns = (
        SpeakerTurn(0.0, 3.0, (0,), 0.9),
        SpeakerTurn(3.0, 6.0, (1, 0), 0.9),
        SpeakerTurn(6.0, 10.0, (1,), 0.9),
    )
    split_track_by_speaker(
        project,
        "room",
        SpeakerAttribution(2, 10.0, turns, "test", "cluster"),
        media_identity=SplitMediaIdentity.capture(media),
        names=["Ana", "Ben"],
        crosstalk_mode=mode,
    )
    (clip,) = clips_as_heard(project, project.social_clip_candidates)
    assert (clip.track_id, clip.speaker, clip.transcript_excerpt) == ("room_ben", "Ben", "ate ben")


def test_a_split_leaves_out_words_that_are_not_heard(project: EpisodeProject) -> None:
    project.social_clip_candidates = [_clip("ana", 0.5, 4.9, "ann ate ben")]
    for word in project.transcripts[0].words[:2]:
        word.ignored = True
    _split(project)
    (clip,) = clips_as_heard(project, project.social_clip_candidates)
    assert (clip.track_id, clip.transcript_excerpt) == ("room_ben", "ben")


def test_a_title_of_the_clips_own_words_goes_on_following_them(show: Show) -> None:
    show.send("UpdateSocialClipDetails", {"id": "named", "title": SAID})
    ignored = {"track_id": "host", "start_word_index": 4, "end_word_index": 5, "ignored": True}
    show.send("SetTranscriptWordsIgnored", ignored)
    assert _shown(show) == [("Why is this the everybody makes?",) * 2] * 4
