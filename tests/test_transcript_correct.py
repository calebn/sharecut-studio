from __future__ import annotations

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.transcript_correct import (
    TranscriptTextChangedError,
    apply_transcript_corrections,
    correct_phrase,
    correct_word,
    list_low_confidence,
    require_word_text,
    run_user_transcript_edit,
    set_word_automatic,
    set_word_suppressed,
    set_words_ignored,
    transcript_word_record,
    verify_words,
)
from podcast_mcp.edits.transcript_replace import plan_transcript_replacement
from podcast_mcp.engines.asr_silence import flag_words_without_acoustic_evidence
from podcast_mcp.engines.transcript_sync import rebuild_combined
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord


class _NoSpeechEvidence:
    def has_speech(self, track_id: str, start: float, end: float) -> bool:
        return False


_NO_SPEECH = _NoSpeechEvidence()


def test_correct_word_and_low_confidence() -> None:
    p = EpisodeProject.create("tc", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="teh", start=0.0, end=0.5, confidence=0.4),
                TranscriptWord(text="end", start=1.0, end=1.5, confidence=0.95),
            ],
        )
    ]
    low = list_low_confidence(p, threshold=0.7)
    assert len(low) == 1
    assert low[0]["text"] == "teh"
    assert low[0]["source_id"] is None
    assert low[0]["word_index"] == 0
    correct_word(p, "host", 0, "the")
    assert p.transcripts[0].words[0].text == "the"
    assert p.transcripts[0].words[0].confidence == 1.0


def test_correct_word_drops_stale_aligner_evidence() -> None:
    p = EpisodeProject.create("tc-ev", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(
                    text="their",
                    start=0.0,
                    end=0.5,
                    alignment_score=0.004,
                    suspect_hallucination=True,
                ),
                TranscriptWord(
                    text="same",
                    start=1.0,
                    end=1.5,
                    alignment_score=0.004,
                    suspect_hallucination=True,
                ),
            ],
        )
    ]
    correct_word(p, "host", 0, "Caleb")
    fixed = p.transcripts[0].words[0]
    assert fixed.alignment_score is None and fixed.suspect_hallucination is False
    # The evidence signal cannot bring the flag back on the corrected word.
    assert (
        flag_words_without_acoustic_evidence(
            [fixed], min_score=0.01, evidence=_NO_SPEECH, track_id="host"
        )
        == 0
    )
    # Same text: nothing to invalidate.
    correct_word(p, "host", 1, "same")
    kept = p.transcripts[0].words[1]
    assert kept.alignment_score == 0.004 and kept.suspect_hallucination is True


def test_correct_phrase_words_have_no_aligner_evidence() -> None:
    p = EpisodeProject.create("tc-ph", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(
                    text="their",
                    start=0.0,
                    end=0.5,
                    alignment_score=0.004,
                    suspect_hallucination=True,
                )
            ],
        )
    ]
    correct_phrase(p, "host", 0, 0, "Caleb")
    words = p.transcripts[0].words
    assert words[0].alignment_score is None and not words[0].suspect_hallucination
    assert (
        flag_words_without_acoustic_evidence(
            words, min_score=0.01, evidence=_NO_SPEECH, track_id="host"
        )
        == 0
    )


def test_set_word_suppressed_toggles_and_leaves_combined_alone() -> None:
    p = EpisodeProject.create("tc-sup", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.0, end=0.5, confidence=0.9),
                TranscriptWord(text="world", start=0.6, end=1.0, confidence=0.9),
            ],
        )
    ]
    out = set_word_suppressed(p, "host", 1, True)
    assert out["suppressed"] is True
    assert p.transcripts[0].words[1].suppressed is True
    assert p.transcripts[0].words[1].audibility_locked is True
    assert p.combined_transcript is None
    rebuild_combined(p, defaults=load_defaults())
    assert p.combined_transcript is not None
    combined_text = " ".join(u.text for u in p.combined_transcript.utterances)
    assert "world" not in combined_text

    out2 = set_word_suppressed(p, "host", 1, False)
    assert out2["suppressed"] is False
    assert p.transcripts[0].words[1].suppressed is False
    assert p.transcripts[0].words[1].audibility_locked is True
    rebuild_combined(p, defaults=load_defaults())
    combined_text2 = " ".join(u.text for u in p.combined_transcript.utterances)
    assert "world" in combined_text2


