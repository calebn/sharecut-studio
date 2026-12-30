from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from podcast_mcp.edits.transcript_correct import said_tokens
from podcast_mcp.models import TranscriptWord
from podcast_mcp.project.transcript_context import ReplacementRule
from podcast_mcp.util.sentences import ends_sentence
from podcast_mcp.util.text import possessive_end, with_possessive_end
from podcast_mcp.util.wer import normalize_token

_EDGE_LEAD = re.compile(r"^[^\w']+")
_EDGE_TRAIL = re.compile(r"[^\w']+$")

_INITIALS = re.compile(r"(?:[^\W\d_]{1,2}\.){2,}")
_PHRASE_PAUSE_SEC = 1.0
"""Two words with a longer pause between them are not one phrase."""


@dataclass(frozen=True)
class TokenIndex:
    tokens: list[str]
    positions: dict[str, list[int]]
    owners: dict[int, str] = field(default_factory=dict)
    """What stands before the ``'s`` of a word that ends with one, by its place."""

    def said(self, first: int, last: int, rule: ReplacementRule) -> list[str]:
        """The tokens there as *rule* reads them: "Jonn's" is "Jonn", unless the rule has the 's."""
        tokens = list(self.tokens[first : last + 1])
        if last in self.owners and not _has_possessive_end(rule) and not _is_match(tokens, rule):
            tokens[-1] = self.owners[last]
        return tokens

    def places(self, token: str, rule: ReplacementRule) -> list[int]:
        """Where one word is said that *rule* reads as *token*."""
        places = self.positions.get(token, [])
        if _has_possessive_end(rule):
            return places
        owned = [i for i, owner in self.owners.items() if owner == token]
        return sorted({*places, *owned}) if owned else places


def _without_possessive(text: str) -> tuple[str, str, str]:
    """*text* up to its ``'s``, that, and the marks after it. Without one, all of it comes first."""
    bare = _EDGE_TRAIL.sub("", text)
    end = possessive_end(bare)
    return (bare.removesuffix(end), end, text[len(bare) :]) if end else (text, "", "")


def _has_possessive_end(rule: ReplacementRule) -> bool:
    return bool(_without_possessive(rule.match)[1])


def _is_match(tokens: Sequence[str], rule: ReplacementRule) -> bool:
    """Whether the words are the rule's own as they stand: "cut\u2019s" for "cuts"."""
    return "".join(tokens) == normalize_token(rule.match)


def build_token_index(words: list[TranscriptWord]) -> TokenIndex:
    tokens = [normalize_token(w.text) for w in words]
    positions: dict[str, list[int]] = {}
    owners: dict[int, str] = {}
    for i, tok in enumerate(tokens):
        positions.setdefault(tok, []).append(i)
        if tok.endswith("s"):
            owner, end, _marks = _without_possessive(words[i].text)
            if end:
                owners[i] = normalize_token(owner)
    return TokenIndex(tokens, positions, owners)


def _has_word_chars(token: str) -> bool:
    return bool(normalize_token(token))


def edge_outside_match(edge: str, owned: str, *, lead: bool) -> str:
    if not owned:
        return edge
    if lead and edge.endswith(owned):
        return edge[: -len(owned)]
    if not lead and edge.startswith(owned):
        return edge[len(owned) :]
    return edge


def carry_edges(
    first_old: str,
    last_old: str,
    repl: str,
    match_first: str = "",
    match_last: str = "",
) -> str:
    out = repl
    if _has_word_chars(first_old):
        lead = _EDGE_LEAD.match(first_old)
        if lead is not None and _EDGE_LEAD.match(repl) is None:
            owned = _EDGE_LEAD.match(match_first) if _has_word_chars(match_first) else None
            out = (
                edge_outside_match(lead.group(0), owned.group(0) if owned else "", lead=True) + out
            )
    if _has_word_chars(last_old):
        trail = _EDGE_TRAIL.search(last_old)
        if trail is not None and _EDGE_TRAIL.search(repl) is None:
            owned = _EDGE_TRAIL.search(match_last) if _has_word_chars(match_last) else None
            out = out + edge_outside_match(
                trail.group(0), owned.group(0) if owned else "", lead=False
            )
    return out


def _parts_a_phrase(text: str) -> bool:
    return ends_sentence(text) and _INITIALS.fullmatch(text.strip()) is None


def _spelled_out(span: Sequence[TranscriptWord], fixed: str) -> bool:
    """Whether the words spell *fixed* in capitals, as N P M does npm: none marks a sentence."""
    letters = "".join(char for word in span for char in word.text if char.isalpha())
    return len(letters) > 1 and letters.isupper() and letters.casefold() == fixed.casefold()


