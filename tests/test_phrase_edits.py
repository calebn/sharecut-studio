"""An edit by text takes the words that were asked for, and nothing else that is said there."""

from __future__ import annotations

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.timeline_ops import (
    duplicate_segment,
    move_by_text,
    move_segment,
    plan_ripple_delete_text,
)
from podcast_mcp.edits.transcript_correct import correct_phrase
from podcast_mcp.edits.transcript_cuts import cut_text_match
from podcast_mcp.edits.transcript_search import phrase_matches, phrase_place
from podcast_mcp.export.heard_runs import heard_word_runs
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord
from ripple_helpers import ripple_cut
from test_timeline_ops import _two_track_project

SAID = [
    "So,",
    "today",
    "we",
    "talk",
    "about",
    "the",
    "launch",
    "and",
    "the",
    "budget",
    "for",
    "the",
    "launch",
    "of",
    "coffees",
]


def _talk(host: list[str] = SAID, guest: list[str] | None = None) -> EpisodeProject:
    """Both speak half a word a second from 0.1, so nobody pauses: it's one turn each."""
    project = _two_track_project()
    project.transcripts = [
        Transcript(
            track_id=track_id,
            words=[
                TranscriptWord(text=text, start=i / 2 + 0.1, end=i / 2 + 0.5)
                for i, text in enumerate(words)
            ],
        )
        for track_id, words in (("host", host), ("guest", guest or []))
    ]
    project.transcript_data.combined = None
    return project


def _places(project: EpisodeProject, query: str, **only: str) -> list[tuple[str, float | None]]:
    return [(m.text, m.timeline_start) for m in phrase_matches(project, query, **only)]


def test_a_delete_takes_the_phrase_and_not_the_turn() -> None:
    removal = plan_ripple_delete_text(
        _talk(), "talk about", use_inaudible_opt=False, defaults=load_defaults()
    )
    assert removal.spans == (pytest.approx((1.6, 2.5)),)


@pytest.mark.parametrize(("match_all", "starts"), [(False, [2.6]), (True, [2.6, 5.6])])
def test_a_staged_cut_takes_each_phrase_once(match_all, starts) -> None:
    cuts = cut_text_match(
        _talk(),
        "the launch",
        match_all=match_all,
        use_inaudible_opt=False,
        defaults=load_defaults(),
    )
    # A staged cut also takes the air beside its words, never another word.
    assert [c.start for c in cuts] == pytest.approx(starts, abs=0.1)
    assert [c.end for c in cuts] == pytest.approx([start + 0.9 for start in starts], abs=0.1)


def test_case_and_punctuation_do_not_count() -> None:
    assert _places(_talk(), "so today") == [("So, today", 0.1)]
    assert _places(_talk(["New York", "is", "big"]), "new york is") == [("New York is", 0.1)]
    assert _places(_talk(["New York", "is", "big"]), "york is") == []


def test_the_last_word_may_go_on_when_nobody_says_it_whole() -> None:
    assert _places(_talk(), "coffee") == [("coffees", 7.1)]
    assert _places(_talk(["start", "the", "art"]), "art") == [("art", 1.1)]
    assert _places(_talk(["start"]), "art") == []


def test_the_first_place_is_the_first_that_the_show_plays() -> None:
    project = _talk(["bye", "for", "now", "hello"], ["well", "hello"])
    assert [m.track_id for m in phrase_matches(project, "hello")] == ["guest", "host"]
    assert _places(project, "hello", speaker="Host") == [("hello", 1.6)]
    guest = next(c for c in project.clips if c.track_id == "guest")
    guest.source_start = guest.timeline_start = 5.0
    assert _places(project, "hello") == [("hello", 1.6), ("hello", None)]


def test_a_place_can_be_named_by_its_second() -> None:
    found = [phrase_place(_talk(), "the launch", at) for at in (None, 0, 3.0, 5.0)]
    assert [m.start for m in found if m] == [2.6, 2.6, 2.6, 5.6]
    assert phrase_place(_talk(), "the lunch", 3.0) is None


def test_a_copy_can_be_named_by_its_second() -> None:
    project = _talk()
    duplicate_segment(project, 2.5, 3.5, 0.0, defaults=load_defaults())
    assert [m.timeline_start for m in phrase_matches(project, "the launch")] == pytest.approx(
        [0.1, 6.6]
    )
    for at, start in ((0.0, 0.1), (3.5, 3.6), (6.0, 6.6)):
        match = phrase_place(project, "the launch", at)
        assert match is not None and match.timeline_start == pytest.approx(start)


