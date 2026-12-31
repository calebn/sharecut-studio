"""A held command goes to the words that it was suggested for, however late it is approved."""

from __future__ import annotations

from typing import Any

import pytest

from actors import HOST_PERSON
from late_view import Show
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord
from podcast_mcp.project.io import copy_relocated_workspace
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document_sync.service import DocumentSyncService
from podcast_mcp.util.coded_error import CodedError
from test_held_times import CUT, _approve, _layout, _submit, _suggest

pytestmark = pytest.mark.agent_review_required

HOST = [
    "we",
    "record",
    "on",
    "share",
    "cut",
    "studio",
    "and",
    "I",
    "never",
    "said",
    "that",
    "thing",
    "about",
    "Bob",
    "anyway",
    "thanks",
]
GUEST = ["sure", "the", "launch", "went", "well", "and", "the", "launch", "was", "fun"]
RIPPLE = {k: v for k, v in CUT.items() if k != "mode"}


@pytest.fixture
def show(minimal_project) -> Show:
    show = Show(minimal_project)
    transcripts = [
        Transcript(
            track_id=track_id,
            words=[
                TranscriptWord(text=text, start=start + i, end=start + i + 0.8, confidence=0.9)
                for i, text in enumerate(words)
            ],
        )
        for track_id, start, words in (("host", 1.0, HOST), ("guest", 18.0, GUEST))
    ]
    with write_grant(WriteGrantKind.DISPATCHER):
        show.sync.ws.mutate("before", "after", lambda p: p.transcripts.extend(transcripts))
    show.sync.ws.reload()
    return show


def _said(show: Show, track_id: str = "host") -> str:
    def shown(word: TranscriptWord) -> str:
        return (
            f"[{word.text}]" if word.ignored else f"({word.text})" if word.suppressed else word.text
        )

    transcripts = show.sync.ws.project.transcripts
    words = next(t.words for t in transcripts if t.track_id == track_id)
    return " ".join(map(shown, words))


def _fix(show: Show, first: int, last: int, text: str) -> None:
    payload = {"track_id": "host", "start_word_index": first, "end_word_index": last, "text": text}
    _submit(show, "CorrectTranscriptPhrase", payload, HOST_PERSON)


def _stutter(show: Show) -> None:
    """The host says "I I" fast, as the words 6 and 7."""

    def change(project: EpisodeProject) -> None:
        words = _host(project)
        for index, start in ((6, 7.0), (7, 7.22)):
            words[index].text, words[index].start, words[index].end = "I", start, start + 0.2

    with write_grant(WriteGrantKind.DISPATCHER):
        show.sync.ws.mutate("before", "after", change)


def test_word_fixes_and_mutes_approved_together_keep_their_words(show) -> None:
    items = [
        _suggest(
            show,
            "CorrectTranscriptPhrase",
            track_id="host",
            start_word_index=3,
            end_word_index=5,
            text="ShareCut",
        ),
        _suggest(show, "CorrectTranscriptWord", track_id="host", word_index=13, text="Rob"),
        _suggest(
            show,
            "SetTranscriptWordsIgnored",
            track_id="host",
            start_word_index=10,
            end_word_index=13,
            ignored=True,
        ),
    ]
    assert _approve(show, *items) == {}
    assert _said(show) == (
        "we record on ShareCut and I never said [that] [thing] [about] [Rob] anyway thanks"
    )


WORDS: list[Any] = [
    ("CorrectTranscriptWord", {"word_index": 13, "text": "Rob"}, "Rob anyway"),
    ("SetTranscriptWordSuppressed", {"word_index": 13, "suppressed": True}, "(Bob) anyway"),
    ("VerifyTranscript", {"corrections": [{"word_index": 13, "text": "Rob"}]}, "Rob anyway"),
    (
        "ApplyTranscriptCleanup",
        {
            "words": [{"word_index": 13, "text": "Rob"}],
            "phrases": [{"start_word_index": 14, "end_word_index": 15, "text": "bye"}],
        },
        "Rob bye",
    ),
]