def test_set_word_automatic_clears_lock_leaves_suppressed() -> None:
    p = EpisodeProject.create("tc-auto", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.0, end=0.5, confidence=0.9),
                TranscriptWord(text="world", start=0.6, end=1.0, confidence=0.9),
            ],
        )
    ]
    set_word_suppressed(p, "host", 1, True)
    assert p.transcripts[0].words[1].audibility_locked is True

    out = set_word_automatic(p, "host", 1)
    assert out == {
        "track_id": "host",
        "source_id": None,
        "word_index": 1,
        "suppressed": True,
        "audibility_locked": False,
        "text": "world",
    }
    word = p.transcripts[0].words[1]
    assert word.audibility_locked is False
    # suppressed is untouched by the unlock itself.
    assert word.suppressed is True


def test_set_word_automatic_out_of_range_raises() -> None:
    p = EpisodeProject.create("tc-auto-oob", "/tmp")
    p.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="hi", start=0.0, end=0.5)])
    ]
    with pytest.raises(ValueError, match="word_index out of range"):
        set_word_automatic(p, "host", 5)


def _ignore_project() -> EpisodeProject:
    p = EpisodeProject.create("tc-ignore", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="so", start=0.0, end=0.3, confidence=0.9),
                TranscriptWord(text="um", start=0.3, end=0.5, confidence=0.9),
                TranscriptWord(text="like", start=0.5, end=0.8, confidence=0.9),
                TranscriptWord(text="hi", start=0.8, end=1.0, confidence=0.9),
            ],
        )
    ]
    return p


def test_set_words_ignored_range() -> None:
    p = _ignore_project()
    out = set_words_ignored(p, "host", 1, 2, True)
    assert out == {
        "track_id": "host",
        "source_id": None,
        "start_word_index": 1,
        "end_word_index": 2,
        "ignored": True,
        "changed": 2,
    }
    words = p.transcripts[0].words
    assert [w.ignored for w in words] == [False, True, True, False]


def test_set_words_ignored_restore() -> None:
    p = _ignore_project()
    set_words_ignored(p, "host", 1, 2, True)
    out = set_words_ignored(p, "host", 1, 2, False)
    assert out["changed"] == 2
    assert all(not w.ignored for w in p.transcripts[0].words)


def test_set_words_ignored_noop_reports_zero_changed() -> None:
    p = _ignore_project()
    set_words_ignored(p, "host", 1, 2, True)
    out = set_words_ignored(p, "host", 1, 2, True)
    assert out["changed"] == 0


def test_set_words_ignored_bad_range_raises() -> None:
    p = _ignore_project()
    with pytest.raises(ValueError):
        set_words_ignored(p, "host", -1, 1, True)
    with pytest.raises(ValueError):
        set_words_ignored(p, "host", 0, 99, True)
    with pytest.raises(ValueError):
        set_words_ignored(p, "host", 2, 1, True)
    with pytest.raises(ValueError):
        set_words_ignored(p, "missing-track", 0, 1, True)


def test_set_words_ignored_does_not_touch_text_or_combined() -> None:
    p = _ignore_project()
    rebuild_combined(p, defaults=load_defaults())
    before_text = " ".join(
        u.text for u in (p.combined_transcript.utterances if p.combined_transcript else [])
    )
    set_words_ignored(p, "host", 1, 2, True)
    assert [w.text for w in p.transcripts[0].words] == ["so", "um", "like", "hi"]
    after_text = " ".join(
        u.text for u in (p.combined_transcript.utterances if p.combined_transcript else [])
    )
    assert after_text == before_text


def test_apply_transcript_corrections_word_and_phrase() -> None:
    p = EpisodeProject.create("tc", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="Shotterfield", start=1.0, end=2.0, confidence=0.3),
                TranscriptWord(text="end", start=2.0, end=3.0, confidence=0.95),
            ],
        )
    ]
    n = apply_transcript_corrections(
        p,
        "host",
        source="person",
        words=[{"word_index": 1, "text": "done."}],
        phrases=[{"start_word_index": 0, "end_word_index": 0, "text": "Shot of Truth"}],
    )
    assert n == 2
    words = p.transcripts[0].words
    assert [w.text for w in words] == ["Shot", "of", "Truth", "done."]
    assert words[0].start == 1.0
    assert words[-1].end == 3.0


