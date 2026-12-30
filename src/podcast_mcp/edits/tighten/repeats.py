"""Repetition and restart candidate collection."""

from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING, Any

from podcast_mcp.config.defaults import bounded_float
from podcast_mcp.models import (
    TranscriptWord,
)
from podcast_mcp.util.text import lexicon_form
from podcast_mcp.util.word_spacing import is_ideograph

if TYPE_CHECKING:
    pass
from podcast_mcp.edits.tighten.candidate import (
    _CutCandidate,
)
from podcast_mcp.edits.tighten.lexicon import (
    _active_filler_set,
    _backchannel_set,
    _lexicon_phrase_hits,
    _prev_nonsuppressed,
    _span_confidence,
    _word_lexicon_forms,
)

_RESTART_MARKERS = re.compile(r"(?:[-\u2013\u2014]|\.\.\.|\u2026)$")


_REPEAT_GAP_SEC = 0.45


_MAX_RESTART_WORDS = 4

#: "nous nous parlons" and "vous vous trompez" are correct French.
_DOUBLED_IN_FRENCH = frozenset({"nous", "vous"})
#: One Chinese letter said twice is a word (mother, every day, to have a look), but for these.
_NEVER_DOUBLED_IN_CHINESE = frozenset(
    "\u6211\u4f60\u4ed6\u5979\u5b83\u8fd9\u90a3\u9019\u5c31\u662f\u7684\u5728\u6709"
    "\u4e0d\u4e86\u548c\u4e5f\u90fd\u8981\u4f1a\u6703"
)


def _doubled_on_purpose(token: str, language: str) -> bool:
    if language == "fr":
        return token in _DOUBLED_IN_FRENCH
    # Japanese kana is no such letter: a particle said twice is a stumble.
    return len(token) == 1 and is_ideograph(token) and token not in _NEVER_DOUBLED_IN_CHINESE


def _repeat_token(word: TranscriptWord) -> str:
    """The word in :func:`lexicon_form`; restart markers are read from the raw text."""
    return lexicon_form(word.text)


def _words_are_contiguous(
    words: list[TranscriptWord], left_i: int, right_i: int, max_gap: float
) -> bool:
    left = words[left_i]
    right = words[right_i]
    return (
        right_i == left_i + 1
        and left.end <= right.start
        and right.start - left.end <= max_gap
        and not left.suppressed
        and not right.suppressed
        and left.end > left.start
        and right.end > right.start
    )


def _bounded_repeat_start(words: list[TranscriptWord], reparandum_start_i: int) -> float:
    """Floor for a repeat/restart cut: the end of the preceding surviving word.

    Whisper times leave adjacent words touching, so this floor equals the
    reparandum's own start there. Aligned times leave a real gap between
    words; clamping the floor to the reparandum's own start (the old
    behavior) stranded that gap as unremoved air on the left. The preceding
    *surviving* word is never part of the cut, so its end is always a safe
    floor -- a suppressed word can sit between two kept words with a span
    that overlaps the kept one before it (already-cut material), so skip
    suppressed entries via ``_prev_nonsuppressed`` rather than reading
    ``words[i - 1]`` directly (#792 review). Falls back to the reparandum's
    own start when there is no preceding surviving word.
    """
    prev_i = _prev_nonsuppressed(words, reparandum_start_i)
    if prev_i is not None:
        return words[prev_i].end
    return words[reparandum_start_i].start


_MIN_REPARANDUM_OVERLAP_FRACTION = 0.5


def _cut_covers_reparandum(candidate: _CutCandidate, start: float, end: float) -> bool:
    """True when the final cut still removes most of the word(s) it targeted.

    Widening a repeat/restart cut's bounds to the flanking silence (#783)
    gives waveform snapping and breath extension room to slide the cut well
    away from the reparandum, inside those bounds. A cut that ends up barely
    touching the reparandum removes neither copy and leaves both audible --
    reject it rather than propose a no-op edit (PR #792 review). A voiced-edge
    nudge (#815) is held to the same bar for every word-targeted cut.
    """
    span = candidate.end - candidate.start
    if span <= 0:
        return True
    overlap = min(end, candidate.end) - max(start, candidate.start)
    return overlap >= _MIN_REPARANDUM_OVERLAP_FRACTION * span


def _repetition_lexicon(
    words: list[TranscriptWord], tighten: dict[str, Any], *, language: str
) -> tuple[set[str], set[int]]:
    fillers, _ = _active_filler_set(tighten, language=language)
    lexicon = fillers | _backchannel_set(tighten, language=language)
    # Multi-word phrases (``you know``, ``uh huh``) stay owned by filler/backchannel selection.
    indexes = {
        word_index
        for start_i, end_i, _token in _lexicon_phrase_hits(words, lexicon)
        for word_index in range(start_i, end_i + 1)
    }
    return lexicon, indexes