@pytest.mark.parametrize(("kind", "payload", "end"), WORDS)
def test_a_phrase_fixed_in_between_moves_no_suggestion(show, kind, payload, end) -> None:
    item = _suggest(show, kind, track_id="host", **payload)
    _fix(show, 3, 5, "ShareCut")
    assert _approve(show, item) == {}
    assert _said(show).split("about ")[1].startswith(end)


def test_a_batch_of_fixes_shows_the_host_what_changes(show) -> None:
    fixes = [
        {"word_index": 13, "text": "Rob"},
        {"word_index": 14, "text": "anyway"},
        {"word_index": 0, "text": "We"},
        {"word_index": 1, "text": "tape"},
        {"word_index": 2, "text": "at"},
    ]
    item = _suggest(show, "VerifyTranscript", track_id="host", corrections=fixes)
    [card] = show.sync.ws.project.edit_decisions
    assert card.reason == (
        'Fix the transcript of track host: "Bob" to "Rob", "anyway", "we" to "We" and 2 more'
    )
    assert _suggest(show, "VerifyTranscript", track_id="host", corrections=fixes) == item
    for row in card.command_proposal.payload["corrections"]:
        del row["expected_text"]  # An earlier version held it without.
    with write_grant(WriteGrantKind.DISPATCHER):
        show.sync.ws.save()
    assert _suggest(show, "VerifyTranscript", track_id="host", corrections=fixes) == item
    assert _approve(show, item) == {}


@pytest.mark.parametrize("kind", ["SuppressLowAudibility", "SuppressBleed"])
def test_a_list_of_words_keeps_its_words(show, kind) -> None:
    item = _suggest(show, kind, words=[{"track_id": "host", "word_index": 14}])
    _fix(show, 3, 5, "ShareCut")
    assert _approve(show, item) == {}
    assert _said(show).endswith("about Bob (anyway) thanks")


_LAST = {"track_id": "host", "word_index": 14}
_WORD_CHOICES: list[Any] = [
    ("SuppressBleed", {"words": [_LAST]}),
    ("SuppressLowAudibility", {"words": [_LAST]}),
    ("SetTranscriptWordSuppressed", {**_LAST, "suppressed": True}),
]


@pytest.mark.parametrize(("kind", "payload"), _WORD_CHOICES)
def test_a_word_that_was_put_back_since_stays_heard(show, kind, payload) -> None:
    item = _suggest(show, kind, **payload)
    _fix(show, 3, 5, "ShareCut")
    for hide in (True, False):
        word = {"track_id": "host", "word_index": 12, "suppressed": hide}
        _submit(show, "SetTranscriptWordSuppressed", word, HOST_PERSON)
    said = _said(show)
    assert _approve(show, item) == {item: "held_times_changed"}
    assert _said(show) == said


@pytest.mark.parametrize(("kind", "payload"), _WORD_CHOICES)
def test_a_choice_that_was_there_then_or_for_another_word_holds_nothing_back(
    show, kind, payload
) -> None:
    _submit(show, "SetTranscriptWordSuppressed", {**_LAST, "suppressed": False}, HOST_PERSON)
    item = _suggest(show, kind, **payload)
    other = {"track_id": "host", "word_index": 2, "suppressed": False}
    _submit(show, "SetTranscriptWordSuppressed", other, HOST_PERSON)
    assert _approve(show, item) == {}
    assert _said(show).endswith("(anyway) thanks")


@pytest.mark.parametrize("together", [True, False])
@pytest.mark.parametrize(("kind", "payload"), _WORD_CHOICES)
def test_the_later_of_two_suggestions_for_a_word_wins(show, kind, payload, together) -> None:
    hide = _suggest(show, kind, **payload)
    back = _suggest(show, "SetTranscriptWordSuppressed", **_LAST, suppressed=False)
    clicks = [(hide, back)] if together else [(hide,), (back,)]
    assert [_approve(show, *click) for click in clicks] == [{}] * len(clicks)
    assert _said(show).endswith("anyway thanks")