def test_apply_transcript_corrections_does_not_touch_combined_itself() -> None:
    p = EpisodeProject.create("bulk", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="one", start=0, end=1),
                TranscriptWord(text="two", start=1, end=2),
            ],
        )
    ]
    rebuild_combined(p, defaults=load_defaults())
    stored = p.combined_transcript
    assert (
        apply_transcript_corrections(
            p,
            "host",
            source="person",
            words=[{"word_index": 0, "text": "first"}, {"word_index": 1, "text": "second"}],
        )
        == 2
    )
    assert p.combined_transcript is stored
    assert [word.text for word in p.transcripts[0].words] == ["first", "second"]


def test_apply_corrections_keep_evidence_carries_phrase_evidence() -> None:
    p = EpisodeProject.create("keep-evidence", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="a", start=0.0, end=0.5, alignment_score=0.9),
                TranscriptWord(
                    text="b",
                    start=0.5,
                    end=1.0,
                    alignment_score=0.004,
                    suspect_hallucination=True,
                ),
                TranscriptWord(text="c", start=1.0, end=1.5),
            ],
        )
    ]
    apply_transcript_corrections(
        p,
        "host",
        source="person",
        phrases=[{"start_word_index": 0, "end_word_index": 1, "text": "x y z"}],
        keep_evidence=True,
    )
    words = p.transcripts[0].words
    assert [w.text for w in words[:3]] == ["x", "y", "z"]
    for w in words[:3]:
        assert w.alignment_score == 0.004
        assert w.suspect_hallucination is True
    assert words[3].text == "c"
    assert words[3].alignment_score is None
    assert words[3].suspect_hallucination is False

    apply_transcript_corrections(
        p,
        "host",
        source="person",
        words=[{"word_index": 0, "text": "z"}],
        keep_evidence=True,
    )
    assert p.transcripts[0].words[0].text == "z"
    assert p.transcripts[0].words[0].alignment_score == 0.004
    assert p.transcripts[0].words[0].suspect_hallucination is True

    apply_transcript_corrections(
        p,
        "host",
        source="person",
        words=[{"word_index": 0, "text": "zz"}],
    )
    assert p.transcripts[0].words[0].text == "zz"
    assert p.transcripts[0].words[0].alignment_score is None
    assert p.transcripts[0].words[0].suspect_hallucination is False


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "\u200b",  # zero-width space
        "\ufeff",  # byte-order mark
        "\u2060",  # word joiner
        "\u200e",  # left-to-right mark
        "\x00",  # NUL
        " \u200b\ufeff\u2060\u200e\x00\t ",
    ],
)
def test_correct_word_rejects_empty_or_invisible_text(text: str) -> None:
    p = EpisodeProject.create("tc-empty", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.0, end=0.5, confidence=0.9),
            ],
        )
    ]
    with pytest.raises(ValueError, match="must not be empty"):
        correct_word(p, "host", 0, text)
    # word left untouched
    assert p.transcripts[0].words[0].text == "hello"


def test_correct_word_allows_visible_text_with_format_characters() -> None:
    p = EpisodeProject.create("tc-visible", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="hello", start=0.0, end=0.5, confidence=0.9)],
        )
    ]

    correct_word(p, "host", 0, "\u200bhello\ufeff")

    assert p.transcripts[0].words[0].text == "\u200bhello\ufeff"


def test_edits_layer_corrections_do_not_flag_user_edited() -> None:
    p = EpisodeProject.create("tc", "/tmp")
    p.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="teh", start=0.0, end=0.5)])
    ]
    apply_transcript_corrections(
        p, "host", source="person", words=[{"word_index": 0, "text": "the"}]
    )
    assert p.transcripts[0].words[0].text == "the"
    assert p.transcripts[0].user_edited is False