def test_a_move_takes_the_places_that_are_named() -> None:
    project = _talk()
    move_by_text(project, "the launch", "so", "before", at=(5.0, None), defaults=load_defaults())
    assert _places(project, "the launch")[0][1] == pytest.approx(0.1)
    assert [c.source_start for c in project.clips if c.track_id == "host"][:3] == pytest.approx(
        [0.0, 5.6, 0.1]
    )


def test_words_on_both_sides_of_a_pause_are_no_phrase() -> None:
    project = _talk(["okay", "so", "yes", "okay", "so"])
    for word in project.transcripts[0].words[1:]:
        word.start, word.end = word.start + 13, word.end + 13
    assert _places(project, "okay so") == [("okay so", None)]
    project.transcripts[0].words[1].suppressed = True
    assert _places(project, "okay yes") == []


def test_a_phrase_is_found_in_text_without_spaces() -> None:
    project = _talk(["今天天气", "很好", "我们", "说"])
    assert _places(project, "天气") == [("今天天气", 0.1)]
    assert _places(project, "很好我们") == [("很好我们", 0.6)]
    assert _places(project, "好好") == []
    assert _places(_talk(["天天天天"]), "天天") == [("天天天天", 0.1)]


def test_a_phrase_of_one_word_twice_is_taken_once() -> None:
    project = _talk(["no", "no", "no", "no"])
    assert [m.start for m in phrase_matches(project, "no no")] == [0.1, 1.1]
    words = project.transcripts[0].words
    words[0].start, words[0].end = -5.0, -4.6
    assert [m.start for m in phrase_matches(project, "no no")] == [0.6]


def test_a_pause_counts_for_each_copy_by_itself() -> None:
    project = _talk(["well", "the", "launch", "went", "well"])
    for word in project.transcripts[0].words[2:]:
        word.start, word.end = word.start + 3, word.end + 3
    duplicate_segment(project, 0.5, 5.0, 0.0, defaults=load_defaults())
    assert phrase_matches(project, "the launch") == []
    ripple_cut(project, 0.6, 3.4)
    (teaser,) = phrase_matches(project, "the launch", copies=True)
    assert (teaser.timeline_start, teaser.timeline_end) == pytest.approx((0.1, 1.2))


def test_a_copy_that_lost_a_pause_is_a_copy_too() -> None:
    project = _talk(["well", "the", "launch", "went", "well"])
    for word in project.transcripts[0].words[2:]:
        word.start, word.end = word.start + 1.5, word.end + 1.5
    duplicate_segment(project, 0.5, 4.0, 0.0, defaults=load_defaults())
    ripple_cut(project, 4.65, 5.95)
    starts = [m.timeline_start for m in phrase_matches(project, "the launch", copies=True)]
    assert starts == pytest.approx([0.1, 4.1])


def test_the_rest_of_one_copy_does_not_reach_into_the_next() -> None:
    project = _talk(["well", "the", "launch", "went"])
    duplicate_segment(project, 0.5, 1.5, 1.5, defaults=load_defaults())
    ripple_cut(project, 1.05, 1.5)
    (whole,) = phrase_matches(project, "the launch", copies=True)
    assert (whole.timeline_start, whole.timeline_end) == pytest.approx((1.15, 2.05))


def test_words_with_another_moved_between_them_are_no_phrase() -> None:
    project = _talk(["well", "the", "launch", "went", "very", "fine"])
    move_segment(project, 1.55, 2.05, 1.05, defaults=load_defaults())
    assert phrase_matches(project, "the launch") == []
    duplicate_segment(project, 0.55, 1.05, 1.55, defaults=load_defaults())
    assert [m.timeline_start for m in phrase_matches(project, "the launch")] == [pytest.approx(1.6)]


@pytest.mark.parametrize(
    "spans", [((0.6, 0.6), (0.7, 1.2)), ((0.6, 1.3), (0.9, 1.2)), ((0.6, 1.1), (1.2, 1.2))]
)
def test_a_copy_is_found_by_words_of_any_length(spans) -> None:
    project = _talk(["well", "the", "launch"])
    for word, (start, end) in zip(project.transcripts[0].words[1:], spans, strict=True):
        word.start, word.end = start, end
    duplicate_segment(project, 0.55, 1.35, 5.0, defaults=load_defaults())
    starts = [m.timeline_start for m in phrase_matches(project, "the launch", copies=True)]
    assert starts == pytest.approx([0.6, 5.05])