def test_a_choice_made_after_an_assistants_own_stays(show) -> None:
    hide = _suggest(show, "SuppressBleed", words=[_LAST])
    back = _suggest(show, "SetTranscriptWordSuppressed", **_LAST, suppressed=False)
    assert _approve(show, back) == {}
    for choice in (True, False):
        word = {**_LAST, "suppressed": choice}
        _submit(show, "SetTranscriptWordSuppressed", word, HOST_PERSON)
    assert _approve(show, hide) == {hide: "held_times_changed"}
    assert _said(show).endswith("anyway thanks")


def test_a_list_with_a_word_that_was_never_there_breaks_no_other_suggestion(show) -> None:
    _suggest(show, "SuppressBleed", words=[{"track_id": "host", "word_index": 40}])
    show.cut(50, 51)
    item = _suggest(show, "SuppressBleed", words=[_LAST])
    assert _approve(show, item) == {}


def test_a_word_that_was_hidden_since_stays_hidden(show) -> None:
    item = _suggest(show, "SetTranscriptWordSuppressed", **_LAST, suppressed=False)
    _submit(show, "SetTranscriptWordSuppressed", {**_LAST, "suppressed": True}, HOST_PERSON)
    assert _approve(show, item) == {item: "held_times_changed"}
    assert _said(show).endswith("(anyway) thanks")


def test_a_cut_of_other_words_moves_no_suggestion(show) -> None:
    item = _suggest(show, "CorrectTranscriptWord", track_id="host", word_index=13, text="Rob")
    show.cut(4, 7)
    assert _approve(show, item) == {}
    assert _said(show).endswith("about Rob anyway thanks")


@pytest.mark.parametrize(
    ("first", "last", "text"), [(13, 13, "Robert"), (12, 13, "it"), (13, 14, "")]
)
def test_a_fix_of_words_that_changed_stays_pending(show, first, last, text) -> None:
    item = _suggest(show, "CorrectTranscriptWord", track_id="host", word_index=13, text="Rob")
    _fix(show, first, last, text)
    before = _said(show)
    assert _approve(show, item) == {item: "held_times_changed"}
    assert _said(show) == before


def test_a_mute_goes_with_a_word_that_was_spelled_right(show) -> None:
    item = _suggest(
        show, "SetTranscriptWordSuppressed", track_id="host", word_index=13, suppressed=True
    )
    _fix(show, 13, 13, "Rob")
    assert _approve(show, item) == {}
    assert _said(show).endswith("about (Rob) anyway thanks")


def test_a_delete_by_text_takes_the_place_it_was_suggested_for(show) -> None:
    item = _suggest(show, "RippleDeleteText", query="the launch", **RIPPLE)
    (card,) = show.sync.ws.project.edit_decisions
    assert "at 19" in card.reason
    show.cut(18.9, 19.9)
    assert _approve(show, item) == {item: "held_times_changed"}
    assert _said(show, "guest").endswith("and the launch was fun")


def test_deletes_by_text_approved_together_each_take_their_own(show) -> None:
    items = [
        _suggest(show, "RippleDeleteText", query="the launch", **RIPPLE),
        _suggest(show, "RippleDeleteText", query="the launch", at=23.0, **RIPPLE),
    ]
    assert items[0] != items[1]
    show.cut(8, 10)
    assert _approve(show, *items) == {}
    assert _layout(show, "guest")[-2:] == [(17.0, 20.8, 24.0), (20.2, 25.8, 30)]


def test_the_same_delete_by_text_is_asked_once(show) -> None:
    first = _suggest(show, "RippleDeleteText", query="the launch", **RIPPLE)
    show.cut(8, 10)
    assert _suggest(show, "RippleDeleteText", query="the launch", **RIPPLE) == first
    show.cut(17, 18)
    assert _suggest(show, "RippleDeleteText", query="the launch", **RIPPLE) != first


def test_a_move_by_text_goes_from_and_to_the_words_it_named(show) -> None:
    item = _suggest(show, "MoveByText", source_query="thanks", destination_query="the launch")
    show.cut(8, 10)
    assert _approve(show, item) == {}
    assert (18.0, 16.0, 16.8) in _layout(show)