def test_user_edit_flags_only_the_resolved_transcript() -> None:
    p = EpisodeProject.create("tc", "/tmp")
    p.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="teh", start=0.0, end=0.5)]),
        Transcript(
            track_id="host",
            source_id="b",
            words=[TranscriptWord(text="x", start=0.0, end=0.5)],
        ),
    ]
    run_user_transcript_edit(p, "host", lambda q: correct_word(q, "host", 0, "the"))
    assert p.transcripts[0].user_edited is True
    assert p.transcripts[1].user_edited is False


def test_user_edit_noop_does_not_flag() -> None:
    p = EpisodeProject.create("tc", "/tmp")
    p.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="hi", start=0.0, end=0.5)])
    ]
    assert run_user_transcript_edit(p, "host", lambda q: verify_words(q, "host", [])) == 0
    assert p.transcripts[0].user_edited is False


def test_transcript_word_record_includes_source_id() -> None:
    tr = Transcript(
        track_id="host", source_id="s1", words=[TranscriptWord(text="a", start=1.0, end=1.2)]
    )
    assert transcript_word_record(tr, 0) == {
        "track_id": "host",
        "source_id": "s1",
        "word_index": 0,
        "text": "a",
        "start": 1.0,
        "end": 1.2,
    }


def _stale_guard_project() -> EpisodeProject:
    p = EpisodeProject.create("tc-stale", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="teh", start=0.0, end=0.5),
                TranscriptWord(text=" quick", start=0.5, end=1.0),
                TranscriptWord(text="fox", start=1.0, end=1.5),
            ],
        )
    ]
    return p


def test_require_word_text_none_skips_check() -> None:
    p = _stale_guard_project()
    require_word_text(p, "host", 0, 0, None)


@pytest.mark.parametrize(
    ("start", "end", "expected_text"),
    [
        (0, 0, "teh"),
        (1, 2, "quick   fox"),
        (0, 2, " teh quick fox "),
    ],
)
def test_require_word_text_matches(start: int, end: int, expected_text: str) -> None:
    p = _stale_guard_project()
    require_word_text(p, "host", start, end, expected_text)


def test_require_word_text_mismatch_single_word_raises() -> None:
    p = _stale_guard_project()
    with pytest.raises(TranscriptTextChangedError) as exc_info:
        require_word_text(p, "host", 0, 0, "the")
    assert str(exc_info.value) == (
        "Transcript word 0 on track 'host' changed since you read it, "
        "so the edit was not applied. Re-read the transcript and try again."
    )


def test_require_word_text_mismatch_phrase_raises() -> None:
    p = _stale_guard_project()
    with pytest.raises(TranscriptTextChangedError) as exc_info:
        require_word_text(p, "host", 1, 2, "quick dog")
    assert str(exc_info.value) == (
        "Transcript words 1-2 on track 'host' changed since you read them, "
        "so the edit was not applied. Re-read the transcript and try again."
    )


def test_require_word_text_case_sensitive() -> None:
    p = _stale_guard_project()
    with pytest.raises(TranscriptTextChangedError):
        require_word_text(p, "host", 0, 0, "Teh")


def test_transcript_text_changed_error_is_value_error() -> None:
    assert issubclass(TranscriptTextChangedError, ValueError)


@pytest.mark.parametrize(("start", "end"), [(5, 5), (1, 3)])
def test_require_word_text_vanished_range_raises(start: int, end: int) -> None:
    p = _stale_guard_project()
    with pytest.raises(TranscriptTextChangedError):
        require_word_text(p, "host", start, end, "anything")


def test_require_word_text_unknown_track_raises() -> None:
    p = _stale_guard_project()
    with pytest.raises(TranscriptTextChangedError):
        require_word_text(p, "missing-track", 0, 0, "anything")


@pytest.mark.parametrize(("start", "end"), [(2, 1), (-1, 0)])
def test_require_word_text_malformed_range_does_not_raise(start: int, end: int) -> None:
    p = _stale_guard_project()
    require_word_text(p, "host", start, end, "anything")


def _said(*texts: str) -> EpisodeProject:
    p = EpisodeProject.create("tc-said", "/tmp")
    words = [
        TranscriptWord(text=text, start=n, end=n + 0.5, suppressed=text == "alot", confidence=0.4)
        for n, text in enumerate(texts)
    ]
    p.transcripts = [Transcript(track_id="host", words=words)]
    return p


