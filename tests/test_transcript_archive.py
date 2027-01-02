"""Removed source words remain previewable and return with restored audio."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.reinsert import apply_reinsert
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent
from podcast_mcp.edits.timeline_ops import (
    _write_punch_delete,
    _write_ripple_delete,
    roll_clip_join,
)
from podcast_mcp.engines.transcript_sync import (
    apply_source_transcript_removes,
    words_follow_clips,
)
from podcast_mcp.models import (
    Clip,
    EditMode,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    EditService,
    HistoryService,
    TimelineService,
    TrimBoundaryTarget,
)
from podcast_mcp.services.document_sync.projection_mapper import map_edit_boundaries
from ripple_helpers import ripple_cut, ripple_cut_spans, trim


def _episode(path, *, word: TranscriptWord | None = None):
    project = ProjectWorkspace.open(path).project
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=30.0),
        )
    ]
    project.clips = [
        Clip(id="full", track_id="host", source_start=0, source_end=30, timeline_start=0)
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[word or TranscriptWord(text="cut", start=8, end=9)],
        )
    ]
    return project


def _take_words(project, start: float, end: float) -> None:
    """Archive the words over a source span, as a cut of it does, and leave the clips whole."""
    clips, project.clips = project.clips, []
    apply_source_transcript_removes(project, {"host": [(start, end)]})
    project.clips = clips


def test_archive_defaults_empty_and_rejects_negative_ordinal():
    assert Transcript.model_validate({"track_id": "host", "words": []}).archived_words == []
    with pytest.raises(ValidationError):
        Transcript.model_validate(
            {
                "track_id": "host",
                "words": [],
                "archived_words": [{"ordinal": -1, "word": {"text": "cut", "start": 8, "end": 9}}],
            }
        )


def test_archive_preserves_word_metadata_across_save_and_restoration(minimal_project):
    original = TranscriptWord(
        text="cut",
        start=8,
        end=9,
        confidence=0.37,
        suppressed=True,
        audibility_status="review",
        dominant_track="guest",
        ignored=True,
        audibility_locked=True,
    )
    project = _episode(minimal_project, word=original)
    ripple_cut(project, 5, 15, use_inaudible_opt=False)
    assert project.transcripts[0].words == []
    assert project.transcripts[0].archived_words[0].word.model_dump() == original.model_dump()
    save_project(project, minimal_project)

    loaded = load_project(minimal_project)
    (join,) = map_edit_boundaries(loaded)
    assert join["cutaway_word_ids"][0]["word_index"] < 0
    trim(loaded, join["right_clip_id"], "in", 5)
    assert [w.model_dump() for w in loaded.transcripts[0].words] == [original.model_dump()]
    assert loaded.transcripts[0].archived_words == []
    ripple_cut(loaded, 6, 10, use_inaudible_opt=False)
    assert len(loaded.transcripts[0].archived_words) == 1


def test_a_trim_brings_a_word_back_once_more_than_half_of_it_plays(minimal_project):
    project = _episode(minimal_project, word=TranscriptWord(text="partial", start=7.5, end=9.5))
    ripple_cut(project, 8, 9, use_inaudible_opt=False)
    assert [entry.word.text for entry in project.transcripts[0].archived_words] == ["partial"]
    (join,) = map_edit_boundaries(project)
    trim(project, join["right_clip_id"], "in", 9.2)
    assert project.transcripts[0].words == []
    trim(project, join["right_clip_id"], "in", 8.5)
    assert [w.text for w in project.transcripts[0].words] == ["partial"]
    assert project.transcripts[0].archived_words == []


@pytest.mark.parametrize("mode", list(EditMode))
def test_trimming_the_ends_of_an_episode_takes_the_words_there(minimal_project, mode):
    """No cut shows them at an end, so they stayed in the Script as words with no time."""
    project = _episode(minimal_project)
    texts = ("hello", "nicked", "kept", "tail", "bye")
    spans = ((1, 2), (3, 4), (10, 11), (20, 21), (28, 29))
    words = [TranscriptWord(text=t, start=a, end=b) for t, (a, b) in zip(texts, spans, strict=True)]
    project.transcripts[0].words = words

    trim(project, "full", "in", 3.2, mode)
    trim(project, "full", "out", 20.3, mode)

    (transcript,) = project.transcripts
    assert [w.text for w in transcript.words] == ["nicked", "kept"]
    assert sorted(entry.ordinal for entry in transcript.archived_words) == [0, 3, 4]

    trim(project, "full", "out", 28.4, mode)
    assert [w.text for w in transcript.words] == ["nicked", "kept", "tail"]
    trim(project, "full", "out", 30.0, mode)
    trim(project, "full", "in", 0.0, mode)
    assert [w.text for w in transcript.words] == list(texts)


def test_a_ripple_trim_takes_and_returns_the_words_of_every_track_it_trims(minimal_project):
    project = _two_people(minimal_project, [TranscriptWord(text="hi", start=1.0, end=2.0)])
    assert _guest_words(project) == ["hi"]

    trim(project, "full", "in", 3.0)
    assert _guest_words(project) == []

    trim(project, "full", "in", 0.0)
    assert _guest_words(project) == ["hi"]


def test_a_trim_leaves_a_word_that_already_had_no_sound(minimal_project):
    """Only the words a trim takes go: this one was in a part the clip's timing skips."""
    project = _episode(minimal_project, word=TranscriptWord(text="skipped", start=5.2, end=5.6))
    project.clips = [_timed_clip(source_end=18.0)]

    trim(project, "timed", "out", 17.0)

    assert [w.text for w in project.transcripts[0].words] == ["skipped"]


