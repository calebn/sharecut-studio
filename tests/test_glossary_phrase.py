"""A learned fix changes what was said as one phrase, and leaves the sentence written as one."""

from __future__ import annotations

import pytest

from podcast_mcp.edits.glossary_match import (
    find_glossary_phrase_matches,
    find_glossary_word_matches,
)
from podcast_mcp.models import TranscriptWord
from podcast_mcp.project.transcript_context import ReplacementRule


def _said(text: str, pause_after: str | None = None) -> list[TranscriptWord]:
    words, at = [], 0.0
    for word in text.split():
        words.append(TranscriptWord(text=word, start=at, end=at + 0.3))
        at += 15.0 if word == pause_after else 0.4
    return words


def _fixed(words: list[TranscriptWord], match: str, replace: str, kind: str) -> str:
    rule = ReplacementRule(match, replace, kind)
    find = find_glossary_word_matches if kind == "word" else find_glossary_phrase_matches
    texts = [word.text for word in words]
    for start, end, text in reversed(find(words, rule, set())):
        texts[start : end + 1] = [text]
    return " ".join(texts)


@pytest.mark.parametrize("kind", ["phrase", "homophone"])
def test_a_phrase_stops_at_the_end_of_a_sentence(kind: str) -> None:
    said = _said("We use data dog daily. Then we looked at the data. Dog owners were happy.")
    assert _fixed(said, "data dog", "Datadog", kind) == (
        "We use Datadog daily. Then we looked at the data. Dog owners were happy."
    )


@pytest.mark.parametrize("mark", ["\u3002", "\uff01", "\uff1f", "\u061f"])
def test_a_phrase_stops_at_the_marks_of_other_languages(mark: str) -> None:
    said = f"we saw data{mark} dog owners"
    assert _fixed(_said(said), "data dog", "Datadog", "homophone") == said


def test_a_phrase_stops_at_a_long_pause() -> None:
    said = "We have data dog owners"
    assert "Datadog" in _fixed(_said(said), "data dog", "Datadog", "homophone")
    assert _fixed(_said(said, pause_after="data"), "data dog", "Datadog", "homophone") == said


@pytest.mark.parametrize(
    ("said", "match", "replace"),
    [
        ("Ask Mr. Beest now.", "mr beest", "MrBeast"),
        ("On yahoo! finance today.", "yahoo! finance", "Yahoo Finance"),
        ("The post- gres server.", "post gres", "Postgres"),
        ("Go D.C. united.", "dc united", "D.C. United"),
        ("Ask Ph.D. studant.", "phd studant", "PhD student"),
        ("N P M installs.", "n p m", "npm"),
    ],
)
def test_a_period_or_mark_inside_a_name_is_no_end(said: str, match: str, replace: str) -> None:
    assert replace in _fixed(_said(said), match, replace, "homophone")


@pytest.mark.parametrize(
    ("said", "match", "replace", "fixed"),
    [
        ("Clear the cash. Cash is hard.", "cash", "cache", "Clear the cache. Cache is hard."),
        ("“Kernal panics.", "kernal", "kernel", "“Kernel panics."),
        ("Adidas is one. Adidas is two.", "Adidas", "adidas", "adidas is one. adidas is two."),
        ("I phone home. Eyephone it is.", "eyephone", "iPhone", "I phone home. iPhone it is."),
        ("We said Cash here.", "cash", "cache", "We said cache here."),
        ("OK, go.", "ok", "okay", "Okay, go."),
        ("完成。 Kernal works.", "kernal", "kernel", "完成。 Kernel works."),
    ],
)
def test_a_sentence_keeps_its_capital(said: str, match: str, replace: str, fixed: str) -> None:
    assert _fixed(_said(said), match, replace, "word") == fixed


@pytest.mark.parametrize(
    ("said", "match", "replace", "kind", "fixed"),
    [
        (
            "Caleb is here. Caleb Newton, that is.",
            "caleb",
            "Caleb Newton",
            "word",
            "Caleb Newton is here. Caleb Newton, that is.",
        ),
        (
            "We saw New York and New York City.",
            "new york",
            "New York City",
            "phrase",
            "We saw New York City and New York City.",
        ),
        (
            "Ask Johnson & Johnson.",
            "johnson",
            "Johnson & Johnson",
            "word",
            "Ask Johnson & Johnson.",
        ),
        ("Do a q now.", "q", "Q & A", "word", "Do a Q & A now."),
        ("Is it Q & A.", "q & a", "Q & A time", "phrase", "Is it Q & A time."),
        ("The Jim Jones' show.", "jim", "Jim Jones", "word", "The Jim Jones' show."),
        ("Caleb Newton's show.", "caleb", "Caleb Newton", "word", "Caleb Newton's show."),
        (
            "Ask newton or Caleb Newton.",
            "newton",
            "Caleb Newton",
            "word",
            "Ask Caleb Newton or Caleb Newton.",
        ),
    ],
)
def test_a_rule_that_adds_to_a_name_adds_it_once(
    said: str, match: str, replace: str, kind: str, fixed: str
) -> None:
    once = _fixed(_said(said), match, replace, kind)
    assert once == fixed
    assert _fixed(_said(once), match, replace, kind) == once


@pytest.mark.parametrize(
    ("said", "match", "replace", "kind", "fixed"),
    [
        (
            "Ask Jonn\u2019s, Jonn's. The Jonns.",
            "jonn",
            "John",
            "word",
            "Ask John\u2019s, John's. The Jonns.",
        ),
        ("My Jonn Smyth's dog.", "jonn smyth", "John Smith", "phrase", "My John Smith's dog."),
        ("A data dog's owner.", "data dog", "Datadog", "homophone", "A Datadog's owner."),
        (
            "See Caleb's and Caleb Newton's.",
            "caleb",
            "Caleb Newton",
            "word",
            "See Caleb Newton's and Caleb Newton's.",
        ),
        ("See Caleb Newton's.", "newton", "Caleb Newton", "word", "See Caleb Newton's."),
        ("The Share cut\u2019s in.", "share cuts", "ShareCuts", "homophone", "The ShareCuts in."),
        (
            "Ask everyone\u2019s dog.",
            "everyones",
            "everybody's",
            "homophone",
            "Ask everybody's dog.",
        ),
        ("At Wendys. Wendy's too.", "wendy's", "Wendys", "word", "At Wendys. Wendys too."),
    ],
)
def test_an_s_that_shows_an_owner_stays(
    said: str, match: str, replace: str, kind: str, fixed: str
) -> None:
    assert _fixed(_said(said), match, replace, kind) == fixed
    assert _fixed(_said(fixed), match, replace, kind) == fixed


@pytest.mark.parametrize("kept", ["jonn", "jonn's"])
def test_a_name_that_is_to_stay_does_so_with_an_s(kept: str) -> None:
    rule = ReplacementRule("jonn", "John", "word")
    assert find_glossary_word_matches(_said("Jonn's dog"), rule, {kept}) == []