def test_a_word_fixed_to_several_becomes_that_many() -> None:
    p = _said("we", "alot", "do")
    correct_word(p, "host", 1, " a  lot ")
    words = p.transcripts[0].words
    assert [w.text for w in words] == ["we", "a", "lot", "do"]
    assert [(w.start, w.end) for w in words[1:3]] == [(1.0, 1.25), (1.25, 1.5)]
    # What was known of the word stays: it is still muted, and now sure.
    assert [(w.suppressed, w.confidence) for w in words[1:3]] == [(True, 1.0)] * 2
    assert plan_transcript_replacement(_unmuted(p), "a lot", "much").preview().count == 1


def _unmuted(p: EpisodeProject) -> EpisodeProject:
    for word in p.transcripts[0].words:
        word.suppressed = False
    return p


def test_a_batch_with_a_word_that_becomes_several_keeps_to_its_numbers() -> None:
    p = _said("alot", "off", "thing", "their", "go")
    count = apply_transcript_corrections(
        p,
        "host",
        source="person",
        words=[
            {"word_index": 0, "text": "a lot"},
            {"word_index": 1, "text": "of"},
            {"word_index": 4, "text": "goes on"},
        ],
        phrases=[{"start_word_index": 2, "end_word_index": 3, "text": "things there"}],
    )
    assert count == 4
    assert [w.text for w in p.transcripts[0].words] == (
        ["a", "lot", "of", "things", "there", "goes", "on"]
    )


def test_a_batch_with_two_fixes_of_one_word_keeps_one() -> None:
    p = _said("one", "two", "three")
    apply_transcript_corrections(
        p,
        "host",
        source="person",
        words=[
            {"word_index": 0, "text": "oh no"},
            {"word_index": 0, "text": "won it"},
            {"word_index": 1, "text": "to be"},
        ],
        phrases=[{"start_word_index": 1, "end_word_index": 2, "text": "too free"}],
    )
    assert [w.text for w in p.transcripts[0].words] == ["won", "it", "too", "free"]


@pytest.mark.parametrize(
    ("typed", "words"),
    [
        ("Bonjour !", ["Bonjour !"]),
        ("Bonjour\u00a0! \u00c7a va ?", ["Bonjour\u00a0!", "\u00c7a", "va ?"]),
        ("yes - no", ["yes -", "no"]),
        ("\u00ab non \u00bb", ["\u00ab non \u00bb"]),
        ("salt & pepper", ["salt", "&", "pepper"]),
        ("\u2026", ["\u2026"]),
    ],
)
def test_a_mark_on_its_own_stays_with_the_word_beside_it(typed: str, words: list[str]) -> None:
    fixed = _said("hello", "there")
    correct_word(fixed, "host", 0, typed)
    assert [w.text for w in fixed.transcripts[0].words] == [*words, "there"]
    phrase = _said("hello", "there", "you")
    correct_phrase(phrase, "host", 0, 1, typed)
    assert [w.text for w in phrase.transcripts[0].words] == [*words, "you"]


def test_replace_finds_a_word_with_a_space_before_its_mark() -> None:
    plan = plan_transcript_replacement(_said("Bonjour !"), "bonjour", "Salut")
    assert [match.after for match in plan.preview().matches] == ["Salut !"]


def test_a_word_with_no_length_shares_its_time_out() -> None:
    p = _said("alot")
    p.transcripts[0].words[0].end = p.transcripts[0].words[0].start = 3.0
    correct_word(p, "host", 0, "a lot of")
    assert [(w.start, w.end) for w in p.transcripts[0].words] == [(3.0, 3.0)] * 3


def test_a_phrase_cannot_become_a_word_nobody_can_see() -> None:
    p = _said("one", "two")
    with pytest.raises(ValueError, match="must not be empty"):
        correct_phrase(p, "host", 0, 1, "\u200b")
    assert [w.text for w in p.transcripts[0].words] == ["one", "two"]
    correct_phrase(p, "host", 0, 1, "yes \u200b sir")
    assert [w.text for w in p.transcripts[0].words] == ["yes", "sir"]


@pytest.mark.parametrize("said", ["caf\u00e9", "cafe\u0301"])
@pytest.mark.parametrize("typed", ["caf\u00e9", "cafe\u0301"])
def test_replace_finds_an_accent_however_it_is_typed(said: str, typed: str) -> None:
    assert plan_transcript_replacement(_said(said), typed, "bar").preview().count == 1