def test_a_duplicated_project_can_approve_them(show, tmp_path) -> None:
    word = _suggest(show, "CorrectTranscriptWord", track_id="host", word_index=13, text="Rob")
    text = _suggest(show, "RippleDeleteText", query="the launch", **RIPPLE)
    _fix(show, 3, 5, "ShareCut")
    show.cut(8, 10)
    copy = copy_relocated_workspace(show.sync.ws.path, tmp_path / "copy", name="Copy")
    show.sync = DocumentSyncService.open(copy)
    assert _approve(show, word, text) == {}
    assert _said(show).endswith("about Rob anyway thanks")
    assert _said(show, "guest") == "sure went well and the launch was fun"


def _shift_words(show: Show, by: float) -> None:
    def shift(project: Any) -> None:
        words = [
            w.model_copy(update={"start": w.start + by, "end": w.end + by}) for w in _host(project)
        ]
        next(t for t in project.transcripts if t.track_id == "host").words = words

    with write_grant(WriteGrantKind.DISPATCHER):
        show.sync.ws.mutate("before", "after", shift)


def _host(project: Any) -> list[TranscriptWord]:
    return next(t.words for t in project.transcripts if t.track_id == "host")


def test_words_that_were_lined_up_again_are_still_the_same(show) -> None:
    item = _suggest(show, "CorrectTranscriptWord", track_id="host", word_index=13, text="Rob")
    _shift_words(show, 0.05)
    assert _approve(show, item) == {}
    assert _said(show).endswith("about Rob anyway thanks")


@pytest.mark.parametrize(
    ("kind", "payload", "code"),
    [
        ("CorrectTranscriptWord", {"word_index": 16, "text": "Rob"}, "word_index_out_of_range"),
        (
            "CorrectTranscriptWord",
            {"word_index": 13, "text": "Rob", "expected_text": "thing"},
            "transcript_changed",
        ),
        (
            "ApplyTranscriptCleanup",
            {"words": [{"word_index": 1, "text": "x"}, {"word_index": 99, "text": "y"}]},
            "word_index_out_of_range",
        ),
        (
            "VerifyTranscript",
            {"corrections": [{"word_index": 13, "text": "Rob", "expected_text": "thing"}]},
            "transcript_changed",
        ),
        (
            "VerifyTranscript",
            {"corrections": [{"word_index": 13, "text": "Rob", "source_id": "take2"}]},
            "transcript_not_found",
        ),
    ],
)
def test_words_that_are_not_there_are_refused_before_the_host_is_asked(
    show, kind, payload, code
) -> None:
    with pytest.raises(CodedError) as refused:
        _suggest(show, kind, track_id="host", **payload)
    assert refused.value.code == code
    assert show.sync.ws.project.edit_decisions == []


def test_a_mute_waits_for_the_fix_before_it_that_writes_its_word(show) -> None:
    _suggest(show, "CorrectTranscriptWord", track_id="host", word_index=13, text="Rob")
    mute = {"track_id": "host", "word_index": 13, "suppressed": True, "expected_text": "Rob"}
    assert _suggest(show, "SetTranscriptWordSuppressed", **mute)


@pytest.mark.parametrize(
    ("kind", "payload", "code"),
    [
        ("ResolveComment", {"comment_id": "nope", "by": "a"}, "comment_not_found"),
        (
            "MoveClips",
            {"clips": [{"clip_id": "nope", "track_id": "host", "timeline_start": 1.0}]},
            "clip_not_found",
        ),
        ("DeleteClip", {"clip_ids": ["nope"], "mode": "ripple"}, "clip_not_found"),
    ],
)
def test_an_item_that_is_not_there_is_refused_before_the_host_is_asked(
    show, kind, payload, code
) -> None:
    with pytest.raises(CodedError) as refused:
        _suggest(show, kind, **payload)
    assert refused.value.code == code


