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
