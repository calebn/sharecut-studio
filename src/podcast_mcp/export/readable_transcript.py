from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import chain

from podcast_mcp.util.sentences import CLOSERS, SENTENCE_MARKS
from podcast_mcp.util.word_spacing import is_unspaced, spaced, word_count

# Chinese and Japanese have no space after a sentence.
_AFTER_SENTENCE = re.compile(
    "(?<=[\u3002\uff01\uff1f])(?=[^\u3002\uff01\uff1f\u300d\u300f\uff09\u201d\u2019])"
)

_BLANKS = re.compile(r"[ \t]+")
_PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n+")


@dataclass(frozen=True)
class ReadableEntry:
    speaker: str
    start: float
    text: str


@dataclass(frozen=True)
class ReadableTurn:
    speaker: str
    start: float
    entries: tuple[str, ...]

    @property
    def paragraphs(self) -> tuple[str, ...]:
        return _paragraphs(self.entries)


def readable_turns(entries: Iterable[ReadableEntry]) -> tuple[ReadableTurn, ...]:
    turns: list[ReadableTurn] = []
    for entry in sorted(entries, key=lambda item: item.start):
        raw = entry.text
        text = raw.strip() if "\t" not in raw and "  " not in raw else _BLANKS.sub(" ", raw).strip()
        if not text:
            continue
        if turns and turns[-1].speaker == entry.speaker:
            previous = turns[-1]
            turns[-1] = ReadableTurn(
                previous.speaker,
                previous.start,
                (*previous.entries, text),
            )
        else:
            turns.append(ReadableTurn(entry.speaker, entry.start, (text,)))
    return tuple(turns)


def _paragraphs(fragments: tuple[str, ...]) -> tuple[str, ...]:
    paragraphs: list[str] = []
    current: list[str] = []
    length = 0

    def end_paragraph() -> None:
        nonlocal length
        paragraphs.append(spaced(current))
        current.clear()
        length = 0

    def append_text(text: str) -> None:
        nonlocal length
        words = text.split()
        # Only the marks of Chinese and Japanese are split after.
        for word in (
            words if text.isascii() else chain.from_iterable(map(_AFTER_SENTENCE.split, words))
        ):
            current.append(word)
            length += max(1, word_count(word)) if is_unspaced(word) else 1
            if length >= 80 and word.rstrip(CLOSERS).endswith(SENTENCE_MARKS):
                end_paragraph()

    for fragment in fragments:
        parts = (fragment,) if "\n" not in fragment else _PARAGRAPH_BREAK.split(fragment)
        for index, part in enumerate(parts):
            append_text(part)
            if index < len(parts) - 1 and current:
                end_paragraph()
        if len(fragments) > 1 and length >= 160:
            end_paragraph()
    if current:
        end_paragraph()
    return tuple(paragraphs)