def test_a_clip_that_a_waiting_restore_can_bring_back_can_be_named(show) -> None:
    show.cut(2, 4)
    show.sync.ws.reload()
    record = show.sync.ws.project.editorial.edit_log[-1]
    _suggest(show, "RestoreAppliedEdit", ids=[record.id])
    clips = [{"clip_id": "back-again", "track_id": "host", "timeline_start": 1.0}]
    assert _suggest(show, "MoveClips", clips=clips)


@pytest.mark.parametrize("kind", ["SuppressLowAudibility", "SuppressBleed"])
def test_a_rule_that_names_no_words_needs_no_earlier_step(show, kind) -> None:
    item = _suggest(show, kind, track_id="host")
    _fix(show, 3, 5, "ShareCut")
    history = show.sync.ws.project.history
    base = next(e for e in show.sync.ws.project.edit_decisions if e.id == item)
    assert base.command_proposal is not None
    step = next(e for e in history.entries if e.id == base.command_proposal.base_head_id)
    (show.sync.ws.path.parent / step.snapshot_file).unlink()
    assert "held_times_changed" not in _approve(show, item).values()


def test_a_suggestion_for_another_word_is_another_suggestion(show) -> None:
    def mute(index: int) -> str:
        return _suggest(
            show, "SetTranscriptWordSuppressed", track_id="host", word_index=index, suppressed=True
        )

    first = mute(13)
    assert mute(12) != first
    _fix(show, 3, 5, "ShareCut")
    assert mute(11) == first
    assert mute(13) != first


@pytest.mark.parametrize("change", ["cut", "fix"])
def test_the_other_word_of_a_stutter_is_left_alone(show, change) -> None:
    _stutter(show)
    item = _suggest(
        show, "SetTranscriptWordSuppressed", track_id="host", word_index=7, suppressed=True
    )
    if change == "cut":
        show.cut(7.21, 7.45)
    else:
        _fix(show, 7, 7, "")
    before = _said(show)
    assert before.count("I") == 1
    assert _approve(show, item) == {item: "held_times_changed"}
    assert _said(show) == before


def test_a_delete_by_text_takes_the_copy_it_was_suggested_for(show) -> None:
    show.send("DuplicateSegment", {"source_start": 18, "source_end": 21, "insert_at": 0})
    first = _suggest(show, "RippleDeleteText", query="the launch", at=1.0, **RIPPLE)
    second = _suggest(show, "RippleDeleteText", query="the launch", at=22.0, **RIPPLE)
    assert first != second
    show.cut(8, 10)
    guest = _layout(show, "guest")
    assert _approve(show, second) == {}
    assert _layout(show, "guest")[:2] == guest[:2]
    show.cut(0, 3)
    assert _approve(show, first) == {first: "held_times_changed"}


def test_a_mute_of_a_stutter_that_was_joined_stays_pending(show) -> None:
    _stutter(show)
    item = _suggest(
        show, "SetTranscriptWordSuppressed", track_id="host", word_index=7, suppressed=True
    )
    _fix(show, 6, 7, "I")
    assert _approve(show, item) == {item: "held_times_changed"}


def test_a_copy_beside_the_one_that_was_cut_is_left_alone(show) -> None:
    show.send("DuplicateSegment", {"source_start": 19, "source_end": 21, "insert_at": 21})
    beside = _suggest(show, "RippleDeleteText", query="the launch", at=19.0, **RIPPLE)
    show.cut(19, 21)
    assert _approve(show, beside) == {beside: "held_times_changed"}


def test_a_teaser_made_since_is_left_alone(show) -> None:
    item = _suggest(show, "RippleDeleteText", query="the launch", **RIPPLE)
    show.send("DuplicateSegment", {"source_start": 18, "source_end": 21, "insert_at": 0})
    show.cut(21, 24)
    assert _approve(show, item) == {item: "held_times_changed"}


def test_a_teaser_is_left_alone_when_half_of_the_phrase_was_cut(show) -> None:
    item = _suggest(show, "RippleDeleteText", query="the launch", at=19.0, **RIPPLE)
    show.send("DuplicateSegment", {"source_start": 18, "source_end": 21, "insert_at": 0})
    show.cut(22.9, 24)
    assert _approve(show, item) == {item: "held_times_changed"}
