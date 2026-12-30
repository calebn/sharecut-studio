from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import partial
from itertools import groupby
from typing import Any

from pydantic import BaseModel, ConfigDict

from podcast_mcp.edits.glossary_match import edge_outside_match
from podcast_mcp.edits.reworded_cuts import dropping_reworded_cuts
from podcast_mcp.edits.transcript_correct import (
    CutWordFix,
    rewrite_cut_words,
    rewritten_words,
    text_source_for_writer,
)
from podcast_mcp.engines.off_record import heard_transcripts, is_off_record
from podcast_mcp.engines.transcript_sync import all_words
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord
from podcast_mcp.models.words_revision import set_words
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.text import possessive_end, straight_apostrophes, with_possessive_end
from podcast_mcp.util.word_spacing import is_unspaced, letters_only, spaced


def _is_edge(char: str) -> bool:
    """A mark around a word, or the space before one ("Bonjour !")."""
    return char.isspace() or unicodedata.category(char).startswith("P")


def _token_parts(text: str) -> tuple[str, str, str]:
    start, end = 0, len(text)
    while start < end and _is_edge(text[start]):
        start += 1
    while end > start and _is_edge(text[end - 1]):
        end -= 1
    return text[:start], text[start:end], text[end:]


def _match_key(core: str, match_case: bool) -> str:
    """What two words must share to match: a typed ``'`` finds a curly one too.

    So does an accent typed as a character of its own, as some keyboards and files have it.
    """
    straight = straight_apostrophes(unicodedata.normalize("NFC", core))
    return straight if match_case else straight.casefold()


class TranscriptReplacementMatch(BaseModel):
    """One replacement row; field order is the wire key order."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    track_id: str
    source_id: str | None
    start_word_index: int
    end_word_index: int
    before: str
    after: str
    start: float
    end: float
    retimes_words: bool


class TranscriptReplacementPreview(BaseModel):
    """The replacement preview; field order is the wire key order."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    matches: list[TranscriptReplacementMatch]
    count: int
    skipped_words: int
    preview_token: str


@dataclass(frozen=True)
class TranscriptReplacement:
    transcript: Transcript
    start: int
    words: tuple[TranscriptWord, ...]
    tokens: tuple[str, ...]

    def record(self) -> dict[str, Any]:
        return {
            "track_id": self.transcript.track_id,
            "source_id": self.transcript.source_id,
            "start_word_index": self.start,
            "end_word_index": self.start + len(self.words) - 1,
            "before": spaced([word.text for word in self.words]),
            "after": spaced(self.tokens),
            "start": self.words[0].start,
            "end": self.words[-1].end,
            "retimes_words": len(self.words) != len(self.tokens),
        }

    def row(self) -> TranscriptReplacementMatch:
        return TranscriptReplacementMatch(**self.record())


@dataclass(frozen=True)
class TranscriptReplacementPlan:
    matches: tuple[TranscriptReplacement, ...]
    skipped_words: int
    token: str
    cut_matches: tuple[TranscriptReplacement, ...] = ()
    """The same in words that a cut took out, by their place in ``all_words``. Nobody sees them
    in the preview, but Restore brings them back."""

    def preview(self) -> TranscriptReplacementPreview:
        return TranscriptReplacementPreview(
            matches=[match.row() for match in self.matches],
            count=len(self.matches),
            skipped_words=self.skipped_words,
            preview_token=self.token,
        )


def _found_at(
    words: Sequence[TranscriptWord], at: int, asked: Sequence[str], match_case: bool
) -> int:
    """How many words from *at* on say *asked*, a word for each; 0 when they don't.

    The last may have an ``'s`` more ("Jonn's" for "Jonn").
    """
    said = words[at : at + len(asked)]
    if len(said) < len(asked) or any(word.suppressed or word.ignored for word in said):
        return 0
    keys = (_match_key(_token_parts(word.text)[1], match_case) for word in said)
    if not all(map(str.__eq__, asked[:-1], keys)):
        return 0
    last = _match_key(_token_parts(said[-1].text)[1], match_case)
    if last != asked[-1] and not possessive_end(asked[-1]):
        last = last.removesuffix(possessive_end(last))
    return len(asked) if last == asked[-1] else 0


def _found_unspaced_at(
    words: Sequence[TranscriptWord], at: int, letters: str, match_case: bool
) -> int:
    """How many whole words from *at* on read as *letters*, where a language has no spaces."""
    read = 0
    for index in range(at, len(words)):
        word = words[index]
        key = letters_only(_match_key(word.text, match_case))
        if word.suppressed or word.ignored or not letters.startswith(key, read):
            return 0
        if not key and not read:
            return 0  # A mark on its own: nothing starts there.
        read += len(key)
        if read == len(letters):
            return index - at + 1
    return 0