@dataclass(frozen=True, slots=True)
class _RepeatScanContext:
    """Precomputed scan context for repetition and restart detection."""

    words: list[TranscriptWord]
    tokens: tuple[str, ...]
    track_id: str
    usable: list[int]
    max_gap: float
    lexicon: set[str]
    lexicon_word_indexes: set[int]
    language: str


@dataclass(frozen=True, slots=True)
class _RepetitionMatch:
    """Matched reparandum or repeated word span prior to candidate construction."""

    seen_key: tuple[int, int]
    consumed_stop_pos: int
    end_word_index: int
    next_word_index: int
    reason: str
    cut_kind: str
    confidence: float | None
    check_seen: bool = False


def _build_repeat_candidate(
    ctx: _RepeatScanContext, start_i: int, match: _RepetitionMatch
) -> _CutCandidate:
    return _CutCandidate(
        track_id=ctx.track_id,
        start=ctx.words[start_i].start,
        end=ctx.words[match.end_word_index].end,
        reason=match.reason,
        cut_kind=match.cut_kind,
        filler_confidence=match.confidence,
        min_start=_bounded_repeat_start(ctx.words, start_i),
        max_end=ctx.words[match.next_word_index].start,
    )


def _match_partial_word_restart(
    ctx: _RepeatScanContext, pos: int, first_i: int, first_token: str
) -> _RepetitionMatch | None:
    """Match an explicitly marked cut-off word followed by its full repair."""
    if pos + 1 >= len(ctx.usable):
        return None
    first = ctx.words[first_i]
    # Explicitly marked partial words are clear reparanda; do not infer a
    # cut-off from ASR token similarity alone.
    if not _RESTART_MARKERS.search(first.text.rstrip()):
        return None
    second_i = ctx.usable[pos + 1]
    second_token = ctx.tokens[second_i]
    partial = first_token
    if (
        len(partial) < 2
        or not second_token.startswith(partial)
        or second_token == partial
        or not _words_are_contiguous(ctx.words, first_i, second_i, ctx.max_gap)
    ):
        return None
    return _RepetitionMatch(
        seen_key=(first_i, first_i),
        consumed_stop_pos=pos + 2,
        end_word_index=first_i,
        next_word_index=second_i,
        reason=f"restart:partial:{partial}",
        cut_kind="restart",
        confidence=first.confidence,
    )


def _match_split_prefix_restart(
    ctx: _RepeatScanContext, pos: int, first_token: str
) -> _RepetitionMatch | None:
    """Match ``I w- I went`` split restarts after a short repeated prefix."""
    usable = ctx.usable
    n_usable = len(usable)
    tokens = ctx.tokens
    for prefix_len in (1, 2):
        partial_pos = pos + prefix_len
        repair_pos = partial_pos + prefix_len + 1
        if repair_pos >= n_usable:
            continue
        if first_token != tokens[usable[partial_pos + 1]]:
            continue
        partial_i = usable[partial_pos]
        partial_word = ctx.words[partial_i]
        if not _RESTART_MARKERS.search(partial_word.text.rstrip()):
            continue
        partial = tokens[partial_i]
        repair_i = usable[repair_pos]
        if not partial or not tokens[repair_i].startswith(partial):
            continue
        prefix_left = usable[pos:partial_pos]
        prefix_right = usable[partial_pos + 1 : repair_pos]
        if prefix_len == 2 and tokens[prefix_left[1]] != tokens[prefix_right[1]]:
            continue
        if all(
            _words_are_contiguous(ctx.words, a, b, ctx.max_gap)
            for a, b in pairwise([*prefix_left, partial_i, *prefix_right, repair_i])
        ):
            return _RepetitionMatch(
                seen_key=(prefix_left[0], partial_i),
                consumed_stop_pos=repair_pos + 1,
                end_word_index=partial_i,
                next_word_index=repair_i,
                reason=f"restart:partial:{partial}",
                cut_kind="restart",
                confidence=partial_word.confidence,
            )
    return None


