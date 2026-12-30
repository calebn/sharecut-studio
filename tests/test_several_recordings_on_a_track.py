"""A guest who rejoined, or who recorded a line again, has several files on one track.

Each file counts its own seconds, so a cut, a caption or a word list has to ask the file that
plays, not the track's first one.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.audition_context import AuditionOptions, build_audition_context
from podcast_mcp.edits.inaudible_cuts import optimize_timeline_cut_range
from podcast_mcp.edits.timeline_ops import plan_shorten_word_gaps
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.export.transcript import CaptionLimits, _timeline_cues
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
from ripple_helpers import shorten_gaps


def _words(prefix: str, starts: list[float], length: float = 0.4) -> list[TranscriptWord]:
    return [
        TranscriptWord(text=f"{prefix}{i}", start=at, end=at + length)
        for i, at in enumerate(starts)
    ]


def _episode(
    folder: Path, first: list[TranscriptWord], second: list[TranscriptWord], *clips: Clip
) -> EpisodeProject:
    project = EpisodeProject.create("two-files", folder)
    project.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/first.wav", duration_sec=30.0),
        )
    )
    project.sources.append(SourceRecording(id="second", path="raw/second.wav", duration_sec=10.0))
    project.clips = list(clips)
    project.transcripts = [
        Transcript(track_id="guest", words=first),
        Transcript(track_id="guest", source_id="second", words=second),
    ]
    return project


def _clip(name: str, source: str | None, start: float, end: float, at: float) -> Clip:
    return Clip(
        id=name,
        track_id="guest",
        source_id=source,
        source_start=start,
        source_end=end,
        timeline_start=at,
    )


@pytest.fixture
def rejoined(tmp_path: Path) -> EpisodeProject:
    """The first file talks all through the seconds in which the second one is quiet."""
    return _episode(
        tmp_path,
        _words("a", [0.35 + i * 0.5 for i in range(58)]),
        _words("b", [0.5, 1.2, 6.0, 6.7, 7.5]),
        _clip("one", None, 0.0, 30.0, 0.0),
        _clip("two", "second", 0.0, 10.0, 40.0),
    )


def _heard(project: EpisodeProject) -> list[str]:
    st = SessionTimeline(project)
    return [
        word.text
        for transcript in project.transcripts
        for word in transcript.words
        if st.map_selected_source_span("guest", transcript.source_id, word.start, word.end)
    ]


def test_shortened_pauses_leave_the_other_files_words(rejoined: EpisodeProject) -> None:
    before = _heard(rejoined)

    shorten_gaps(rejoined, 0.6, use_inaudible_opt=False)

    assert _heard(rejoined) == before
    # 1.6 to 6.0 of the second file was the only long pause; it plays 0.6 s of it now.
    assert sum(c.source_end - c.source_start for c in rejoined.clips) == pytest.approx(40 - 3.8)


def test_a_cut_snaps_to_the_words_of_the_file_that_plays(rejoined: EpisodeProject) -> None:
    # Just around "b3" (6.7 to 7.1 of the second file); the first one has a word from 6.35 to 6.75.
    cut = optimize_timeline_cut_range(
        rejoined, "guest", 46.69, 47.12, force_enabled=True, defaults=load_defaults()
    )

    assert cut.mode == "vocal_transcript_guided"
    assert (cut.start, cut.end) == pytest.approx((46.7, 47.1))


def test_shortened_pauses_of_a_line_on_another_track_leave_the_first_file_alone(
    rejoined: EpisodeProject,
) -> None:
    rejoined.tracks.append(
        Track(id="spare", label="Spare", role=TrackRole.DIALOGUE, timeline_empty=True)
    )
    rejoined.clips[1].track_id = "spare"  # its words stay filed under the guest
    first = [c.model_dump() for c in rejoined.clips if c.track_id == "guest"]

    removal = plan_shorten_word_gaps(rejoined, 0.6, defaults=load_defaults())

    assert removal is not None
    assert {extent.track_id for extent in removal.selected} == {"spare"}
    shorten_gaps(rejoined, 0.6, use_inaudible_opt=False)
    assert [c.model_dump() for c in rejoined.clips if c.track_id == "guest"] == first


def test_a_pause_counts_for_the_track_that_was_asked_when_it_plays_there(
    rejoined: EpisodeProject,
) -> None:
    rejoined.tracks.append(Track(id="copy", label="Copy", role=TrackRole.DIALOGUE))
    copied = rejoined.clips[1].model_copy(update={"id": "copied", "track_id": "copy"})
    rejoined.clips.insert(0, copied)

    removal = plan_shorten_word_gaps(rejoined, 0.6, defaults=load_defaults())

    assert removal is not None
    assert {extent.track_id for extent in removal.selected} == {"guest"}


def test_one_file_under_two_names_is_one_recording(rejoined: EpisodeProject) -> None:
    rejoined.sources.append(SourceRecording(id="named", path="raw/first.wav", duration_sec=30.0))
    rejoined.clips = [
        _clip("one", None, 0.0, 7.0, 0.0),
        _clip("again", "named", 7.0, 30.0, 7.0),
    ]
    ask = {"force_enabled": True, "defaults": load_defaults()}

    cut = optimize_timeline_cut_range(rejoined, "guest", 6.34, 7.24, **ask)

    assert (cut.start, cut.end) == pytest.approx((6.35, 7.25))


def test_a_cut_across_two_files_stays_as_asked(tmp_path: Path) -> None:
    project = _episode(
        tmp_path,
        _words("a", [0.2, 1.0, 2.6]),
        _words("b", [3.1, 4.0]),
        _clip("one", None, 0.0, 2.0, 0.0),
        _clip("two", "second", 1.0, 10.0, 2.0),
    )

    cut = optimize_timeline_cut_range(
        project, "guest", 1.45, 4.05, force_enabled=True, defaults=load_defaults()
    )

    assert (cut.start, cut.end) == (1.45, 4.05)


@pytest.fixture
def with_take(tmp_path: Path) -> EpisodeProject:
    """A take plays in the middle of a sentence of the first file."""
    return _episode(
        tmp_path,
        _words("a", [0.2 + i * 0.5 for i in range(58)]),
        _words("b", [0.3, 1.0, 1.7, 2.4]),
        _clip("one", None, 0.0, 10.1, 0.0),
        _clip("take", "second", 0.0, 3.0, 10.1),
        _clip("rest", None, 10.1, 30.0, 13.1),
    )


def test_captions_show_a_short_take_when_it_plays(tmp_path: Path) -> None:
    project = _episode(
        tmp_path,
        _words("a", [0.2 + i * 0.5 for i in range(58)]),
        _words("b", [0.1], length=0.3),
        _clip("one", None, 0.0, 10.1, 0.0),
        _clip("take", "second", 0.0, 0.5, 10.1),
        _clip("rest", None, 10.1, 30.0, 10.6),
    )

    cues = _timeline_cues(project, CaptionLimits())

    [take] = [cue for cue in cues if any(word.text == "b0" for word in cue.words)]
    assert take.start <= 10.2 and 10.5 <= take.end < 16
    for cue in cues:
        assert [w.start for w in cue.words] == sorted(w.start for w in cue.words)


def test_captions_keep_the_order_of_the_transcript(tmp_path: Path) -> None:
    said = [("I", 1.0, 1.1), ("really", 1.3, 1.7), ("do", 1.28, 1.4), ("know", 1.8, 2.1)]
    words = [TranscriptWord(text=text, start=start, end=end) for text, start, end in said]
    project = _episode(tmp_path, words, [], _clip("one", None, 0.0, 30.0, 0.0))

    [cue] = _timeline_cues(project, CaptionLimits())

    assert [word.text for word in cue.words] == ["I", "really", "do", "know"]


def test_a_word_without_length_starts_no_caption_of_its_own(tmp_path: Path) -> None:
    said = [("Oh", 1.0, 1.0), ("really", 1.02, 1.7)]
    words = [TranscriptWord(text=text, start=start, end=end) for text, start, end in said]
    project = _episode(tmp_path, words, [], _clip("one", None, 0.0, 30.0, 0.0))

    [cue] = _timeline_cues(project, CaptionLimits())

    assert [word.text for word in cue.words] == ["Oh", "really"]


def test_a_word_across_a_clip_edge_is_listed_once(with_take: EpisodeProject) -> None:
    rest = with_take.clips[2]
    rest.source_end = 15.4  # inside "a30", 15.2 to 15.6
    more = {"id": "more", "source_start": 15.4, "source_end": 30.0, "timeline_start": 18.4}
    with_take.clips.append(rest.model_copy(update=more))

    context = build_audition_context(
        with_take,
        17.7,
        19.1,
        options=AuditionOptions(include_dsp=False, include_prosody=False),
        defaults=load_defaults(),
    )

    assert [row["text"] for row in context["tracks"]] == ["a29 a30 a31"]


def test_the_word_list_of_a_window_names_what_plays(with_take: EpisodeProject) -> None:
    context = build_audition_context(
        with_take,
        10.1,
        13.1,
        options=AuditionOptions(include_dsp=False, include_prosody=False),
        defaults=load_defaults(),
    )

    assert [row["text"] for row in context["tracks"]] == ["b0 b1 b2 b3"]