def _new_texts(
    selected: Sequence[TranscriptWord],
    asked: Sequence[tuple[str, str, str]],
    new_tokens: Sequence[str],
) -> tuple[str, ...]:
    """*new_tokens* with the marks, and the ``'s``, of the words they replace.

    A mark that the search has itself, as "Dr." and "50%" do, is replaced with the word. A new
    word with marks of its own takes no others.
    """
    parts = [_token_parts(word.text) for word in selected]
    leads, trails = [part[0] for part in parts], [part[2] for part in parts]
    alike = len(asked) == len(parts)
    for n in range(len(parts)) if alike else (0,):
        leads[n] = edge_outside_match(leads[n], asked[n][0], lead=True)
    for n in range(len(parts)) if alike else (-1,):
        trails[n] = edge_outside_match(trails[n], asked[n][2], lead=False)
    texts = list(new_tokens)
    if len(texts) != len(parts):
        inner = [""] * (len(texts) - 1)
        leads, trails = [leads[0], *inner], [*inner, trails[-1]]
    if not possessive_end(asked[-1][1]):
        texts[-1] = with_possessive_end(texts[-1], possessive_end(parts[-1][1]))
    own = map(_token_parts, texts)
    return tuple(
        ("" if has[0] else lead) + text + ("" if has[2] else trail)
        for has, lead, text, trail in zip(own, leads, texts, trails, strict=True)
    )


def _cut_runs(transcript: Transcript) -> list[tuple[int, list[TranscriptWord]]]:
    """The words that cuts took out, side by side, each run with its place in ``all_words``."""
    if not transcript.archived_words:
        return []
    placed = enumerate(all_words(transcript))
    runs = [list(run) for cut, run in groupby(placed, key=lambda row: row[1][1]) if cut]
    return [(run[0][0], [word for _place, (word, _cut) in run]) for run in runs]


def plan_transcript_replacement(
    project: EpisodeProject, search: str, replacement: str, *, match_case: bool = False
) -> TranscriptReplacementPlan:
    query = tuple(map(_token_parts, search.split()))
    new_tokens = tuple(replacement.split())
    asked = tuple(_match_key(core, match_case) for _lead, core, _trail in query)
    letters = letters_only("".join(asked))
    unspaced = is_unspaced(letters)
    if not letters or not (unspaced or all(asked)):
        raise CodedValueError("Enter a word or phrase to find.", code="empty_text")
    if not new_tokens or not all(any(char.isalnum() for char in token) for token in new_tokens):
        raise CodedValueError(
            "Each replacement token must contain a letter or number.",
            code="replacement_token_invalid",
        )
    find = (
        partial(_found_unspaced_at, letters=letters)
        if unspaced
        else partial(_found_at, asked=asked)
    )

    def found(
        transcript: Transcript, words: Sequence[TranscriptWord], first: int = 0
    ) -> Iterator[TranscriptReplacement]:
        index = 0
        while index < len(words):
            length = find(words, index, match_case=match_case)
            if not length:
                index += 1
                continue
            selected = tuple(words[index : index + length])
            tokens = _new_texts(selected, query, new_tokens)
            if tokens != tuple(word.text for word in selected):
                yield TranscriptReplacement(transcript, first + index, selected, tokens)
            index += length

    matches: list[TranscriptReplacement] = []
    cut_matches: list[TranscriptReplacement] = []
    skipped = 0
    keys = [transcript.key for transcript in project.transcripts]
    if len(set(keys)) != len(keys):
        raise CodedValueError(
            "Transcript source identities are ambiguous; regenerate the transcript.",
            code="transcript_source_ambiguous",
        )
    for transcript in heard_transcripts(project):
        skipped += sum(
            bool(word.suppressed or word.ignored) and not is_off_record(word)
            for word in transcript.words
        )
        matches += found(transcript, transcript.words)
        for first, words in _cut_runs(transcript):
            cut_matches += found(transcript, words, first)
    fingerprint = {
        "search": search,
        "replacement": replacement,
        "match_case": match_case,
        "matches": [
            {**match.record(), "words": [word.model_dump(mode="json") for word in match.words]}
            for match in matches
        ],
    }
    token = hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()
    return TranscriptReplacementPlan(tuple(matches), skipped, token, tuple(cut_matches))


def apply_transcript_replacement(project: EpisodeProject, plan: TranscriptReplacementPlan) -> int:
    with dropping_reworded_cuts(project):
        return _replace_matches(project, plan)


def _replace_matches(project: EpisodeProject, plan: TranscriptReplacementPlan) -> int:
    source = text_source_for_writer()
    for transcript in project.transcripts:
        # First, as the matches are the places of the words that no cut took.
        cut = [
            CutWordFix(match.start, match.start + len(match.words) - 1, match.tokens)
            for match in plan.cut_matches
            if match.transcript.key == transcript.key
        ]
        if cut:
            rewrite_cut_words(transcript, cut, source=source)
            transcript.user_edited = True
        matches = [match for match in plan.matches if match.transcript.key == transcript.key]
        if not matches:
            continue
        words: list[TranscriptWord] = []
        cursor = 0
        for match in matches:
            end = match.start + len(match.words)
            words += transcript.words[cursor : match.start]
            words += rewritten_words(
                transcript.words[match.start : end], match.tokens, source=source
            )
            cursor = end
        set_words(transcript, [*words, *transcript.words[cursor:]])
        transcript.user_edited = True
    return len(plan.matches)