def test_a_roll_takes_the_words_it_covers_and_returns_them(minimal_project):
    project = _episode(minimal_project, word=TranscriptWord(text="rolled", start=9.2, end=9.8))
    ripple_cut(project, 10.0, 12.0, use_inaudible_opt=False)
    (join,) = map_edit_boundaries(project)
    left, right = join["left_clip_id"], join["right_clip_id"]

    roll_clip_join(project, left, right, -1.0, defaults=load_defaults())
    assert project.transcripts[0].words == []

    roll_clip_join(project, left, right, 1.0, defaults=load_defaults())
    assert [w.text for w in project.transcripts[0].words] == ["rolled"]


@pytest.mark.parametrize(
    ("cut", "stays", "stays_named"),
    [
        ((9.45, 12.0), True, True),
        ((6.0, 7.55), True, True),
        ((8.0, 8.9), True, False),
        ((8.5, 12.0), False, False),
        ((7.0, 10.0), False, False),
    ],
    ids=["tail", "start", "middle", "half", "whole"],
)
@pytest.mark.parametrize("edited", [(), ("guest",), ("host",)], ids=["nobody", "guest", "host"])
def test_a_cut_keeps_a_word_it_only_nicked(minimal_project, cut, stays, stays_named, edited):
    """The word is still heard, so the Script, the captions and the exports keep it.

    On the track the cut names, only a word that keeps nearly all of its sound stays.
    """
    project = _episode(minimal_project, word=TranscriptWord(text="nicked", start=7.5, end=9.5))
    project.tracks.append(project.tracks[0].model_copy(update={"id": "guest", "label": "Guest"}))
    project.clips.append(project.clips[0].model_copy(update={"id": "other", "track_id": "guest"}))
    removal = RippleRemoval.of([TrackExtent(tid, *cut) for tid in edited], unselected=[cut])

    _write_ripple_delete(project, removal, defaults=load_defaults())

    (transcript,) = project.transcripts
    archived = [entry.word.text for entry in transcript.archived_words]
    kept = stays_named if "host" in edited else stays
    assert ([w.text for w in transcript.words], archived) == (
        (["nicked"], []) if kept else ([], ["nicked"])
    )


def _two_people(path, words: list[TranscriptWord]):
    """Host and guest with a clip of 30 seconds each; ``words`` are the guest's."""
    project = _episode(path, word=TranscriptWord(text="host", start=20.0, end=20.5))
    project.tracks.append(project.tracks[0].model_copy(update={"id": "guest", "label": "Guest"}))
    project.clips.append(project.clips[0].model_copy(update={"id": "other", "track_id": "guest"}))
    project.transcripts.append(Transcript(track_id="guest", words=words))
    return project


