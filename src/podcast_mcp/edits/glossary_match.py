from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from podcast_mcp.models import TranscriptWord
from podcast_mcp.project.transcript_context import ReplacementRule
from podcast_mcp.util.wer import normalize_token

_EDGE_LEAD = re.compile(r"^[^\w']+")
_EDGE_TRAIL = re.compile(r"[^\w']+$")


@dataclass(frozen=True)
class TokenIndex:
    tokens: list[str]
    positions: dict[str, list[int]]


def build_token_index(words: list[TranscriptWord]) -> TokenIndex:
    tokens = [normalize_token(w.text) for w in words]
    positions: dict[str, list[int]] = {}
    for i, tok in enumerate(tokens):
        positions.setdefault(tok, []).append(i)
    return TokenIndex(tokens, positions)


def _has_word_chars(token: str) -> bool:
    return bool(normalize_token(token))


def _edge_outside_match(edge: str, owned: str, *, lead: bool) -> str:
    if not owned:
        return edge
    if lead and edge.endswith(owned):
        return edge[: -len(owned)]
    if not lead and edge.startswith(owned):
        return edge[len(owned) :]
    return edge


def _carry_edges(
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
                _edge_outside_match(lead.group(0), owned.group(0) if owned else "", lead=True) + out
            )
    if _has_word_chars(last_old):
        trail = _EDGE_TRAIL.search(last_old)
        if trail is not None and _EDGE_TRAIL.search(repl) is None:
            owned = _EDGE_TRAIL.search(match_last) if _has_word_chars(match_last) else None
            out = out + _edge_outside_match(
                trail.group(0), owned.group(0) if owned else "", lead=False
            )
    return out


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
    """Return (start_idx, end_idx, replacement_text) for phrase rules."""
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
    starts: Iterable[int] = (
        idx.positions.get(first_key, []) if is_phrase and first_key else range(last_start + 1)
    )
    hits: list[tuple[int, int, str]] = []
    for i in starts:
        if i > last_start:
            break
        if not is_phrase and idx.tokens[i] and not target.startswith(idx.tokens[i]):
            continue
        span = words[i : i + n]
        if any(w.suppressed for w in span):
            continue
        if any(t in preserve for t in idx.tokens[i : i + n]):
            continue
        span_tokens = [w.text for w in span]
        if is_phrase:
            if _strip_span_edges(span_tokens).lower() != match_lower:
                continue
        elif "".join(idx.tokens[i : i + n]) != target:
            continue
        repl = _carry_edges(
            span_tokens[0], span_tokens[-1], rule.replace, match_tokens[0], match_tokens[-1]
        )
        if " ".join(span_tokens) == repl:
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
    for i in idx.positions.get(target, []):
        w = words[i]
        if w.suppressed:
            continue
        repl = _carry_edges(w.text, w.text, rule.replace, rule.match, rule.match)
        if repl == w.text:
            continue
        hits.append((i, i, repl))
    return hits
