"""Captions and transcripts of an episode that repeats or reorders a part of a recording."""

from __future__ import annotations

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.timeline_ops import duplicate_segment, insert_gap, move_segment
from podcast_mcp.engines.video_caption_text import columns
from podcast_mcp.engines.video_captions import default_caption_style
from podcast_mcp.export.heard_runs import heard_word_runs, turns_play_in_pieces
from podcast_mcp.export.transcript import (
    TRANSCRIPT_FORMATS,
    CaptionLimits,
    captions_match,
    combined_transcript_markdown,
    render_transcript_formats,
    timeline_utterances,
    utterances_to_srt,
)
from podcast_mcp.models import (
    Clip,
    ClipMuteRegion,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    SpeakerSplit,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.services.media.video_reframe import (
    _timeline_caption_words,
    program_caption_cues,
)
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
    assert turns_play_in_pieces(project)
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


def _captioned(p: EpisodeProject) -> list[str]:
    """The words of the burned-in captions, which are those of the caption file."""
    burned = [w.text for w in _timeline_caption_words(p)]
    file = [line for line in utterances_to_srt(p).splitlines() if line[:1].isalpha()]
    assert " ".join(file).split() == burned
    return burned


def test_a_muted_track_is_in_no_captions_and_no_transcript(project):
    project.tracks[0].muted = True
    assert _captioned(project) == []
    assert timeline_utterances(project, load_defaults()) == []
    assert timeline_utterances(project, load_defaults(), (0.0, 30.0)) == []


def test_captions_leave_out_words_that_are_mostly_muted(project):
    """charlie and delta are silent; echo loses its start, and a lowered golf is still heard."""
    project.clips[0].mute_regions = [
        ClipMuteRegion(start_s=2.95, end_s=4.1),
        ClipMuteRegion(start_s=5.0, end_s=5.4, gain_db=-12.0),
    ]
    project.transcripts[0].words[7].ignored = True
    assert _captioned(project) == ["alpha", "bravo", "echo", "foxtrot", "golf"]
    assert [len(words) for _, words in heard_word_runs(project)] == [2, 3]


def test_words_said_over_each_other_are_captioned_from_the_lane_that_plays_them(project):
    """The speaker is silent there; the lane for crosstalk plays charlie and delta, less a mute."""
    lane = project.tracks[0].model_copy(deep=True, update={"id": "both", "speaker": "Crosstalk"})
    ben = project.tracks[0].model_copy(deep=True, update={"id": "ben", "speaker": "Ben"})
    project.tracks += [ben, lane]
    [clip] = project.clips
    clip.mute_regions = [ClipMuteRegion(start_s=2.95, end_s=4.0)]
    rest = [ClipMuteRegion(start_s=0.0, end_s=2.95), ClipMuteRegion(start_s=4.0, end_s=30.0)]
    project.clips.append(
        clip.model_copy(update={"id": "x", "track_id": "both", "mute_regions": rest})
    )
    project.editorial.speaker_splits = [
        SpeakerSplit(
            id="s",
            media_path="raw/host.wav",
            lanes=["host", "ben"],
            crosstalk_mode="lane",
            crosstalk_lane="both",
            backend="x",
            method="cluster",
        )
    ]
    assert _captioned(project) == WORDS
    rest.append(ClipMuteRegion(start_s=3.45, end_s=4.0))
    assert _captioned(project) == [w for w in WORDS if w != "delta"]
    lane.muted = True
    assert _captioned(project) == [w for w in WORDS if w not in ("charlie", "delta")]


def test_a_mute_past_the_end_of_its_clip_silences_nothing_there(project):
    clip = project.clips[0]
    after = clip.model_copy(update={"id": "d", "source_start": 4.0, "timeline_start": 4.0})
    clip.source_end = 4.0
    clip.mute_regions = [ClipMuteRegion(start_s=3.5, end_s=5.0)]
    project.timeline.clips.append(after)
    assert _captioned(project) == [word for word in WORDS if word != "delta"]


def test_a_muted_word_with_a_gap_put_in_its_middle_stays_out(project):
    insert_gap(project, 3.2, 2.0, defaults=load_defaults())
    assert "charlie" in _captioned(project)
    project.tracks[0].muted = True
    assert _captioned(project) == []


def test_a_muted_track_without_clips_has_no_captions(project):
    project.clips.clear()
    assert _captioned(project) == WORDS
    project.tracks[0].muted = True
    assert _captioned(project) == []


def test_two_people_with_one_name_keep_their_own_captions(project):
    project.tracks.append(project.tracks[0].model_copy(update={"id": "guest"}))
    project.clips.append(project.clips[0].model_copy(update={"id": "g", "track_id": "guest"}))
    said = [
        TranscriptWord(text=text, start=2.1 + n / 2, end=2.5 + n / 2)
        for n, text in enumerate(["uno", "dos", "tres"])
    ]
    project.transcripts.append(Transcript(track_id="guest", words=said))
    cues = program_caption_cues(project, default_caption_style())
    assert [cue.text.split() for cue in cues] == [WORDS, ["uno", "dos", "tres"]]


def test_a_caption_file_has_no_spaces_between_chinese_letters(project):
    said = ["今天", "我们", "用", "iPhone", "来", "谈谈", "New", "York"]
    for word, text in zip(project.transcripts[0].words, said, strict=True):
        word.text = text
    assert "\n今天我们用 iPhone 来谈谈 New York\n" in utterances_to_srt(project)
    for room in (4, 8, 42):
        srt = utterances_to_srt(project, limits=CaptionLimits(max_chars_per_line=room))
        assert captions_match(srt, project), srt
    assert max(map(columns, srt.splitlines()[2::4])) <= 42
    project.transcripts[0].words[1].text = "你们"
    assert not captions_match(srt, project)


def test_a_word_split_by_a_move_is_captioned_once_where_most_of_it_plays(project):
    move_segment(project, 3.1, 4.0, 20.0, defaults=load_defaults())
    texts = [text for _, _, text in _stretches(project)]
    assert texts == ["alpha bravo echo foxtrot golf hotel", "charlie delta"]


def test_an_episode_that_plays_forwards_keeps_its_runs(project):
    ripple_cut(project, 3.0, 3.5, use_inaudible_opt=False)
    insert_gap(project, 4.0, 0.5, defaults=load_defaults())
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
        assert not turns_play_in_pieces(project)
        assert captions_match(utterances_to_srt(project), project), hole


def test_a_word_cut_in_two_whose_halves_play_at_other_times_is_said_once(project):
    """The second half of the recording was dragged over the first, which cuts a word in two."""
    first, second = project.timeline.clips[0], project.timeline.clips[0].model_copy(deep=True)
    first.source_end = 4.25  # "echo" goes from 4.0 to 4.4
    second.id, second.source_start, second.timeline_start = "d", 4.25, 1.0
    project.timeline.clips = [first, second]
    found = {
        word.word.text: (round(word.start, 3), round(word.end, 3))
        for _, words in heard_word_runs(project)
        for word in words
    }
    assert found["echo"] == (4.0, 4.25)
    assert found["foxtrot"] == (1.25, 1.65)
    assert len(found) == len(WORDS) == len(_timeline_caption_words(project))


def test_captions_work_with_a_part_copied_over_the_words_it_comes_from(project):
    """A repeat elsewhere and a word whose halves play the other way round, as one more drag
    makes it: captions refused the whole show."""
    clip = project.timeline.clips[0]
    first, second, copy = (clip.model_copy(deep=True) for _ in range(3))
    first.source_end = 4.25
    second.id, second.source_start, second.timeline_start = "d", 4.25, 1.0
    copy.id, copy.source_start, copy.source_end, copy.timeline_start = "e", 3.0, 4.0, 40.0
    project.timeline.clips = [first, second, copy]
    words = _timeline_caption_words(project)
    assert all(word.start_sec < word.end_sec < word.start_sec + 1 for word in words)
    assert sorted(word.text for word in words) == sorted([*WORDS, "charlie", "delta"])


def test_a_word_across_two_clips_that_blend_into_each_other_stays_whole(project):
    first, second = project.timeline.clips[0], project.timeline.clips[0].model_copy(deep=True)
    first.source_end = 4.2
    second.id, second.source_start, second.timeline_start = "d", 4.2, 4.16
    project.timeline.clips = [first, second]
    assert _stretches(project) == [(2.0, 5.86, " ".join(WORDS))]


def test_a_pause_that_was_put_in_ends_the_caption(project) -> None:
    insert_gap(project, 3.0, 3.0, defaults=load_defaults())
    srt = utterances_to_srt(project)
    assert "00:00:02,000 --> 00:00:03,000\nalpha bravo\n" in srt
    assert "00:00:06,000 --> " in srt
    assert srt.split("00:00:06,000 --> ")[1].splitlines()[1].startswith("charlie delta")
    assert captions_match(srt, project)


def test_a_turn_ends_where_a_part_of_someone_else_was_put_in(project) -> None:
    said = _turns(project)
    assert said == [(2.0, " ".join(WORDS))]
    insert_gap(project, 3.0, 3.0, defaults=load_defaults())
    assert _turns(project) == [(2.0, "alpha bravo"), (6.0, " ".join(WORDS[2:]))]
    markdown = combined_transcript_markdown(project, load_defaults())
    assert "**Host** [0:06]: charlie delta" in markdown


def test_a_short_pause_that_was_put_in_keeps_the_turn(project) -> None:
    insert_gap(project, 3.0, 0.5, defaults=load_defaults())
    assert _turns(project) == [(2.0, " ".join(WORDS))]


def _turns(project: EpisodeProject) -> list[tuple[float, str]]:
    return [(u.start, u.text) for u in timeline_utterances(project, load_defaults())]


@pytest.mark.parametrize("fmt", TRANSCRIPT_FORMATS)
def test_no_transcript_file_reads_out_what_is_muted(tmp_path, fmt):
    project = EpisodeProject.create("Show", str(tmp_path))
    for track_id, said in (("host", "My number is SECRET today"), ("guest", "Private remark here")):
        media = MediaAsset(path=f"{track_id}.wav", duration_sec=30)
        project.tracks.append(Track(id=track_id, label=track_id, media=media))
        project.clips.append(
            Clip(id=track_id, track_id=track_id, source_start=0, source_end=30, timeline_start=0)
        )
        words = [
            TranscriptWord(text=text, start=1 + n * 0.4, end=1.3 + n * 0.4)
            for n, text in enumerate(said.split())
        ]
        project.transcripts.append(Transcript(track_id=track_id, words=words))
    (heard,) = render_transcript_formats(project, {}, [fmt]).values()
    assert "SECRET" in heard and "Private" in heard
    project.transcripts[0].words[3].ignored = True
    project.tracks[1].muted = True
    (left,) = render_transcript_formats(project, {}, [fmt]).values()
    assert "My number is today" in " ".join(left.split())
    assert "SECRET" not in left and "Private" not in left