def _guest_words(project) -> list[str]:
    return [w.text for w in project.transcripts[1].words]


def test_each_span_of_a_cut_keeps_the_nicked_words_of_those_it_does_not_name_there(
    minimal_project,
):
    project = _two_people(
        minimal_project,
        [
            TranscriptWord(text="nicked", start=7.5, end=9.5),
            TranscriptWord(text="named", start=15.0, end=16.0),
        ],
    )
    removal = RippleRemoval.of([TrackExtent("host", 9.4, 12.0), TrackExtent("guest", 15.5, 17.0)])

    _write_ripple_delete(project, removal, defaults=load_defaults())

    assert _guest_words(project) == ["nicked"]


@pytest.mark.parametrize("second", [(7.4, 9.45), (6.0, 7.8)], ids=["most", "nick"])
def test_restoring_a_cut_brings_back_a_word_an_earlier_cut_nicked(minimal_project, second):
    project = _two_people(minimal_project, [TranscriptWord(text="nicked", start=7.5, end=9.5)])
    for track, start, end in (("host", 9.45, 12.0), ("guest", *second)):
        removal = RippleRemoval.of([TrackExtent(track, start, end)])
        _write_ripple_delete(project, removal, defaults=load_defaults())
    assert _guest_words(project) == []
    record = project.editorial.edit_log[-1]

    apply_reinsert(project, record, record.inverse, defaults=load_defaults())

    assert _guest_words(project) == ["nicked"]
    assert project.transcripts[1].archived_words == []


def test_restoring_a_cut_leaves_a_word_that_another_cut_took(minimal_project):
    project = _two_people(minimal_project, [TranscriptWord(text="taken", start=7.5, end=9.5)])
    for track, start, end in (("guest", 9.0, 12.0), ("host", 20.0, 21.0)):
        removal = RippleRemoval.of([TrackExtent(track, start, end)])
        _write_ripple_delete(project, removal, defaults=load_defaults())
    record = project.editorial.edit_log[-1]

    apply_reinsert(project, record, record.inverse, defaults=load_defaults())

    assert _guest_words(project) == []


def test_a_trim_keeps_the_nicked_word_of_another_track(minimal_project):
    project = _two_people(minimal_project, [TranscriptWord(text="nicked", start=8.0, end=9.3)])
    project.clips[0].source_end = 9.5

    trim(project, "full", "out", 9.2)

    assert _guest_words(project) == ["nicked"]


def test_two_cuts_that_each_nick_a_word_add_up(minimal_project):
    project = _episode(minimal_project, word=TranscriptWord(text="nicked", start=7.5, end=9.5))

    ripple_cut(project, 9.0, 12.0, use_inaudible_opt=False)
    assert [w.text for w in project.transcripts[0].words] == ["nicked"]
    ripple_cut(project, 6.0, 8.1, use_inaudible_opt=False)

    assert project.transcripts[0].words == []


def test_zero_length_word_needs_its_padded_source_span(minimal_project):
    project = _episode(minimal_project, word=TranscriptWord(text="point", start=8.1, end=8.1))
    ripple_cut(project, 8, 9, use_inaudible_opt=False)
    (join,) = map_edit_boundaries(project)
    trim(project, join["right_clip_id"], "in", 8.1005)
    assert project.transcripts[0].words == []
    trim(project, join["right_clip_id"], "in", 8.1)
    assert [w.text for w in project.transcripts[0].words] == ["point"]


def test_restore_preserves_equal_start_order_across_repeated_cuts(minimal_project):
    project = _episode(minimal_project)
    project.transcripts[0].words = [
        TranscriptWord(text="first", start=8, end=8.2),
        TranscriptWord(text="second", start=8, end=9),
        TranscriptWord(text="third", start=8, end=8.3),
        TranscriptWord(text="fourth", start=8, end=9.5),
    ]
    _take_words(project, 8.5, 9)
    _take_words(project, 8.25, 8.3)
    assert [entry.ordinal for entry in project.transcripts[0].archived_words] == [1, 3, 2]
    with words_follow_clips(project, {"host"}):
        pass  # every clip still plays: only the words come back
    assert [w.text for w in project.transcripts[0].words] == [
        "first",
        "second",
        "third",
        "fourth",
    ]


