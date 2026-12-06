"""Separated and multi-sentence retake candidate detection."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Any

from podcast_mcp.config.defaults import bounded_float
from podcast_mcp.edits.tighten.candidate import _CutCandidate
from podcast_mcp.edits.tighten.lexicon import (
    _backchannel_set,
    _discourse_marker_set,
    _lexicon,
    _lexicon_phrase_hits,
    _prev_nonsuppressed,
    _span_confidence,
)
from podcast_mcp.edits.tighten.repeats import _bounded_repeat_start
from podcast_mcp.edits.tighten.retakes_vocab import (
    _BASE_CUE_PHRASES,
    _BASE_CUE_WORDS,
    _NEGATIVE_ANSWER_WORDS,
    _NON_CONTENT_WORDS,
    _RESTART_MARKER_RE,
    _STOPWORDS,
    _TRAILING_STUMBLE_STOPWORDS,
    _contains_explicit_retake_phrase,
    _contains_repair_cue,
    _count_non_shared_after_prefix,
    _ends_clean_sentence,
    _ends_question,
    _ends_sentence,
    _has_closed_class_contrast,
    _has_modality_flip,
    _has_negation_mismatch,
    _has_opening_anchor,
    _is_excluded_or_interjection_unit,
    _ordered_coverage,
)
from podcast_mcp.edits.tighten_reasons import RESTART_RETAKE_REASON_PREFIX
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject, TranscriptWord
from podcast_mcp.util.text import lexicon_form, normalize_text
from podcast_mcp.util.timebase import SourceSec

if TYPE_CHECKING:
    from podcast_mcp.edits.pause_floor import PeerTrackSpeechIndex

_RETAKE_PAUSE_SPLIT_SEC = 0.6
_DEFAULT_RETAKE_MAX_GAP_SEC = 20.0
_MAX_RETAKE_GAP_CEILING_SEC = 120.0
_MAX_INTERVENING_WORDS = 12
_MAX_INTERVENING_SPAN_SEC = 8.0
_MAX_SENTENCES_PER_TAKE = 4
_PEER_SUBSTANTIVE_DURATION_SEC = 1.2
_PEER_SUBSTANTIVE_WORDS = 3
_EXISTING_SPAN_OVERLAP_FRACTION = 0.5


@dataclass(frozen=True)
class _Unit:
    word_indices: tuple[int, ...]
    tokens: tuple[str, ...]
    raw_texts: tuple[str, ...]
    start_i: int
    end_i: int
    start: float
    end: float
    ends_question: bool = False


@dataclass(frozen=True)
class _RetakeMatch:
    next_unit_index: int
    take2_tail: _Unit | None
    end_i: int
    next_kept_i: int


def _build_unit(words: list[TranscriptWord], indices: list[int]) -> _Unit:
    return _Unit(
        word_indices=tuple(indices),
        tokens=tuple(lexicon_form(words[i].text) for i in indices),
        raw_texts=tuple(words[i].text for i in indices),
        start_i=indices[0],
        end_i=indices[-1],
        start=words[indices[0]].start,
        end=words[indices[-1]].end,
        ends_question=_ends_question(words[indices[-1]].text),
    )


def _segment_units(words: list[TranscriptWord]) -> list[_Unit]:
    usable = [
        i
        for i, word in enumerate(words)
        if not word.suppressed and word.end > word.start and lexicon_form(word.text)
    ]
    if not usable:
        return []
    units: list[_Unit] = []
    current: list[int] = []
    for pos, idx in enumerate(usable):
        current.append(idx)
        split = _ends_sentence(words[idx].text)
        if not split and pos + 1 < len(usable):
            nxt_idx = usable[pos + 1]
            if words[nxt_idx].start - words[idx].end >= _RETAKE_PAUSE_SPLIT_SEC:
                split = True
        if split:
            units.append(_build_unit(words, current))
            current = []
    if current:
        units.append(_build_unit(words, current))
    return units


def _cue_vocab(tighten: dict[str, Any]) -> tuple[tuple[tuple[str, ...], ...], frozenset[str]]:
    phrases: set[tuple[str, ...]] = set(_BASE_CUE_PHRASES)
    single_words = set(_BASE_CUE_WORDS)
    for entry in tighten.get("filler_words", []) or []:
        form = lexicon_form(str(entry))
        if not form:
            continue
        parts = tuple(form.split())
        if len(parts) == 1:
            single_words.add(parts[0])
        else:
            phrases.add(parts)
    ordered_phrases = tuple(sorted(phrases, key=lambda p: (-len(p), p)))
    return ordered_phrases, frozenset(single_words)


def _consume_cue_tokens(
    tokens: tuple[str, ...],
    raw_texts: tuple[str, ...],
    cue_phrases: tuple[tuple[str, ...], ...],
    cue_words: frozenset[str],
) -> int:
    pos = 0
    n = len(tokens)
    while pos < n:
        matched_phrase = False
        for phrase in cue_phrases:
            plen = len(phrase)
            if pos + plen <= n and tokens[pos : pos + plen] == phrase:
                pos += plen
                matched_phrase = True
                break
        if matched_phrase:
            continue
        if tokens[pos] in cue_words or _RESTART_MARKER_RE.search(normalize_text(raw_texts[pos])):
            pos += 1
            continue
        break
    return pos


def _is_cue_tokens(
    tokens: tuple[str, ...],
    raw_texts: tuple[str, ...],
    start_sec: float,
    end_sec: float,
    cue_phrases: tuple[tuple[str, ...], ...],
    cue_words: frozenset[str],
) -> bool:
    if not tokens:
        return True
    if len(tokens) > _MAX_INTERVENING_WORDS or end_sec - start_sec > _MAX_INTERVENING_SPAN_SEC:
        return False
    consumed = _consume_cue_tokens(tokens, raw_texts, cue_phrases, cue_words)
    if consumed == len(tokens):
        return True
    return (
        consumed > 0 and len(tokens) - consumed == 1 and tokens[-1] in _TRAILING_STUMBLE_STOPWORDS
    )


def _active_cue_words(take1_end: _Unit, cue_words: frozenset[str]) -> frozenset[str]:
    if take1_end.ends_question:
        return cue_words - _NEGATIVE_ANSWER_WORDS
    return cue_words


def _valid_take_units(
    take_units: Sequence[_Unit],
    excluded_word_indexes: frozenset[int],
) -> bool:
    """Reject takes with wholly filler/backchannel/interjection units or clean <3-word units."""
    multi = len(take_units) >= 2
    for unit in take_units:
        if _is_excluded_or_interjection_unit(unit.word_indices, unit.tokens, excluded_word_indexes):
            return False
        if multi and len(unit.tokens) < 3 and _ends_clean_sentence(unit.raw_texts[-1]):
            return False
    return True


def _has_intra_take_gap(take_units: Sequence[_Unit], max_gap_sec: float) -> bool:
    return any(
        take_units[idx + 1].start - take_units[idx].end > max_gap_sec
        for idx in range(len(take_units) - 1)
    )


def _retake_similarity(
    tokens_a: tuple[str, ...],
    tokens_b: tuple[str, ...],
    *,
    has_repair_cue: bool = False,
    take1_clean_end: bool = False,
    multi_sentence_redo: bool = False,
) -> tuple[float, float] | None:
    """Return ``(ordered_coverage, seq_ratio)`` when ``tokens_a`` is a retake of ``tokens_b``."""
    if len(tokens_a) < 3 or len(tokens_b) < 3:
        return None
    if len(set(tokens_a)) < 2 or len(set(tokens_b)) < 2:
        return None
    content_a = [t for t in tokens_a if t not in _NON_CONTENT_WORDS]
    content_b = [t for t in tokens_b if t not in _NON_CONTENT_WORDS]
    counts_b = Counter(content_b)
    shared_content = sum((Counter(content_a) & counts_b).values())
    shared_tokens = sum((Counter(tokens_a) & Counter(tokens_b)).values())

    prefix_len = 0
    for a, b in zip(tokens_a, tokens_b, strict=False):
        if a != b:
            break
        prefix_len += 1
    prefix_content = sum(1 for t in tokens_a[:prefix_len] if t not in _NON_CONTENT_WORDS)

    non_stop_a = [t for t in tokens_a if t not in _STOPWORDS]
    non_stop_b = [t for t in tokens_b if t not in _STOPWORDS]
    non_shared_after_prefix = _count_non_shared_after_prefix(tokens_a, non_stop_b, prefix_len)
    non_shared_b_after_prefix = _count_non_shared_after_prefix(tokens_b, non_stop_a, prefix_len)

    # Parallel / anaphora contrast guard: "A + X." -> "A + Y." without an explicit repair cue.
    if (
        not has_repair_cue
        and take1_clean_end
        and not multi_sentence_redo
        and non_shared_after_prefix >= 1
        and non_shared_b_after_prefix >= 1
    ):
        return None
    if not has_repair_cue and _has_negation_mismatch(
        tokens_a, tokens_b, take1_clean_end=take1_clean_end
    ):
        return None
    if not has_repair_cue and take1_clean_end and _has_closed_class_contrast(tokens_a, tokens_b):
        return None

    cue_short_redo = (
        has_repair_cue and prefix_len >= 3 and prefix_content >= 1 and shared_tokens >= 3
    )
    if not cue_short_redo and (len(set(content_a)) < 2 or len(set(content_b)) < 2):
        return None
    # Rhetorical / anaphora guard: short opening stem followed by divergent endings.
    if (
        not cue_short_redo
        and prefix_len <= 4
        and (non_shared_after_prefix >= 2 or (non_shared_after_prefix >= 1 and shared_content < 2))
    ):
        return None

    if not cue_short_redo and shared_content < 2:
        return None

    ordered_cov = _ordered_coverage(tokens_a, tokens_b)
    seq_ratio = SequenceMatcher(None, tokens_a, tokens_b, autojunk=False).ratio()
    content_overlap = shared_content / max(1, len(content_a))

    prefix_redo = (
        prefix_len >= 3
        and (prefix_content >= 2 or prefix_len >= 4 or cue_short_redo)
        and ordered_cov >= 0.70
    )
    refined_redo = (
        (seq_ratio >= 0.72 or ordered_cov >= 0.75)
        and content_overlap >= 0.65
        and shared_content >= 3
        and _has_opening_anchor(tokens_a, tokens_b, content_a)
    )
    if not (prefix_redo or refined_redo):
        return None
    return ordered_cov, seq_ratio


def _unit_shares_tokens(unit: _Unit, other_tokens: tuple[str, ...]) -> bool:
    unit_content = {t for t in unit.tokens if t not in _NON_CONTENT_WORDS}
    if unit_content:
        return bool(unit_content & set(other_tokens))
    if any(t not in _NON_CONTENT_WORDS for t in other_tokens):
        return False
    return sum((Counter(unit.tokens) & Counter(other_tokens)).values()) >= 2


def _peer_spoke_between(
    track_id: str,
    a_start: float,
    b_start: float,
    *,
    project: EpisodeProject | None,
    peer_indexes: dict[str, PeerTrackSpeechIndex] | None,
) -> bool:
    peer_index = peer_indexes.get(track_id) if peer_indexes is not None else None
    if peer_index is None or b_start <= a_start:
        return False
    if project is not None:
        spans: list[tuple[float, float]] = [
            (float(lo), float(hi))
            for lo, hi in SessionTimeline(project).map_source_span(
                track_id, SourceSec(a_start), SourceSec(b_start)
            )
        ]
    else:
        spans = [(a_start, b_start)]
    return any(
        peer_index.has_substantive_speech(
            lo,
            hi,
            min_duration_sec=_PEER_SUBSTANTIVE_DURATION_SEC,
            min_words=_PEER_SUBSTANTIVE_WORDS,
        )
        for lo, hi in spans
    )


def _bounded_retake_start(words: list[TranscriptWord], start_i: int) -> float:
    if _prev_nonsuppressed(words, start_i) is not None:
        return _bounded_repeat_start(words, start_i)
    return 0.0


def _overlaps_existing(
    start: float, end: float, existing_spans: Sequence[tuple[float, float]]
) -> bool:
    span = end - start
    if span <= 0:
        return False
    for ex_start, ex_end in existing_spans:
        if ex_start <= start + 1e-6 and ex_end >= end - 1e-6:
            return True
        overlap = min(end, ex_end) - max(start, ex_start)
        if overlap >= _EXISTING_SPAN_OVERLAP_FRACTION * span:
            return True
    return False


@dataclass(frozen=True)
class _RetakeContext:
    track_id: str
    max_gap_sec: float
    cue_phrases: tuple[tuple[str, ...], ...]
    cue_words: frozenset[str]
    excluded_word_indexes: frozenset[int]
    existing_spans: Sequence[tuple[float, float]]
    project: EpisodeProject | None
    peer_indexes: dict[str, PeerTrackSpeechIndex] | None


def _score_take2_window(
    take1_units: list[_Unit],
    take2_units: tuple[_Unit, ...],
    tokens_a: tuple[str, ...],
    *,
    has_repair_cue: bool,
    has_explicit_retake_phrase: bool,
    take1_clean_end: bool,
) -> tuple[float, float, int] | None:
    k = len(take1_units)
    m = len(take2_units)
    if _has_modality_flip(
        [(u.raw_texts[-1], u.ends_question) for u in take1_units],
        [(u.raw_texts[-1], u.ends_question) for u in take2_units],
        take1_clean_end=take1_clean_end,
        has_explicit_retake_phrase=has_explicit_retake_phrase,
    ):
        return None
    tokens_b = tuple(tok for unit in take2_units for tok in unit.tokens)
    if k >= 2 and not (
        _unit_shares_tokens(take1_units[0], tokens_b)
        and _unit_shares_tokens(take1_units[-1], tokens_b)
    ):
        return None
    if (
        k > m
        and _ends_clean_sentence(take1_units[0].raw_texts[-1])
        and not (
            {t for t in take1_units[-1].tokens if t not in _NON_CONTENT_WORDS} <= set(tokens_b)
        )
    ):
        return None
    if m >= 2:
        take1_first_content = [t for t in take1_units[0].tokens if t not in _NON_CONTENT_WORDS]
        if not _unit_shares_tokens(
            take2_units[0], take1_units[0].tokens
        ) or not _has_opening_anchor(
            take1_units[0].tokens, take2_units[0].tokens, take1_first_content
        ):
            return None
        if m > k and not _unit_shares_tokens(take2_units[-1], tokens_a):
            prefix_tokens_b = tuple(tok for unit in take2_units[:k] for tok in unit.tokens)
            if (
                _retake_similarity(
                    tokens_a,
                    prefix_tokens_b,
                    has_repair_cue=has_repair_cue,
                    take1_clean_end=take1_clean_end,
                )
                is None
            ):
                return None
    multi_sentence_redo = (
        k >= 2
        and m >= 2
        and _retake_similarity(
            take1_units[0].tokens,
            take2_units[0].tokens,
            has_repair_cue=has_repair_cue,
            take1_clean_end=_ends_clean_sentence(take1_units[0].raw_texts[-1]),
        )
        is not None
    )
    sim = _retake_similarity(
        tokens_a,
        tokens_b,
        has_repair_cue=has_repair_cue,
        take1_clean_end=take1_clean_end,
        multi_sentence_redo=multi_sentence_redo,
    )
    if sim is None:
        return None
    return (round(sim[0], 6), round(sim[1], 6), -m)


def _eval_take2_candidate(
    words: list[TranscriptWord],
    units: list[_Unit],
    i: int,
    k: int,
    j: int,
    strip_len: int,
    ctx: _RetakeContext,
) -> tuple[tuple[float, float, int], _RetakeMatch] | None:
    take1_units = units[i : i + k]
    tokens_a = tuple(tok for unit in take1_units for tok in unit.tokens)
    intervening = units[i + k : j]
    head_j = units[j]
    next_kept_i = head_j.word_indices[strip_len]
    b_start = words[next_kept_i].start
    if b_start - take1_units[-1].end > ctx.max_gap_sec:
        return None
    cue_tokens = (
        tuple(tok for unit in intervening for tok in unit.tokens) + head_j.tokens[:strip_len]
    )
    cue_raw = (
        tuple(raw for unit in intervening for raw in unit.raw_texts) + head_j.raw_texts[:strip_len]
    )
    active_cue_words = _active_cue_words(take1_units[-1], ctx.cue_words)
    if cue_tokens:
        first_cue_i = intervening[0].start_i if intervening else head_j.start_i
        last_cue_i = head_j.word_indices[strip_len - 1] if strip_len > 0 else intervening[-1].end_i
        if not _is_cue_tokens(
            cue_tokens,
            cue_raw,
            words[first_cue_i].start,
            words[last_cue_i].end,
            ctx.cue_phrases,
            active_cue_words,
        ):
            return None
        end_i = last_cue_i
    else:
        end_i = take1_units[-1].end_i

    if _overlaps_existing(
        words[take1_units[0].start_i].start, words[end_i].end, ctx.existing_spans
    ):
        return None
    if _peer_spoke_between(
        ctx.track_id,
        take1_units[0].start,
        b_start,
        project=ctx.project,
        peer_indexes=ctx.peer_indexes,
    ):
        return None

    take1_clean_end = _ends_clean_sentence(take1_units[-1].raw_texts[-1])
    has_repair_cue = _contains_repair_cue(cue_tokens, ends_question=take1_units[-1].ends_question)
    has_explicit_retake_phrase = _contains_explicit_retake_phrase(cue_tokens)
    tail_j = _build_unit(words, list(head_j.word_indices[strip_len:])) if strip_len else head_j
    if not _valid_take_units((tail_j,), ctx.excluded_word_indexes):
        return None
    best_score: tuple[float, float, int] | None = None
    best_match: _RetakeMatch | None = None
    for m in range(1, min(_MAX_SENTENCES_PER_TAKE, len(units) - j) + 1):
        take2_units = (tail_j, *units[j + 1 : j + m])
        if m >= 2:
            if take2_units[-1].start - take2_units[-2].end > ctx.max_gap_sec:
                break
            if not _valid_take_units(take2_units, ctx.excluded_word_indexes):
                break
            if _peer_spoke_between(
                ctx.track_id,
                b_start,
                take2_units[-1].end,
                project=ctx.project,
                peer_indexes=ctx.peer_indexes,
            ):
                break
        score = _score_take2_window(
            take1_units,
            take2_units,
            tokens_a,
            has_repair_cue=has_repair_cue,
            has_explicit_retake_phrase=has_explicit_retake_phrase,
            take1_clean_end=take1_clean_end,
        )
        if score is not None and (best_score is None or score > best_score):
            best_score = score
            best_match = _RetakeMatch(
                next_unit_index=j,
                take2_tail=tail_j if strip_len else None,
                end_i=end_i,
                next_kept_i=next_kept_i,
            )
    if best_score is None or best_match is None:
        return None
    return best_score, best_match


def _find_best_retake_match(
    words: list[TranscriptWord],
    units: list[_Unit],
    i: int,
    k: int,
    ctx: _RetakeContext,
) -> _RetakeMatch | None:
    take1_units = units[i : i + k]
    if sum(len(unit.tokens) for unit in take1_units) < 3:
        return None
    if not _valid_take_units(take1_units, ctx.excluded_word_indexes):
        return None
    if _has_intra_take_gap(take1_units, ctx.max_gap_sec):
        return None

    active_cue_words = _active_cue_words(take1_units[-1], ctx.cue_words)
    for j in range(i + k, len(units)):
        head_j = units[j]
        if head_j.start - take1_units[-1].end > ctx.max_gap_sec:
            break
        intervening = units[i + k : j]
        inter_tokens = tuple(tok for unit in intervening for tok in unit.tokens)
        inter_raw = tuple(raw for unit in intervening for raw in unit.raw_texts)
        if len(inter_tokens) > _MAX_INTERVENING_WORDS:
            break

        prefix_len = _consume_cue_tokens(
            head_j.tokens, head_j.raw_texts, ctx.cue_phrases, active_cue_words
        )
        strip_options = [0]
        if prefix_len > 0 and len(head_j.tokens) - prefix_len >= 3:
            strip_options.append(prefix_len)

        best_score: tuple[float, float, int] | None = None
        best_match: _RetakeMatch | None = None
        for strip_len in strip_options:
            candidate = _eval_take2_candidate(words, units, i, k, j, strip_len, ctx)
            if candidate is None:
                continue
            score, match = candidate
            if best_score is None or score > best_score:
                best_score = score
                best_match = match
        if best_match is not None:
            return best_match
        if intervening and not _is_cue_tokens(
            inter_tokens,
            inter_raw,
            intervening[0].start,
            intervening[-1].end,
            ctx.cue_phrases,
            active_cue_words,
        ):
            break
    return None


def _collect_retake_candidates(
    words: list[TranscriptWord],
    track_id: str,
    tighten: dict[str, Any],
    *,
    project: EpisodeProject | None = None,
    peer_indexes: dict[str, PeerTrackSpeechIndex] | None = None,
    existing_spans: Sequence[tuple[float, float]] = (),
    existing_candidates: Sequence[_CutCandidate] = (),
) -> list[_CutCandidate]:
    """Find separated and multi-sentence retakes on one dialogue track (always review-only)."""
    max_gap_sec = bounded_float(
        tighten.get("retake_max_gap_sec", _DEFAULT_RETAKE_MAX_GAP_SEC),
        _DEFAULT_RETAKE_MAX_GAP_SEC,
        0.0,
        _MAX_RETAKE_GAP_CEILING_SEC,
    )
    units = _segment_units(words)
    if len(units) < 2:
        return []
    cue_phrases, cue_words = _cue_vocab(tighten)
    backchannels = _backchannel_set(tighten)
    filler_lexicon = _lexicon(tighten.get("filler_words", [])) | _discourse_marker_set(tighten)
    excluded_word_indexes = frozenset(
        word_index
        for start_i, end_i, _token in (
            *_lexicon_phrase_hits(words, backchannels, include_suppressed=True),
            *_lexicon_phrase_hits(words, filler_lexicon | backchannels),
        )
        for word_index in range(start_i, end_i + 1)
    )
    ctx = _RetakeContext(
        track_id=track_id,
        max_gap_sec=max_gap_sec,
        cue_phrases=cue_phrases,
        cue_words=cue_words,
        excluded_word_indexes=excluded_word_indexes,
        existing_spans=[*existing_spans, *((c.start, c.end) for c in existing_candidates)],
        project=project,
        peer_indexes=peer_indexes,
    )
    candidates: list[_CutCandidate] = []
    i = 0
    while i < len(units) - 1:
        max_k = 1
        k_limit = min(_MAX_SENTENCES_PER_TAKE, len(units) - i)
        while max_k < k_limit and units[i + max_k].start - units[i + max_k - 1].end <= max_gap_sec:
            max_k += 1
        matched: _RetakeMatch | None = None
        for k in range(max_k, 0, -1):
            matched = _find_best_retake_match(words, units, i, k, ctx)
            if matched is not None:
                break
        if matched is None:
            i += 1
            continue
        start_i = units[i].start_i
        end_i = matched.end_i
        preview_tokens = [
            tok.replace(":", "") for tok in units[i].tokens[:4] if tok.replace(":", "")
        ]
        preview_slug = " ".join(preview_tokens) or "take"
        candidates.append(
            _CutCandidate(
                track_id=track_id,
                start=words[start_i].start,
                end=words[end_i].end,
                reason=f"{RESTART_RETAKE_REASON_PREFIX}{preview_slug}",
                cut_kind="restart",
                filler_confidence=_span_confidence(words, start_i, end_i),
                min_start=_bounded_retake_start(words, start_i),
                max_end=words[matched.next_kept_i].start,
                review_only=True,
            )
        )
        if matched.take2_tail is not None:
            units[matched.next_unit_index] = matched.take2_tail
        i = matched.next_unit_index
    return candidates
