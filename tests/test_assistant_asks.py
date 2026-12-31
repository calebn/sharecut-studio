"""What an assistant asks for in a host's own words: found as it is said, or refused at once."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from late_view import Show
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.decisions import edit_impact_report
from podcast_mcp.edits.transcript_search import search_transcript
from podcast_mcp.mcp.tools.edits import cut_text_match_tool, cut_words_tool
from podcast_mcp.mcp.tools.timeline import insert_gap_tool, move_by_text_tool
from podcast_mcp.models import Transcript, TranscriptWord
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.util.coded_error import CodedError
from test_held_times import CUT, _approve, _suggest

pytestmark = pytest.mark.agent_review_required

SAID = [
    "Hello,",
    "and",
    "welcome.",
    "The",
    "weather,",
    "honestly,",
    "was",
    "awful.",
    "Don't",
    "you",
    "think",
    "it's",
    "great?",
]


@pytest.fixture
def show(minimal_project: Path) -> Show:
    """The host says SAID a word a second, from 1 s. The show ends at 145 s."""
    show = Show(minimal_project)
    words = [
        TranscriptWord(text=text, start=1.0 + i, end=1.8 + i, confidence=0.9)
        for i, text in enumerate(SAID)
    ]
    with write_grant(WriteGrantKind.DISPATCHER):
        show.sync.ws.mutate(
            "before",
            "after",
            lambda p: p.transcripts.append(Transcript(track_id="host", words=words)),
        )
    show.sync.ws.reload()
    return show


def _path(show: Show) -> str:
    return str(show.sync.ws.path)


@pytest.mark.parametrize(
    ("asked", "first", "last"),
    [
        ("the weather honestly was awful", 3, 7),
        ("welcome the weather", 2, 4),
        ("don\u2019t you think it\u2019s", 8, 11),
    ],
)
def test_a_phrase_is_found_whatever_its_punctuation(show, asked, first, last) -> None:
    found = search_transcript(show.sync.ws.project, asked, defaults=load_defaults())
    assert [(m.word_start_index, m.word_end_index) for m in found if m.word_end_index] == [
        (first, last)
    ]
    (cut,) = json.loads(cut_text_match_tool(_path(show), asked))["edits"]
    assert (cut["start"], cut["end"]) == pytest.approx((1.0 + first, 1.8 + last), abs=0.5)


def test_a_mark_alone_can_be_searched_for(show) -> None:
    found = search_transcript(show.sync.ws.project, "?", defaults=load_defaults())
    assert found and all(m.text.endswith("?") for m in found)


@pytest.mark.parametrize(
    ("kind", "payload", "code", "says"),
    [
        ("RippleDeleteText", {"query": "banana split"}, "no_transcript_match", "banana split"),
        (
            "MoveByText",
            {"source_query": "banana split", "destination_query": "hello"},
            "no_transcript_match",
            "no source match",
        ),
        (
            "SetTrackFader",
            {"track_id": "Joss", "fader_db": 3.0},
            "track_not_found",
            "host (host), guest (guest)",
        ),
        ("CutRange", {"start": 200.0, "end": 220.0, **CUT}, "out_of_range", "0 to 145 s"),
        (
            "CutRange",
            {"start": 1.0, "end": 2.0, "track_ids": ["Joss"], **CUT},
            "track_not_found",
            "Joss",
        ),
        (
            "MoveSegment",
            {"source_start": 1.0, "source_end": 2.0, "insert_at": 200.0},
            "out_of_range",
            "145 s",
        ),
        ("InsertGap", {"at_time": 900.0, "duration_sec": 3.0}, "out_of_range", "0 to 145 s"),
    ],
)
def test_what_can_never_be_approved_is_refused_when_it_is_asked(
    show: Show, kind: str, payload: dict[str, Any], code: str, says: str
) -> None:
    with pytest.raises(CodedError) as refused:
        _suggest(show, kind, **payload)
    assert refused.value.code == code
    assert says in str(refused.value)
    show.sync.ws.reload()
    assert show.sync.ws.project.edit_decisions == []


def test_a_new_track_may_have_a_new_id(show: Show) -> None:
    added = _suggest(show, "AddTrack", track_id="sfx", label="Effects", role="sfx")
    named = _suggest(show, "SetTrackMeta", track_id="sfx", speaker="Joss")
    assert _approve(show, added, named) == {}
    track = show.sync.ws.project.track_by_id("sfx")
    assert track is not None and track.speaker == "Joss"


@pytest.mark.parametrize(("first", "last"), [(99, 120), (8, 2), (-5, -3), (0, len(SAID))])
def test_a_cut_of_words_that_are_not_there_takes_no_other_word(show, first, last) -> None:
    with pytest.raises(CodedError, match=f"words 0 to {len(SAID) - 1}") as refused:
        cut_words_tool(_path(show), "host", first, last)
    assert refused.value.code == "word_index_out_of_range"


def test_a_phrase_moves_before_or_after_and_nowhere_else(show: Show) -> None:
    before = show.sync.ws.project.history.head_id()
    with pytest.raises(ValueError, match="before"):
        move_by_text_tool(_path(show), "the weather", "hello", "After")  # type: ignore[arg-type]
    show.sync.ws.reload()
    assert show.sync.ws.project.history.head_id() == before


@pytest.mark.parametrize("at", [-1.0, 900.0])
def test_a_gap_outside_the_show_is_refused(show: Show, at: float) -> None:
    with pytest.raises(CodedError) as refused:
        insert_gap_tool(_path(show), at, 3.0)
    assert refused.value.code == "out_of_range"


def test_the_impact_report_counts_every_suggestion_that_waits(show: Show) -> None:
    _suggest(show, "CutRange", start=1.0, end=2.0, track_ids=["host"], **CUT)
    _suggest(show, "SetTrackFader", track_id="host", fader_db=3.0)
    assert edit_impact_report(show.sync.ws.project)["pending_review_count"] == 2