def test_restore_uses_source_time_after_active_token_count_changes(minimal_project):
    project = _episode(minimal_project)
    project.transcripts[0].words = [
        TranscriptWord(text="before", start=2, end=3),
        TranscriptWord(text="cut", start=8, end=9),
        TranscriptWord(text="after", start=18, end=19),
    ]
    _take_words(project, 5, 15)
    project.transcripts[0].words[0:1] = [
        TranscriptWord(text="one", start=2, end=2.2),
        TranscriptWord(text="two", start=2.2, end=2.5),
        TranscriptWord(text="three", start=2.5, end=3),
    ]
    with words_follow_clips(project, {"host"}):
        pass  # every clip still plays: only the words come back
    assert [w.text for w in project.transcripts[0].words] == [
        "one",
        "two",
        "three",
        "cut",
        "after",
    ]


def test_roll_restores_full_word_from_cutaway(minimal_project):
    project = _episode(minimal_project)
    ripple_cut(project, 5, 15, use_inaudible_opt=False)
    (join,) = map_edit_boundaries(project)
    roll_clip_join(
        project, join["left_clip_id"], join["right_clip_id"], 4, defaults=load_defaults()
    )
    assert [w.text for w in project.transcripts[0].words] == ["cut"]
    assert project.transcripts[0].archived_words == []


@pytest.mark.parametrize("operation", ["ripple", "batch", "punch"])
def test_cut_maps_each_recording_separately(minimal_project, operation):
    project = _episode(minimal_project)
    project.sources = [
        SourceRecording(id="a", path="raw/a.wav", duration_sec=10),
        SourceRecording(id="b", path="raw/b.wav", duration_sec=10),
    ]
    project.clips = [
        Clip(
            id="a", track_id="host", source_id="a", source_start=0, source_end=10, timeline_start=0
        ),
        Clip(
            id="b", track_id="host", source_id="b", source_start=0, source_end=10, timeline_start=10
        ),
    ]
    project.transcripts = [
        Transcript(
            track_id="host", source_id="a", words=[TranscriptWord(text="a", start=8, end=9)]
        ),
        Transcript(
            track_id="host", source_id="b", words=[TranscriptWord(text="b", start=1, end=2)]
        ),
    ]
    if operation == "ripple":
        ripple_cut(project, 7, 13, use_inaudible_opt=False)
    elif operation == "batch":
        ripple_cut_spans(project, [(7, 13)], use_inaudible_opt=False)
    else:
        _write_punch_delete(
            project,
            "host",
            7,
            13,
            defaults=load_defaults(),
        )
    assert [t.words for t in project.transcripts] == [[], []]
    assert [[entry.word.text for entry in t.archived_words] for t in project.transcripts] == [
        ["a"],
        ["b"],
    ]
    for join in map_edit_boundaries(project):
        assert join["cutaway_word_ids"] == []
        assert join["has_cutaway"] is False


def test_history_undo_redo_restores_archive_and_active_words(
    minimal_project, sixty_second_silence_wav
):
    project = _episode(minimal_project)
    (project.workspace_path() / "raw" / "host.wav").write_bytes(
        sixty_second_silence_wav.read_bytes()
    )
    save_project(project, minimal_project)
    EditService(ProjectWorkspace.open(minimal_project)).cut_range(
        5, 15, use_inaudible_opt=False, mode=EditMode.RIPPLE, track_ids=["host"]
    )
    cut = load_project(minimal_project)
    assert cut.transcripts[0].words == []
    assert [w.word.text for w in cut.transcripts[0].archived_words] == ["cut"]
    (join,) = map_edit_boundaries(cut)
    workspace = ProjectWorkspace.open(minimal_project)
    service = EditService(workspace)
    revision = service.boundary_context(
        TrimBoundaryTarget(clip_id=join["right_clip_id"], edge="in")
    ).token
    TimelineService(service.ws).trim_clip_edge(
        join["right_clip_id"], "in", 5, mode=EditMode.RIPPLE, expected_token=revision
    )
    assert [w.text for w in load_project(minimal_project).transcripts[0].words] == ["cut"]
    HistoryService(ProjectWorkspace.open(minimal_project)).undo(rerender=False)
    undone = load_project(minimal_project)
    assert undone.transcripts[0].words == []
    assert [w.word.text for w in undone.transcripts[0].archived_words] == ["cut"]
    HistoryService(ProjectWorkspace.open(minimal_project)).redo(rerender=False)
    redone = load_project(minimal_project)
    assert [w.text for w in redone.transcripts[0].words] == ["cut"]
    assert redone.transcripts[0].archived_words == []


