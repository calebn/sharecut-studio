from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any

from pydantic import BaseModel, ConfigDict

from podcast_mcp.edits.reworded_cuts import dropping_reworded_cuts
from podcast_mcp.edits.transcript_correct import (
    build_phrase_replacement,
    correct_transcript_word,
    text_source_for_writer,
)
from podcast_mcp.engines.off_record import heard_transcripts, is_off_record
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord
from podcast_mcp.models.words_revision import set_words
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.text import straight_apostrophes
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
    """How many words from *at* on say *asked*, a word for each; 0 when they don't."""
    said = words[at : at + len(asked)]
    if len(said) < len(asked) or any(word.suppressed or word.ignored for word in said):
        return 0
    keys = (_match_key(_token_parts(word.text)[1], match_case) for word in said)
    return len(asked) if all(map(str.__eq__, keys, asked)) else 0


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


def plan_transcript_replacement(
    project: EpisodeProject, search: str, replacement: str, *, match_case: bool = False
) -> TranscriptReplacementPlan:
    query = tuple(_token_parts(token)[1] for token in search.split())
    new_tokens = tuple(replacement.split())
    asked = tuple(_match_key(token, match_case) for token in query)
    letters = letters_only("".join(asked))
    unspaced = is_unspaced(letters)
    if not letters or not (unspaced or all(query)):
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
    matches: list[TranscriptReplacement] = []
    skipped = 0
    keys = [transcript.key for transcript in project.transcripts]
    if len(set(keys)) != len(keys):
        raise CodedValueError(
            "Transcript source identities are ambiguous; regenerate the transcript.",
            code="transcript_source_ambiguous",
        )
    for transcript in heard_transcripts(project):
        words = transcript.words
        skipped += sum(
            bool(word.suppressed or word.ignored) and not is_off_record(word) for word in words
        )
        index = 0
        while index < len(words):
            length = find(words, index, match_case=match_case)
            if not length:
                index += 1
                continue
            selected = tuple(words[index : index + length])
            parts = tuple(_token_parts(word.text) for word in selected)
            if len(selected) == len(new_tokens):
                tokens = tuple(
                    ("" if _token_parts(token)[0] else part[0])
                    + token
                    + ("" if _token_parts(token)[2] else part[2])
                    for part, token in zip(parts, new_tokens, strict=True)
                )
            else:
                tokens = (
                    ("" if _token_parts(new_tokens[0])[0] else parts[0][0]) + new_tokens[0],
                    *new_tokens[1:],
                )
                tokens = (
                    *tokens[:-1],
                    tokens[-1] + ("" if _token_parts(new_tokens[-1])[2] else parts[-1][2]),
                )
            if tokens != tuple(word.text for word in selected):
                matches.append(TranscriptReplacement(transcript, index, selected, tokens))
            index += length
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
    return TranscriptReplacementPlan(tuple(matches), skipped, token)


def apply_transcript_replacement(project: EpisodeProject, plan: TranscriptReplacementPlan) -> int:
    with dropping_reworded_cuts(project):
        return _replace_matches(project, plan)


def _replace_matches(project: EpisodeProject, plan: TranscriptReplacementPlan) -> int:
    source = text_source_for_writer()
    grouped: dict[tuple[str, str | None], list[TranscriptReplacement]] = {}
    for match in plan.matches:
        grouped.setdefault(match.transcript.key, []).append(match)
    stored = {transcript.key: transcript for transcript in project.transcripts}
    for key, matches in grouped.items():
        transcript = stored[key]
        for match in matches:
            if len(match.words) == len(match.tokens):
                for offset, text in enumerate(match.tokens):
                    correct_transcript_word(transcript, match.start + offset, text, source=source)
        rebuilt = [match for match in matches if len(match.words) != len(match.tokens)]
        if rebuilt:
            words: list[TranscriptWord] = []
            cursor = 0
            for match in rebuilt:
                words.extend(transcript.words[cursor : match.start])
                words.extend(
                    build_phrase_replacement(
                        match.words,
                        " ".join(match.tokens),
                        source=source,
                        preserve_audibility_lock=True,
                    )
                )
                cursor = match.start + len(match.words)
            words.extend(transcript.words[cursor:])
            set_words(transcript, words)
        transcript.user_edited = True
    return len(plan.matches)