def _timed(*words: tuple[str, float, float], **flags: dict[str, object]) -> EpisodeProject:
    p = EpisodeProject.create("timed", "/tmp")
    said = [TranscriptWord(text=t, start=a, end=b, **flags.get(t, {})) for t, a, b in words]
    p.transcripts = [Transcript(track_id="host", words=said)]
    return p


_MET = (
    ("I", 0.0, 0.1),
    ("met", 0.1, 0.5),
    ("damn", 0.5, 0.9),
    ("congratulatons", 0.9, 2.0),
    ("a", 2.0, 2.1),
    ("day.", 2.1, 2.4),
)


def _times(p: EpisodeProject) -> dict[str, tuple[float, float]]:
    return {w.text: (w.start, w.end) for w in p.transcripts[0].words}


@pytest.mark.parametrize(
    ("typed", "new"),
    [
        ("I met damn congratulations a day.", {"congratulations": (0.9, 2.0)}),
        ("I met damn good news a day.", {"good": (0.9, 1.45), "news": (1.45, 2.0)}),
        ("I met damn congratulatons once a day.", {"congratulatons": (0.9, 1.45)}),
        ("I met damn a day.", {}),
        ("I met damn congratulatons a day", {"day": (2.1, 2.4)}),
    ],
)
def test_a_fixed_phrase_leaves_the_words_that_stay_as_they_are(typed, new) -> None:
    was = {
        "damn": {"ignored": True, "speaker_match_track": "guest"},
        "met": {"suppressed": True, "audibility_locked": True, "audibility_status": "bleed"},
    }
    p = _timed(*_MET, **was)
    before = {
        w.text: w.model_dump(exclude={"text_source", "confidence"}) for w in p.transcripts[0].words
    }
    correct_phrase(p, "host", 0, 5, typed)
    after = {
        w.text: w.model_dump(exclude={"text_source", "confidence"}) for w in p.transcripts[0].words
    }
    assert [w.text for w in p.transcripts[0].words] == typed.split()
    assert {text: _times(p)[text] for text in new} == {
        text: pytest.approx(span) for text, span in new.items()
    }
    stayed = (before.keys() & after.keys()) - new.keys()
    assert {"met", "damn", "a"} <= stayed
    assert {text: after[text] for text in stayed} == {text: before[text] for text in stayed}


@pytest.mark.parametrize(
    ("typed", "said"),
    [
        ("I met congratulations a day.", ["congratulations"]),
        ("I met damned good news a day.", ["damned", "good", "news"]),
        ("I met congratulatons a day.", ["damn"]),
    ],
)
def test_a_muted_word_is_not_heard_again_when_the_phrase_around_it_is_fixed(typed, said) -> None:
    p = _timed(*_MET, damn={"ignored": True})
    correct_phrase(p, "host", 0, 5, typed)
    muted = [w for w in p.transcripts[0].words if w.ignored]
    assert [w.text for w in muted] == said
    assert muted[0].start == 0.5
    assert muted[-1].end >= 0.9


def test_a_hidden_word_stays_hidden_when_it_becomes_another_number_of_words() -> None:
    bleed = {"suppressed": True, "audibility_status": "bleed", "dominant_track": "guest"}
    p = _timed(*_MET, damn=bleed, congratulatons=bleed)
    correct_phrase(p, "host", 2, 3, "well good news")
    new = p.transcripts[0].words[2:5]
    assert [(w.text, w.suppressed, w.audibility_status, w.dominant_track) for w in new] == [
        (text, True, "bleed", "guest") for text in ("well", "good", "news")
    ]


def test_a_word_added_between_two_shares_the_time_of_one_that_is_heard() -> None:
    p = _timed(("so", 0.0, 0.4), ("damn", 0.4, 1.4), damn={"ignored": True})
    correct_phrase(p, "host", 0, 1, "so then damn")
    assert [(w.text, w.start, w.end, w.ignored) for w in p.transcripts[0].words] == [
        ("so", 0.0, 0.2, False),
        ("then", 0.2, 0.4, False),
        ("damn", 0.4, 1.4, True),
    ]