def _timed_clip(source_end: float = 20.0) -> Clip:
    return Clip.model_validate(
        {
            "id": "timed",
            "track_id": "host",
            "source_start": 0,
            "source_end": source_end,
            "timeline_start": 0,
            "timing": {"steps": [{"at": 4, "delta_sec": -3, "quiet": {"start_s": 4, "end_s": 7}}]},
        }
    )


@pytest.mark.parametrize("operation", ["ripple", "batch", "punch"])
def test_cut_does_not_archive_words_in_a_timing_skip(minimal_project, operation):
    project = _episode(minimal_project)
    project.clips = [_timed_clip()]
    transcript = project.transcripts[0]
    transcript.words = [
        TranscriptWord(text=text, start=at, end=at + 0.4)
        for text, at in [("before", 3.2), ("skipped", 5.2), ("after", 7.2), ("outside", 10.2)]
    ]
    if operation == "ripple":
        ripple_cut(project, 3, 5, use_inaudible_opt=False)
    elif operation == "batch":
        ripple_cut_spans(project, [(3, 5)], use_inaudible_opt=False)
    else:
        _write_punch_delete(project, "host", 3, 5, defaults=load_defaults())

    assert [(word.text, word.start) for word in transcript.words] == [
        ("skipped", 5.2),
        ("outside", 10.2),
    ]
    assert [(entry.word.text, entry.word.start) for entry in transcript.archived_words] == [
        ("before", 3.2),
        ("after", 7.2),
    ]


def test_trim_restores_only_words_in_playable_source_pieces(minimal_project):
    project = _episode(minimal_project)
    project.clips = [_timed_clip(source_end=18.0)]
    transcript = project.transcripts[0]
    transcript.words = [
        TranscriptWord(text="still skipped", start=5.2, end=5.6),
        TranscriptWord(text="newly exposed", start=18.2, end=18.6),
    ]
    apply_source_transcript_removes(project, {"host": [(5.2, 5.6), (18.2, 18.6)]})

    trim(project, "timed", "out", 19.0)

    assert [(word.text, word.start) for word in transcript.words] == [("newly exposed", 18.2)]
    assert [(entry.word.text, entry.word.start) for entry in transcript.archived_words] == [
        ("still skipped", 5.2)
    ]


def test_archive_keeps_source_coverage_continuous_at_a_positive_timing_step(minimal_project):
    from podcast_mcp.engines.transcript_sync import apply_batch_transcript_removes

    project = _episode(minimal_project)
    step_at = 4.103166034230716
    clip = Clip.model_validate(
        {
            "id": "timed",
            "track_id": "host",
            "source_start": 2.2360480897374346,
            "source_end": 8.396058242610897,
            "timeline_start": 3600.1549722708024,
            "timing": {"steps": [{"at": step_at, "delta_sec": 2.0}]},
        }
    )
    project.clips = []  # the cut took the whole clip
    transcript = project.transcripts[0]
    transcript.words = [TranscriptWord(text="point", start=step_at, end=step_at)]
    apply_batch_transcript_removes(
        project, [(clip.timeline_start, clip.timeline_end)], {"host": [clip]}
    )
    assert transcript.words == []
    assert [entry.word.text for entry in transcript.archived_words] == ["point"]