def _match_phrase_restart(
    ctx: _RepeatScanContext, pos: int, first_token: str, seen: set[tuple[int, int]]
) -> _RepetitionMatch | None:
    """Prefer the longest contiguous multi-word repeated prefix."""
    usable = ctx.usable
    n_usable = len(usable)
    if pos + 1 >= n_usable or first_token in ctx.lexicon:
        return None
    tokens = ctx.tokens
    for length in range(_MAX_RESTART_WORDS, 1, -1):
        if pos + 2 * length > n_usable:
            continue
        if first_token != tokens[usable[pos + length]]:
            continue
        left = usable[pos : pos + length]
        right = usable[pos + length : pos + 2 * length]
        if any(index in ctx.lexicon_word_indexes for index in (*left, *right)):
            continue
        if not all(
            tokens[a] == tokens[b] and tokens[a] not in ctx.lexicon
            for a, b in zip(left, right, strict=True)
        ):
            continue
        if any(
            not _words_are_contiguous(ctx.words, sequence[a], sequence[a + 1], ctx.max_gap)
            for sequence in (left, right)
            for a in range(len(sequence) - 1)
        ):
            continue
        if not _words_are_contiguous(ctx.words, left[-1], right[0], ctx.max_gap):
            continue
        start_i, end_i = left[0], left[-1]
        if (start_i, end_i) in seen:
            continue
        phrase = " ".join(tokens[idx] for idx in left)
        return _RepetitionMatch(
            seen_key=(start_i, end_i),
            consumed_stop_pos=pos + 2 * length,
            end_word_index=end_i,
            next_word_index=right[0],
            reason=f"restart:phrase:{phrase}",
            cut_kind="restart",
            confidence=_span_confidence(ctx.words, start_i, end_i),
        )
    return None


def _match_single_word_repeat(
    ctx: _RepeatScanContext, pos: int, first_i: int, first_token: str
) -> _RepetitionMatch | None:
    """Match an immediately repeated contiguous single word."""
    if pos + 1 >= len(ctx.usable):
        return None
    second_i = ctx.usable[pos + 1]
    if (
        first_token != ctx.tokens[second_i]
        or first_token in ctx.lexicon
        or _doubled_on_purpose(first_token, ctx.language)
        or not _words_are_contiguous(ctx.words, first_i, second_i, ctx.max_gap)
    ):
        return None
    return _RepetitionMatch(
        seen_key=(first_i, first_i),
        consumed_stop_pos=pos + 2,
        end_word_index=first_i,
        next_word_index=second_i,
        reason=f"repetition:word:{first_token}",
        cut_kind="repeat",
        confidence=ctx.words[first_i].confidence,
        check_seen=True,
    )


def _find_repetition_match(
    ctx: _RepeatScanContext,
    pos: int,
    first_i: int,
    first_token: str,
    seen: set[tuple[int, int]],
) -> _RepetitionMatch | None:
    """Return the highest-priority repetition/restart match starting at ``pos``."""
    return (
        _match_partial_word_restart(ctx, pos, first_i, first_token)
        or _match_split_prefix_restart(ctx, pos, first_token)
        or _match_phrase_restart(ctx, pos, first_token, seen)
        or _match_single_word_repeat(ctx, pos, first_i, first_token)
    )


def _collect_repetition_candidates(
    words: list[TranscriptWord],
    track_id: str,
    tighten: dict[str, Any],
    *,
    language: str = "en",
) -> list[_CutCandidate]:
    """Find local reparanda (repeated words/prefixes) without guessing semantics.

    Only same-track, timestamp-adjacent words are considered.  Every repetition
    remains review-required: ``very very`` and emphatic restarts are valid speech,
    while a human can safely approve the small preceding span when it is a
    disfluency.  A trailing cut-off marker (``stor- store``) is the sole partial
    word exception and is likewise never auto-applied.
    """
    max_gap = bounded_float(
        tighten.get("repeat_max_gap_sec", _REPEAT_GAP_SEC), _REPEAT_GAP_SEC, 0.0, 2.0
    )
    lexicon, lexicon_word_indexes = _repetition_lexicon(words, tighten, language=language)
    tokens = _word_lexicon_forms(words)
    usable = [i for i, word in enumerate(words) if not word.suppressed and word.end > word.start]
    ctx = _RepeatScanContext(
        words=words,
        tokens=tokens,
        track_id=track_id,
        usable=usable,
        max_gap=max_gap,
        lexicon=lexicon,
        lexicon_word_indexes=lexicon_word_indexes,
        language=language,
    )
    candidates: list[_CutCandidate] = []
    seen: set[tuple[int, int]] = set()
    consumed_positions: set[int] = set()
    for pos, first_i in enumerate(usable):
        first_token = tokens[first_i]
        if pos in consumed_positions or not first_token or first_i in lexicon_word_indexes:
            continue
        match = _find_repetition_match(ctx, pos, first_i, first_token, seen)
        if match is None or (match.check_seen and match.seen_key in seen):
            continue
        seen.add(match.seen_key)
        # Consume the repair as well as the removed reparandum (so periodic speech
        # such as ``a b a b a b`` does not emit overlapping adjacent cuts).
        consumed_positions.update(range(pos, match.consumed_stop_pos))
        candidates.append(_build_repeat_candidate(ctx, first_i, match))
    return candidates
