"""Separated and multi-sentence retake candidate detection."""

from __future__ import annotations

import itertools
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from podcast_mcp.config.defaults import bounded_float
from podcast_mcp.edits.tighten.candidate import _CutCandidate
from podcast_mcp.edits.tighten.lexicon import (
    _active_filler_set,
    _backchannel_set,
    _discourse_marker_set,
    _lexicon_phrase_hits,
    _prev_nonsuppressed,
    _span_confidence,
)
from podcast_mcp.edits.tighten.repeats import _bounded_repeat_start
from podcast_mcp.edits.tighten.retakes_guards import (
    _build_token_stats_a,
    _group_logical_sentences,
    _has_opening_anchor,
    _is_excluded_or_interjection_unit,
    _passes_similarity_bounds,
    _score_take2_window,
    _ScoreContext,
    _SimCache,
    _TokenStatsA,
    _Unit,
    _unit_shares_tokens,
)
from podcast_mcp.edits.tighten.retakes_vocab import (
    _BASE_CUE_PHRASES,
    _BASE_CUE_WORDS,
    _NEGATIVE_ANSWER_WORDS,
    _NON_CONTENT_WORDS,
    _RESTART_MARKER_RE,
    _TRAILING_STUMBLE_STOPWORDS,
    _contains_explicit_retake_phrase,
    _contains_repair_cue,
    _index_phrases,
    _unit_end_flags,
)
from podcast_mcp.edits.tighten_reasons import RESTART_RETAKE_REASON_PREFIX
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject, TranscriptWord
from podcast_mcp.util.sentences import ends_sentence
from podcast_mcp.util.text import lexicon_form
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
class _RetakeMatch:
    next_unit_index: int
    take2_tail: _Unit | None
    end_i: int
    next_kept_i: int


@dataclass(frozen=True, slots=True)
class _ExistingSpanIndex:
    spans: tuple[tuple[float, float], ...]
    starts: tuple[float, ...]
    end_reach: tuple[float, ...]

    @classmethod
    def build(cls, existing_spans: Sequence[tuple[float, float]]) -> _ExistingSpanIndex:
        ordered = tuple(sorted(existing_spans))
        return cls(
            spans=ordered,
            starts=tuple(s for s, _ in ordered),
            end_reach=tuple(itertools.accumulate((e for _, e in ordered), max)),
        )


def _overlaps_existing(
    start: float,
    end: float,
    existing_spans: Sequence[tuple[float, float]] | _ExistingSpanIndex,
) -> bool:
    span = end - start
    if span <= 0:
        return False
    if isinstance(existing_spans, _ExistingSpanIndex):
        spans = existing_spans.spans
        if not spans:
            return False
        first = bisect_left(existing_spans.end_reach, min(start, end - 1e-6))
        stop = bisect_right(existing_spans.starts, max(end, start + 1e-6))
        candidates: Sequence[tuple[float, float]] = spans[first:stop]
    else:
        candidates = existing_spans
    for ex_start, ex_end in candidates:
        if ex_start <= start + 1e-6 and ex_end >= end - 1e-6:
            return True
        overlap = min(end, ex_end) - max(start, ex_start)
        if overlap >= _EXISTING_SPAN_OVERLAP_FRACTION * span:
            return True
    return False


def _build_unit(
    words: list[TranscriptWord],
    indices: list[int],
    tokens: tuple[str, ...] | None = None,
) -> _Unit:
    toks = tokens if tokens is not None else tuple(lexicon_form(words[i].text) for i in indices)
    token_set = frozenset(toks)
    last_raw = words[indices[-1]].text
    ends_q, ends_clean, ends_cl, ends_restart = _unit_end_flags(last_raw)
    return _Unit(
        word_indices=tuple(indices),
        tokens=toks,
        raw_texts=tuple(words[i].text for i in indices),
        start_i=indices[0],
        end_i=indices[-1],
        start=words[indices[0]].start,
        end=words[indices[-1]].end,
        ends_question=ends_q,
        ends_clean_sentence=ends_clean,
        ends_clause=ends_cl,
        ends_restart_marker=ends_restart,
        token_set=token_set,
        content_set=token_set - _NON_CONTENT_WORDS,
    )