def corrected_text(
    words: Sequence[TranscriptWord], first: int, last: int, rule: ReplacementRule
) -> str:
    """What *rule* makes of ``words[first]`` to ``words[last]``, written as it stands there.

    The punctuation around them stays, and so do an ``'s`` that the rule doesn't have and the
    capital a sentence starts with, unless the rule is about capitals or has some of its own.
    """
    match = rule.match.split() if rule.match_type != "word" else [rule.match]
    heard, ending = words[first].text, words[last].text
    owner, end, marks = _without_possessive(ending)
    said = [normalize_token(word.text) for word in words[first : last + 1]]
    if end and not _has_possessive_end(rule) and not _is_match(said, rule):
        first_word = owner if first == last else heard
        text = carry_edges(first_word, owner, rule.replace, match[0], match[-1])
        text = with_possessive_end(text, end) + marks
    else:
        text = carry_edges(heard, ending, rule.replace, match[0], match[-1])
    if (
        (first == 0 or ends_sentence(words[first - 1].text))
        and text == text.lower()
        and next((char.isupper() for char in heard if char.isalpha()), False)
        and not _spelled_out(words[first : last + 1], rule.replace)
        and rule.match.casefold() != rule.replace.casefold()
    ):
        at = next((n for n, char in enumerate(text) if char.isalnum()), 0)
        text = text[:at] + text[at : at + 1].upper() + text[at + 1 :]
    return text


def _one_phrase(span: Sequence[TranscriptWord], match_tokens: Sequence[str]) -> bool:
    """Whether the words are said as one, not on two sides of a sentence end or a long pause."""
    return all(
        right.start - left.end <= _PHRASE_PAUSE_SEC
        and (_parts_a_phrase(token) or not _parts_a_phrase(left.text))
        for left, right, token in zip(span, span[1:], match_tokens, strict=False)
    )


def reads_as_replaced(index: TokenIndex, first: int, last: int, rule: ReplacementRule) -> bool:
    """Whether the words there are already part of what *rule* writes.

    "Caleb" is still said in "Caleb Newton", so a rule from one to the other would add a "Newton"
    each time it runs.
    """
    said = index.said(first, last, rule)
    made = [normalize_token(word) for word in said_tokens(rule.replace)]
    if len(made) <= len(said):
        return False

    def is_made(there: Sequence[str]) -> bool:
        ends = {made[-1], f"{made[-1]}'s", f"{made[-1]}s", f"{made[-1]}'"}
        return len(there) == len(made) and list(there[:-1]) == made[:-1] and there[-1] in ends

    return any(
        made[at : at + len(said)] == said
        and first >= at
        and is_made(index.tokens[first - at : first - at + len(made)])
        for at in range(len(made) - len(said) + 1)
    )


def _strip_span_edges(tokens: list[str]) -> str:
    inner = list(tokens)
    for pos, pattern in ((0, _EDGE_LEAD), (len(inner) - 1, _EDGE_TRAIL)):
        if _has_word_chars(inner[pos]):
            inner[pos] = pattern.sub("", inner[pos])
    return " ".join(inner)


def normalised_preserve(tokens: list[str]) -> set[str]:
    return {n for n in (normalize_token(t) for t in tokens) if n}


def find_glossary_phrase_matches(
    words: list[TranscriptWord],
    rule: ReplacementRule,
    preserve: set[str],
    index: TokenIndex | None = None,
) -> list[tuple[int, int, str]]:
    match_tokens = rule.match.split()
    if not match_tokens:
        return []
    n = len(match_tokens)
    last_start = len(words) - n
    if last_start < 0:
        return []
    idx = index if index is not None else build_token_index(words)
    is_phrase = rule.match_type == "phrase"
    match_lower = _strip_span_edges(match_tokens).lower()
    target = normalize_token(rule.match)
    first_key = normalize_token(match_tokens[0])
    starts: Iterable[int] = range(last_start + 1)
    if is_phrase and first_key:
        starts = idx.places(first_key, rule) if n == 1 else idx.positions.get(first_key, [])
    elif not is_phrase and n == 1:
        starts = idx.places(target, rule)
    hits: list[tuple[int, int, str]] = []
    for i in starts:
        if i > last_start:
            break
        if not is_phrase and idx.tokens[i] and not target.startswith(idx.tokens[i]):
            continue
        said = idx.said(i, i + n - 1, rule)
        span = words[i : i + n]
        if any(w.suppressed for w in span):
            continue
        if any(t in preserve for t in (*idx.tokens[i : i + n], *said)):
            continue
        span_tokens = [w.text for w in span]
        if is_phrase:
            as_asked = span_tokens
            if said[-1] != idx.tokens[i + n - 1]:
                as_asked = [*span_tokens[:-1], _without_possessive(span_tokens[-1])[0]]
            if _strip_span_edges(as_asked).lower() != match_lower:
                continue
        elif "".join(said) != target:
            continue
        if not _one_phrase(span, match_tokens):
            continue
        repl = corrected_text(words, i, i + n - 1, rule)
        if " ".join(span_tokens) == repl or reads_as_replaced(idx, i, i + n - 1, rule):
            continue
        hits.append((i, i + n - 1, repl))
    return hits


def find_glossary_word_matches(
    words: list[TranscriptWord],
    rule: ReplacementRule,
    preserve: set[str],
    index: TokenIndex | None = None,
) -> list[tuple[int, int, str]]:
    if rule.match_type != "word":
        return []
    idx = index if index is not None else build_token_index(words)
    target = normalize_token(rule.match)
    if target in preserve:
        return []
    hits: list[tuple[int, int, str]] = []
    for i in idx.places(target, rule):
        w = words[i]
        if w.suppressed or idx.tokens[i] in preserve:
            continue
        repl = corrected_text(words, i, i, rule)
        if repl == w.text or reads_as_replaced(idx, i, i, rule):
            continue
        hits.append((i, i, repl))
    return hits