def test_a_short_phrase_copied_right_beside_itself() -> None:
    project = _talk(["in", "a"])
    for word, (start, end) in zip(
        project.transcripts[0].words, [(0.6, 0.7), (0.7, 0.78)], strict=True
    ):
        word.start, word.end = start, end
    duplicate_segment(project, 0.6, 0.78, 0.78, defaults=load_defaults())
    found = phrase_matches(project, "in a", copies=True)
    assert [(m.timeline_start, m.timeline_end) for m in found] == [
        pytest.approx((0.6, 0.78)),
        pytest.approx((0.78, 0.96)),
    ]


def test_a_phrase_twice_in_a_row_is_judged_in_each_copy() -> None:
    project = _talk(["no", "no", "no", "yes"])
    for word in project.transcripts[0].words[1:]:
        word.start, word.end = word.start + 2.6, word.end + 2.6
    duplicate_segment(project, 0.0, 5.0, 0.0, defaults=load_defaults())
    ripple_cut(project, 0.6, 3.1)
    starts = [m.timeline_start for m in phrase_matches(project, "no no", copies=True)]
    assert starts == pytest.approx([0.1, 5.7])


def test_a_letter_three_times_in_one_word_holds_a_pair_once() -> None:
    project = _talk(["很", "好好好"])
    assert [m.start for m in phrase_matches(project, "好好")] == [0.6]


def test_room_tone_inside_the_phrase_does_not_hide_a_copy() -> None:
    """A pad is cut from any quiet second, also from one after the words around it."""
    project = _talk(["we", "um", "launch", "today", "ok"])
    for word in project.transcripts[0].words[3:]:
        word.start, word.end = word.start + 1, word.end + 1
    duplicate_segment(project, 0.0, 4.0, 4.0, defaults=load_defaults())
    project.transcripts[0].words[1].suppressed = True
    clip = project.clips[0]
    first, last = clip.model_copy(), clip.model_copy()
    tone = clip.model_copy(update={"id": "tone", "source_start": 1.7, "source_end": 1.9})
    first.source_end, first.id = 0.55, "first"
    last.source_start, last.timeline_start, last.id = 1.05, 0.75, "last"
    tone.timeline_start = 0.55
    middle = last.model_copy(update={"id": "middle", "source_end": 1.65})
    last.source_start, last.timeline_start = 2.2, 1.35
    project.timeline.clips = [first, tone, middle, last, *project.clips[1:]]
    starts = [m.timeline_start for m in phrase_matches(project, "we launch today", copies=True)]
    assert starts[0] == pytest.approx(0.1)
    assert len(starts) == 2


def test_a_scrap_of_the_next_word_in_front_is_left_out() -> None:
    project = _talk(["well", "the", "launch", "went"])
    move_segment(project, 1.4, 1.5, 0.55, defaults=load_defaults())
    (match,) = phrase_matches(project, "the launch", copies=True)
    assert match.timeline_start == pytest.approx(0.7)


@pytest.mark.parametrize(
    ("text", "times"),
    [
        ("met up with John Smith", [(1.3, 1.6), (5.0, 5.9)]),
        ("met John", [(1.3, 1.6), (5.0, 5.9)]),
        ("met Jon Smith", [(1.3, 1.6), (5.0, 5.3), (5.4, 5.9)]),
        ("met", [(1.3, 1.6)]),
    ],
)
def test_a_corrected_phrase_keeps_every_word_when_its_pause_is_shortened(text, times) -> None:
    """The pause between "met" and "Jon" is cut. No new word may fall into it."""
    project = _two_track_project()
    said = [("We", 1.0, 1.2), ("met", 1.3, 1.6), ("Jon", 5.0, 5.3), ("Smyth", 5.4, 5.9)]
    words = [TranscriptWord(text=word, start=start, end=end) for word, start, end in said]
    project.transcripts = [Transcript(track_id="host", words=words)]
    project.transcript_data.combined = None
    ripple_cut(project, 1.8, 4.9)
    correct_phrase(project, "host", 1, 3, text)
    heard = [word.word.text for _run, words in heard_word_runs(project) for word in words]
    assert heard == ["We", *text.split()]
    [new] = [t.words[1:] for t in project.transcripts]
    assert (new[0].start, new[-1].end) == (1.3, times[-1][1])
    assert all(any(a <= w.start and w.end <= b + 1e-9 for a, b in times) for w in new)