def _slice_tail_unit(words: list[TranscriptWord], unit: _Unit, strip_len: int) -> _Unit:
    """Slice trailing tokens of an existing unit without re-computing lexicon or end flags."""
    toks = unit.tokens[strip_len:]
    word_indices = unit.word_indices[strip_len:]
    token_set = frozenset(toks)
    return _Unit(
        word_indices=word_indices,
        tokens=toks,
        raw_texts=unit.raw_texts[strip_len:],
        start_i=word_indices[0],
        end_i=unit.end_i,
        start=words[word_indices[0]].start,
        end=unit.end,
        ends_question=unit.ends_question,
        ends_clean_sentence=unit.ends_clean_sentence,
        ends_clause=unit.ends_clause,
        ends_restart_marker=unit.ends_restart_marker,
        token_set=token_set,
        content_set=token_set - _NON_CONTENT_WORDS,
    )


def _segment_units(words: list[TranscriptWord]) -> list[_Unit]:
    usable: list[tuple[int, str]] = []
    for i, word in enumerate(words):
        if not word.suppressed and word.end > word.start:
            lex = lexicon_form(word.text)
            if lex:
                usable.append((i, lex))
    if not usable:
        return []
    units: list[_Unit] = []
    cur_indices: list[int] = []
    cur_tokens: list[str] = []
    n_usable = len(usable)
    for pos, (idx, lex) in enumerate(usable):
        cur_indices.append(idx)
        cur_tokens.append(lex)
        split = ends_sentence(words[idx].text)
        if not split and pos + 1 < n_usable:
            nxt_idx = usable[pos + 1][0]
            if words[nxt_idx].start - words[idx].end >= _RETAKE_PAUSE_SPLIT_SEC:
                split = True
        if split:
            units.append(_build_unit(words, cur_indices, tuple(cur_tokens)))
            cur_indices = []
            cur_tokens = []
    if cur_indices:
        units.append(_build_unit(words, cur_indices, tuple(cur_tokens)))
    return units


def _cue_vocab(
    tighten: dict[str, Any], *, language: str = "en"
) -> tuple[tuple[tuple[str, ...], ...], frozenset[str]]:
    phrases: set[tuple[str, ...]] = set(_BASE_CUE_PHRASES) if language == "en" else set()
    single_words = set(_BASE_CUE_WORDS) if language == "en" else set()
    fillers, _ = _active_filler_set(tighten, language=language)
    for form in fillers:
        parts = tuple(form.split())
        if len(parts) == 1:
            single_words.add(parts[0])
        else:
            phrases.add(parts)
    ordered_phrases = tuple(sorted(phrases, key=lambda p: (-len(p), p)))
    return ordered_phrases, frozenset(single_words)


def _consume_cue_tokens(
    tokens: Sequence[str],
    raw_texts: Sequence[str],
    cue_phrases: tuple[tuple[str, ...], ...],
    cue_words: frozenset[str],
    *,
    phrases_by_first: dict[str, tuple[tuple[str, ...], ...]] | None = None,
) -> int:
    pos = 0
    n = len(tokens)
    tok_tuple = tokens if isinstance(tokens, tuple) else tuple(tokens)
    while pos < n:
        tok = tok_tuple[pos]
        matched_phrase = False
        candidates = phrases_by_first.get(tok, ()) if phrases_by_first is not None else cue_phrases
        for phrase in candidates:
            plen = len(phrase)
            if pos + plen <= n and tok_tuple[pos : pos + plen] == phrase:
                pos += plen
                matched_phrase = True
                break
        if matched_phrase:
            continue
        if tok in cue_words or _RESTART_MARKER_RE.search(raw_texts[pos].rstrip()):
            pos += 1
            continue
        break
    return pos


