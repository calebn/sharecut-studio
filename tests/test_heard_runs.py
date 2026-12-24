"""Captions and transcripts of an episode that repeats or reorders a part of a recording."""

from __future__ import annotations

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.timeline_ops import duplicate_segment, insert_gap, move_segment
from podcast_mcp.export.heard_runs import heard_word_runs, plays_out_of_order
from podcast_mcp.export.transcript import captions_match, timeline_utterances, utterances_to_srt
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.services.media.video_reframe import _timeline_caption_words
from ripple_helpers import ripple_cut

WORDS = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel"]


@pytest.fixture
def project(tmp_path) -> EpisodeProject:
    """One 30 s track that says a word every half second from 2 s on."""
    p = EpisodeProject.create("heard", str(tmp_path))
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            speaker="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=30.0),
        )
    ]
    p.timeline.clips = [
        Clip(id="c", track_id="host", source_start=0.0, source_end=30.0, timeline_start=0.0)
    ]
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text=text, start=2.0 + n / 2, end=2.4 + n / 2)
                for n, text in enumerate(WORDS)
            ],
        )
    ]
    return p


def _stretches(p: EpisodeProject) -> list[tuple[float, float, str]]:
    found = [
        (round(words[0].start, 3), round(words[-1].end, 3), " ".join(w.word.text for w in words))
        for _, words in heard_word_runs(p)
    ]
    turns = [
        (round(u.start, 3), round(u.end, 3), u.text)
        for u in timeline_utterances(p, load_defaults())
    ]
    assert turns == sorted(found)
    burned = [(round(w.start_sec, 3), w.text) for w in _timeline_caption_words(p)]
    assert burned == sorted(
        (round(w.start, 3), w.word.text) for _, words in heard_word_runs(p) for w in words
    )
    return sorted(found)


def test_a_copied_part_gets_its_own_captions_where_it_plays(project):
    duplicate_segment(project, 3.0, 4.0, 20.0, defaults=load_defaults())
    assert plays_out_of_order(project)
    assert _stretches(project) == [(2.0, 5.9, " ".join(WORDS)), (20.0, 20.9, "charlie delta")]
    srt = utterances_to_srt(project)
    assert "00:00:20,000 --> " in srt
    assert srt.count("charlie delta") == 2


def test_a_moved_part_is_captioned_at_its_new_place(project):
    move_segment(project, 3.0, 4.0, 20.0, defaults=load_defaults())
    assert _stretches(project) == [
        (2.0, 4.9, "alpha bravo echo foxtrot golf hotel"),
        (19.0, 19.9, "charlie delta"),
    ]


def test_no_caption_runs_on_over_a_part_put_in_its_middle(project):
    duplicate_segment(project, 2.0, 2.5, 4.0, defaults=load_defaults())
    assert _stretches(project) == [
        (2.0, 3.9, "alpha bravo charlie delta"),
        (4.0, 6.4, "alpha echo foxtrot golf hotel"),
    ]


def test_a_word_split_by_a_move_is_captioned_once_where_most_of_it_plays(project):
    move_segment(project, 3.1, 4.0, 20.0, defaults=load_defaults())
    texts = [text for _, _, text in _stretches(project)]
    assert texts == ["alpha bravo echo foxtrot golf hotel", "charlie delta"]


def test_an_episode_that_plays_forwards_keeps_its_runs(project):
    ripple_cut(project, 3.0, 3.5, use_inaudible_opt=False)
    insert_gap(project, 4.0, 0.5, defaults=load_defaults())
    assert not plays_out_of_order(project)
    ((_, words),) = heard_word_runs(project)
    assert [w.word.text for w in words] == [t for t in WORDS if t != "charlie"]


def test_a_word_without_length_on_a_clip_seam_is_captioned_once(project):
    project.transcripts[0].words.insert(4, TranscriptWord(text="um", start=3.9, end=3.9))
    insert_gap(project, 3.9, 0.3, defaults=load_defaults())
    duplicate_segment(project, 2.0, 2.45, 20.0, defaults=load_defaults())
    texts = " ".join(text for _, _, text in _stretches(project))
    assert texts.split().count("um") == 1


def test_a_word_without_length_on_a_healed_seam_stays_when_it_is_copied(project):
    """The part comes back to where it was, so two clips meet at the word with no gap."""
    project.transcripts[0].words.insert(4, TranscriptWord(text="um", start=3.95, end=3.95))
    move_segment(project, 3.95, 5.0, 20.0, defaults=load_defaults())
    move_segment(project, 18.95, 20.0, 3.95, defaults=load_defaults())
    duplicate_segment(project, 3.0, 4.5, 20.0, defaults=load_defaults())
    assert _stretches(project) == [
        (2.0, 5.9, "alpha bravo charlie delta um echo foxtrot golf hotel"),
        (20.0, 21.4, "charlie delta um echo"),
    ]


def test_a_retake_inside_a_sentence_keeps_its_own_caption(project):
    """Each recording on the lane plays forwards, so nothing about its captions changes."""
    take_a = [TranscriptWord(text=f"word{n}", start=n / 2, end=n / 2 + 0.4) for n in range(40)]
    project.sources = [SourceRecording(id="b", path="raw/b.wav", duration_sec=1.0)]
    project.transcripts = [
        Transcript(track_id="host", words=take_a),
        Transcript(
            track_id="host",
            source_id="b",
            words=[TranscriptWord(text="retake", start=0.1, end=0.4)],
        ),
    ]
    for hole in range(4, 36):
        at = hole / 2
        project.timeline.clips = [
            Clip(id="a", track_id="host", source_start=0, source_end=at, timeline_start=0),
            Clip(
                id="b",
                track_id="host",
                source_id="b",
                source_start=0,
                source_end=0.5,
                timeline_start=at,
            ),
            Clip(
                id="c",
                track_id="host",
                source_start=at + 0.5,
                source_end=30,
                timeline_start=at + 0.5,
            ),
        ]
        assert not plays_out_of_order(project)
        assert captions_match(utterances_to_srt(project), project), hole