def _is_cue_tokens(
    tokens: Sequence[str],
    raw_texts: Sequence[str],
    start_sec: float,
    end_sec: float,
    cue_phrases: tuple[tuple[str, ...], ...],
    cue_words: frozenset[str],
    *,
    phrases_by_first: dict[str, tuple[tuple[str, ...], ...]] | None = None,
) -> bool:
    if not tokens:
        return True
    if len(tokens) > _MAX_INTERVENING_WORDS or end_sec - start_sec > _MAX_INTERVENING_SPAN_SEC:
        return False
    consumed = _consume_cue_tokens(
        tokens, raw_texts, cue_phrases, cue_words, phrases_by_first=phrases_by_first
    )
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
        if multi and len(unit.tokens) < 3 and unit.ends_clean_sentence:
            return False
    return True


def _has_intra_take_gap(take_units: Sequence[_Unit], max_gap_sec: float) -> bool:
    return any(
        take_units[idx + 1].start - take_units[idx].end > max_gap_sec
        for idx in range(len(take_units) - 1)
    )


def _peer_spoke_between(
    track_id: str,
    a_start: float,
    b_start: float,
    *,
    project: EpisodeProject | None,
    peer_indexes: dict[str, PeerTrackSpeechIndex] | None,
    timeline: SessionTimeline | None = None,
) -> bool:
    peer_index = peer_indexes.get(track_id) if peer_indexes is not None else None
    if peer_index is None or b_start <= a_start:
        return False
    if project is not None:
        st = timeline or SessionTimeline(project)
        spans: list[tuple[float, float]] = [
            (float(lo), float(hi))
            for lo, hi in st.map_source_span(track_id, SourceSec(a_start), SourceSec(b_start))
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


@dataclass(frozen=True)
class _RetakeContext:
    track_id: str
    max_gap_sec: float
    cue_phrases: tuple[tuple[str, ...], ...]
    cue_words: frozenset[str]
    excluded_word_indexes: frozenset[int]
    existing_spans: Sequence[tuple[float, float]] | _ExistingSpanIndex
    project: EpisodeProject | None
    peer_indexes: dict[str, PeerTrackSpeechIndex] | None
    timeline: SessionTimeline | None = None
    cue_phrases_by_first: dict[str, tuple[tuple[str, ...], ...]] | None = None
    unit_excluded: list[bool] | None = None
    unit_short_clean: list[bool] | None = None
    cue_prefix_cache: dict[tuple[int, bool], int] = field(default_factory=dict)
    tail_cache: dict[tuple[int, int], tuple[_Unit, bool]] = field(default_factory=dict)
    sim_cache: _SimCache = field(default_factory=dict)


def _passes_similarity_prefilter(
    tokens_a: tuple[str, ...],
    tokens_b: tuple[str, ...],
    *,
    has_repair_cue: bool,
    stats_a: _TokenStatsA | None = None,
) -> bool:
    """Lossless O(|A| + |B|) multiset/prefix upper-bound check matching ``_retake_similarity``."""
    return _passes_similarity_bounds(
        tokens_a, tokens_b, has_repair_cue=has_repair_cue, stats_a=stats_a
    )


@dataclass(frozen=True, slots=True)
class _Take1Query:
    tokens_a: tuple[str, ...]
    stats_a: _TokenStatsA
    sents_a: list[tuple[tuple[str, ...], bool]] | None
    content_set: frozenset[str]


def _resolve_take2_cue_and_tail(
    words: list[TranscriptWord],
    take1_units: list[_Unit],
    intervening: list[_Unit],
    head_j: _Unit,
    j: int,
    strip_len: int,
    ctx: _RetakeContext,
    t1_content: frozenset[str],
) -> tuple[_Unit, int, bool, bool] | None:
    cue_tokens = (
        tuple(tok for unit in intervening for tok in unit.tokens) + head_j.tokens[:strip_len]
    )
    if cue_tokens:
        cue_raw = (
            tuple(raw for unit in intervening for raw in unit.raw_texts)
            + head_j.raw_texts[:strip_len]
        )
        active_cue_words = _active_cue_words(take1_units[-1], ctx.cue_words)
        first_cue_i = intervening[0].start_i if intervening else head_j.start_i
        last_cue_i = head_j.word_indices[strip_len - 1] if strip_len > 0 else intervening[-1].end_i
        if not _is_cue_tokens(
            cue_tokens,
            cue_raw,
            words[first_cue_i].start,
            words[last_cue_i].end,
            ctx.cue_phrases,
            active_cue_words,
            phrases_by_first=ctx.cue_phrases_by_first,
        ):
            return None
        end_i = last_cue_i
        has_repair_cue = _contains_repair_cue(
            cue_tokens, ends_question=take1_units[-1].ends_question
        )
        has_explicit_retake_phrase = _contains_explicit_retake_phrase(cue_tokens)
    else:
        end_i = take1_units[-1].end_i
        has_repair_cue = False
        has_explicit_retake_phrase = False

    if not has_repair_cue and len(t1_content) < 2:
        return None
    if strip_len:
        tail_key = (j, strip_len)
        cached_tail = ctx.tail_cache.get(tail_key)
        if cached_tail is not None:
            tail_j, tail_invalid = cached_tail
        else:
            tail_j = _slice_tail_unit(words, head_j, strip_len)
            tail_invalid = not _valid_take_units((tail_j,), ctx.excluded_word_indexes)
            ctx.tail_cache[tail_key] = (tail_j, tail_invalid)
        if tail_invalid:
            return None
    else:
        tail_j = head_j
        if ctx.unit_excluded is not None and ctx.unit_short_clean is not None:
            if ctx.unit_excluded[j]:
                return None
        elif not _valid_take_units((tail_j,), ctx.excluded_word_indexes):
            return None
    return tail_j, end_i, has_repair_cue, has_explicit_retake_phrase


def _eval_take2_candidate(
    words: list[TranscriptWord],
    units: list[_Unit],
    i: int,
    k: int,
    j: int,
    strip_len: int,
    ctx: _RetakeContext,
    *,
    query: _Take1Query | None = None,
) -> tuple[tuple[float, float, int], _RetakeMatch] | None:
    take1_units = units[i : i + k]
    head_j = units[j]
    next_kept_i = head_j.word_indices[strip_len]
    b_start = words[next_kept_i].start
    if b_start - take1_units[-1].end > ctx.max_gap_sec:
        return None
    t1_content = (
        query.content_set
        if query is not None
        else frozenset().union(*(unit.content_set for unit in take1_units))
    )
    resolved = _resolve_take2_cue_and_tail(
        words, take1_units, units[i + k : j], head_j, j, strip_len, ctx, t1_content
    )
    if resolved is None:
        return None
    tail_j, end_i, has_repair_cue, has_explicit_retake_phrase = resolved

    t1_tokens = (
        query.tokens_a if query is not None else tuple(t for u in take1_units for t in u.tokens)
    )
    score_cfg = _ScoreContext(
        tokens_a=t1_tokens,
        has_repair_cue=has_repair_cue,
        has_explicit_retake_phrase=has_explicit_retake_phrase,
        take1_clean_sentence=take1_units[-1].ends_clean_sentence,
        take1_clause_end=take1_units[-1].ends_clause,
        stats_a=query.stats_a if query is not None else _build_token_stats_a(t1_tokens),
        sents_a=query.sents_a if query is not None else None,
        check_m2_anchor=False,
        sim_cache=ctx.sim_cache,
    )
    best_score: tuple[float, float, int] | None = None
    best_match: _RetakeMatch | None = None
    take2_token_set: set[str] = set()
    take2_content_set: set[str] = set()
    ext_checks_ok: bool | None = None
    t1_first_content: list[str] | None = None

    def _ext_ok() -> bool:
        nonlocal ext_checks_ok
        if ext_checks_ok is None:
            ext_checks_ok = not _overlaps_existing(
                words[take1_units[0].start_i].start, words[end_i].end, ctx.existing_spans
            ) and not _peer_spoke_between(
                ctx.track_id,
                take1_units[0].start,
                b_start,
                project=ctx.project,
                peer_indexes=ctx.peer_indexes,
                timeline=ctx.timeline,
            )
        return ext_checks_ok

    for m in range(1, min(_MAX_SENTENCES_PER_TAKE, len(units) - j) + 1):
        take2_units = (tail_j, *units[j + 1 : j + m])
        added = take2_units[-1]
        take2_token_set.update(added.token_set)
        take2_content_set.update(added.content_set)
        if m >= 2:
            if m == 2:
                if t1_first_content is None:
                    t1_first_content = [
                        t for t in take1_units[0].tokens if t not in _NON_CONTENT_WORDS
                    ]
                if not (
                    _unit_shares_tokens(tail_j, take1_units[0].tokens)
                    and _has_opening_anchor(take1_units[0].tokens, tail_j.tokens, t1_first_content)
                ):
                    break
            if take2_units[-1].start - take2_units[-2].end > ctx.max_gap_sec:
                break
            if not _valid_take_units(take2_units, ctx.excluded_word_indexes):
                break
        if len(take2_token_set) < 2 or t1_content.isdisjoint(take2_content_set):
            continue
        if not has_repair_cue and len(take2_content_set) < 2:
            continue
        score = _score_take2_window(take1_units, take2_units, score_cfg)
        if m >= 2:
            if not _ext_ok():
                return None
            if _peer_spoke_between(
                ctx.track_id,
                b_start,
                take2_units[-1].end,
                project=ctx.project,
                peer_indexes=ctx.peer_indexes,
                timeline=ctx.timeline,
            ):
                break
        if score is not None:
            if not _ext_ok():
                return None
            if best_score is None or score > best_score:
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
    if ctx.unit_excluded is not None and ctx.unit_short_clean is not None:
        multi = k >= 2
        for u_idx in range(i, i + k):
            if ctx.unit_excluded[u_idx] or (multi and ctx.unit_short_clean[u_idx]):
                return None
    elif not _valid_take_units(take1_units, ctx.excluded_word_indexes):
        return None
    if _has_intra_take_gap(take1_units, ctx.max_gap_sec):
        return None
    take1_token_set = frozenset().union(*(unit.token_set for unit in take1_units))
    take1_content_set = frozenset().union(*(unit.content_set for unit in take1_units))
    if len(take1_token_set) < 2 or not take1_content_set:
        return None

    query: _Take1Query | None = None
    req_unit_sets = [u.content_set for u in take1_units if u.content_set] if k >= 2 else None
    t1_ends_q = take1_units[-1].ends_question
    active_cue_words = _active_cue_words(take1_units[-1], ctx.cue_words)
    inter_word_count = 0
    inter_tokens: list[str] = []
    inter_raw: list[str] = []
    n_units = len(units)
    for j in range(i + k, n_units):
        head_j = units[j]
        if head_j.start - take1_units[-1].end > ctx.max_gap_sec:
            break
        if j > i + k:
            prev_u = units[j - 1]
            inter_word_count += len(prev_u.tokens)
            inter_tokens.extend(prev_u.tokens)
            inter_raw.extend(prev_u.raw_texts)
        if inter_word_count > _MAX_INTERVENING_WORDS:
            break

        max_m = min(_MAX_SENTENCES_PER_TAKE, n_units - j)
        if req_unit_sets is not None:
            has_overlap = all(
                any(not req.isdisjoint(units[u_idx].content_set) for u_idx in range(j, j + max_m))
                for req in req_unit_sets
            )
        else:
            has_overlap = any(
                not take1_content_set.isdisjoint(units[u_idx].content_set)
                for u_idx in range(j, j + max_m)
            )
        if has_overlap:
            if query is None:
                tokens_a = (
                    take1_units[0].tokens
                    if k == 1
                    else tuple(tok for unit in take1_units for tok in unit.tokens)
                )
                query = _Take1Query(
                    tokens_a=tokens_a,
                    stats_a=_build_token_stats_a(tokens_a),
                    sents_a=_group_logical_sentences(take1_units) if k >= 2 else None,
                    content_set=take1_content_set,
                )
            cache_key = (j, t1_ends_q)
            prefix_len = ctx.cue_prefix_cache.get(cache_key)
            if prefix_len is None:
                prefix_len = _consume_cue_tokens(
                    head_j.tokens,
                    head_j.raw_texts,
                    ctx.cue_phrases,
                    active_cue_words,
                    phrases_by_first=ctx.cue_phrases_by_first,
                )
                ctx.cue_prefix_cache[cache_key] = prefix_len
            strip_options = (
                (0, prefix_len)
                if (prefix_len > 0 and len(head_j.tokens) - prefix_len >= 3)
                else (0,)
            )

            best_score: tuple[float, float, int] | None = None
            best_match: _RetakeMatch | None = None
            for strip_len in strip_options:
                candidate = _eval_take2_candidate(
                    words, units, i, k, j, strip_len, ctx, query=query
                )
                if candidate is None:
                    continue
                score, match = candidate
                if best_score is None or score > best_score:
                    best_score = score
                    best_match = match
            if best_match is not None:
                return best_match
        if j > i + k and not _is_cue_tokens(
            inter_tokens,
            inter_raw,
            units[i + k].start,
            units[j - 1].end,
            ctx.cue_phrases,
            active_cue_words,
            phrases_by_first=ctx.cue_phrases_by_first,
        ):
            break
    return None


def _collect_retake_candidates(
    words: list[TranscriptWord],
    track_id: str,
    tighten: dict[str, Any],
    *,
    language: str = "en",
    project: EpisodeProject | None = None,
    peer_indexes: dict[str, PeerTrackSpeechIndex] | None = None,
    existing_spans: Sequence[tuple[float, float]] = (),
    existing_candidates: Sequence[_CutCandidate] = (),
    timeline: SessionTimeline | None = None,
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
    cue_phrases, cue_words = _cue_vocab(tighten, language=language)
    backchannels = _backchannel_set(tighten, language=language)
    active_fillers, _ = _active_filler_set(tighten, language=language)
    filler_lexicon = active_fillers | _discourse_marker_set(tighten, language=language)
    excluded_word_indexes = frozenset(
        word_index
        for start_i, end_i, _token in (
            *_lexicon_phrase_hits(words, backchannels, include_suppressed=True),
            *_lexicon_phrase_hits(words, filler_lexicon | backchannels),
        )
        for word_index in range(start_i, end_i + 1)
    )
    unit_excluded = [
        _is_excluded_or_interjection_unit(u.word_indices, u.tokens, excluded_word_indexes)
        for u in units
    ]
    unit_short_clean = [len(u.tokens) < 3 and u.ends_clean_sentence for u in units]
    ctx = _RetakeContext(
        track_id=track_id,
        max_gap_sec=max_gap_sec,
        cue_phrases=cue_phrases,
        cue_words=cue_words,
        excluded_word_indexes=excluded_word_indexes,
        existing_spans=_ExistingSpanIndex.build(
            [*existing_spans, *((c.start, c.end) for c in existing_candidates)]
        ),
        project=project,
        peer_indexes=peer_indexes,
        timeline=timeline
        or (SessionTimeline(project, frozen=True) if project is not None else None),
        cue_phrases_by_first=_index_phrases(cue_phrases),
        unit_excluded=unit_excluded,
        unit_short_clean=unit_short_clean,
    )
    candidates: list[_CutCandidate] = []
    i = 0
    n_units = len(units)
    while i < n_units - 1:
        if unit_excluded[i] or unit_short_clean[i]:
            i += 1
            continue
        max_k = 1
        k_limit = min(_MAX_SENTENCES_PER_TAKE, n_units - i)
        while max_k < k_limit and units[i + max_k].start - units[i + max_k - 1].end <= max_gap_sec:
            if unit_excluded[i + max_k] or unit_short_clean[i + max_k]:
                break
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
            idx_rep = matched.next_unit_index
            units[idx_rep] = matched.take2_tail
            unit_excluded[idx_rep] = _is_excluded_or_interjection_unit(
                matched.take2_tail.word_indices,
                matched.take2_tail.tokens,
                excluded_word_indexes,
            )
            unit_short_clean[idx_rep] = (
                len(matched.take2_tail.tokens) < 3 and matched.take2_tail.ends_clean_sentence
            )
            ctx.cue_prefix_cache.pop((idx_rep, False), None)
            ctx.cue_prefix_cache.pop((idx_rep, True), None)
            for k_del in [k_c for k_c in ctx.tail_cache if k_c[0] == idx_rep]:
                del ctx.tail_cache[k_del]
        i = matched.next_unit_index
    return candidates
