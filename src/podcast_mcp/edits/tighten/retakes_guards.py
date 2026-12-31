"""Pure semantic contrast, alignment, and similarity guards for retake detection."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Literal

from podcast_mcp.edits.tighten.retakes_vocab import (
    _INTERJECTION_WORDS,
    _NON_CONTENT_WORDS,
    _STOPWORDS,
    _TRAILING_CONTRAST_NEGATORS,
    _ends_clean_sentence,
    _expand_contractions,
    _is_closed_class_contrast_token,
    _is_negation_token,
    _is_semantic_replace_token,
)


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
    ends_clean_sentence: bool = False
    ends_clause: bool = False
    ends_restart_marker: bool = False
    token_set: frozenset[str] = frozenset()
    content_set: frozenset[str] = frozenset()


def _shared_prefix_len(tokens_a: Sequence[str], tokens_b: Sequence[str]) -> int:
    prefix_len = 0
    for a, b in zip(tokens_a, tokens_b, strict=False):
        if a != b:
            break
        prefix_len += 1
    return prefix_len


def _opcodes_negation_mismatch(
    exp_a: tuple[str, ...],
    exp_b: tuple[str, ...],
    opcodes: Sequence[tuple[str, int, int, int, int]],
) -> bool:
    last_idx = len(opcodes) - 1
    for idx, (tag, i1, i2, j1, j2) in enumerate(opcodes):
        if tag == "equal":
            continue
        if idx == last_idx and tag == "insert" and i1 == len(exp_a):
            if j1 < j2 and exp_b[j1] in _TRAILING_CONTRAST_NEGATORS:
                return True
            continue
        neg_a = sum(1 for tok in exp_a[i1:i2] if _is_negation_token(tok))
        neg_b = sum(1 for tok in exp_b[j1:j2] if _is_negation_token(tok))
        if neg_a != neg_b:
            return True
    return False


def _opcodes_closed_class_contrast(
    exp_a: tuple[str, ...],
    exp_b: tuple[str, ...],
    opcodes: Sequence[tuple[str, int, int, int, int]],
) -> bool:
    for tag, i1, i2, j1, j2 in opcodes:
        if tag != "replace":
            continue
        left = {tok for tok in exp_a[i1:i2] if _is_closed_class_contrast_token(tok)}
        right = {tok for tok in exp_b[j1:j2] if _is_closed_class_contrast_token(tok)}
        if (left - right) and (right - left):
            return True
    return False


def _opcodes_semantic_replace(
    exp_a: tuple[str, ...],
    exp_b: tuple[str, ...],
    opcodes: Sequence[tuple[str, int, int, int, int]],
    *,
    interior_only: bool,
) -> bool:
    """Reject replacements carrying unequal semantic tokens on both sides.

    Catches chiasmus / antimetabole (``"hosts ... guests"`` -> ``"guests ... hosts"``)
    and pronoun-noun inversions without blocking pure modifier reorderings
    (``insert``/``delete`` opcodes) or article/hesitation swaps.
    """
    for tag, i1, i2, j1, j2 in opcodes:
        if tag != "replace":
            continue
        if interior_only and i2 == len(exp_a) and j2 == len(exp_b):
            continue
        left = {tok for tok in exp_a[i1:i2] if _is_semantic_replace_token(tok)}
        right = {tok for tok in exp_b[j1:j2] if _is_semantic_replace_token(tok)}
        if left and right and left != right:
            return True
    return False


def _contrast_from_opcodes(
    exp_a: tuple[str, ...],
    exp_b: tuple[str, ...],
    opcodes: Sequence[tuple[str, int, int, int, int]],
    *,
    check_semantic: Literal["none", "any", "interior"],
) -> bool:
    """Evaluate negation, leading-insert, closed-class, and semantic-replace contrast rules."""
    if _opcodes_negation_mismatch(exp_a, exp_b, opcodes):
        return True
    if bool(opcodes) and opcodes[0][0] == "insert":
        return True
    if _opcodes_closed_class_contrast(exp_a, exp_b, opcodes):
        return True
    if check_semantic == "any":
        return _opcodes_semantic_replace(exp_a, exp_b, opcodes, interior_only=False)
    if check_semantic == "interior":
        return _opcodes_semantic_replace(exp_a, exp_b, opcodes, interior_only=True)
    return False


def _has_contrast_opcodes(
    tokens_a: Sequence[str],
    tokens_b: Sequence[str],
    *,
    check_semantic: Literal["none", "any", "interior"],
) -> bool:
    """Run negation, leading-insert, closed-class, and semantic-replace checks with one diff."""
    exp_a = _expand_contractions(tokens_a)
    exp_b = _expand_contractions(tokens_b)
    opcodes = SequenceMatcher(None, exp_a, exp_b, autojunk=False).get_opcodes()
    return _contrast_from_opcodes(exp_a, exp_b, opcodes, check_semantic=check_semantic)


def _count_dict(seq: Sequence[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for tok in seq:
        counts[tok] = counts.get(tok, 0) + 1
    return counts


def _non_stop_counts_dict(seq: Sequence[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for tok in seq:
        if tok not in _STOPWORDS:
            counts[tok] = counts.get(tok, 0) + 1
    return counts


@dataclass(frozen=True, slots=True)
class _TokenStatsA:
    """Precomputed token statistics for one Take 1 sequence across candidate windows."""

    tokens: tuple[str, ...]
    counts: dict[str, int]
    content: tuple[str, ...]
    content_set: frozenset[str]
    unique_content: int


def _build_token_stats_a(tokens_a: tuple[str, ...]) -> _TokenStatsA:
    counts: dict[str, int] = {}
    content: list[str] = []
    seen_content: set[str] = set()
    for tok in tokens_a:
        counts[tok] = counts.get(tok, 0) + 1
        if tok not in _NON_CONTENT_WORDS:
            content.append(tok)
            seen_content.add(tok)
    return _TokenStatsA(
        tokens=tokens_a,
        counts=counts,
        content=tuple(content),
        content_set=frozenset(seen_content),
        unique_content=len(seen_content),
    )


def _take1_units_aligned(
    unit_token_lens: Sequence[int],
    tokens_a: Sequence[str],
    tokens_b: Sequence[str],
) -> bool:
    """Require every unit in a multi-unit Take 1 to contribute aligned tokens to Take 2."""
    b_set = set(tokens_b)
    b_has_content = any(tok not in _NON_CONTENT_WORDS for tok in b_set)
    counts_b: dict[str, int] | None = None
    offset = 0
    for length in unit_token_lens:
        end = offset + length
        unit_tokens = tokens_a[offset:end]
        offset = end
        if any(tok not in _NON_CONTENT_WORDS for tok in unit_tokens):
            if not any(tok not in _NON_CONTENT_WORDS and tok in b_set for tok in unit_tokens):
                return False
        else:
            if b_has_content:
                return False
            if counts_b is None:
                counts_b = _count_dict(tokens_b)
            rem = counts_b.copy()
            shared = 0
            for tok in unit_tokens:
                cnt = rem.get(tok, 0)
                if cnt > 0:
                    rem[tok] = cnt - 1
                    shared += 1
                    if shared >= 2:
                        break
            if shared < 2:
                return False
    blocks = SequenceMatcher(None, tokens_a, tokens_b, autojunk=False).get_matching_blocks()
    aligned_a = {
        idx for block in blocks if block.size > 0 for idx in range(block.a, block.a + block.size)
    }
    offset = 0
    for length in unit_token_lens:
        end = offset + length
        unit_tokens = tokens_a[offset:end]
        aligned_tokens = [tokens_a[idx] for idx in range(offset, end) if idx in aligned_a]
        offset = end
        if any(tok not in _NON_CONTENT_WORDS for tok in unit_tokens):
            if not any(tok not in _NON_CONTENT_WORDS for tok in aligned_tokens):
                return False
        elif b_has_content or len(aligned_tokens) < 2:
            return False
    return True


def _has_opening_anchor(
    tokens_a: Sequence[str], tokens_b: Sequence[str], content_a: Sequence[str]
) -> bool:
    if tokens_a[:2] == tokens_b[:2]:
        return True
    return bool(content_a) and content_a[0] in tokens_b[:4]


def _count_non_shared_after_prefix_counts(
    tokens: Sequence[str],
    other_non_stop_counts: dict[str, int],
    prefix_len: int,
) -> int:
    remaining = other_non_stop_counts.copy()
    for tok in tokens[:prefix_len]:
        if tok not in _STOPWORDS:
            cnt = remaining.get(tok, 0)
            if cnt > 0:
                remaining[tok] = cnt - 1
    non_shared = 0
    for tok in tokens[prefix_len:]:
        if tok in _STOPWORDS:
            continue
        cnt = remaining.get(tok, 0)
        if cnt > 0:
            remaining[tok] = cnt - 1
        else:
            non_shared += 1
    return non_shared


def _count_non_shared_after_prefix(
    tokens: Sequence[str], other_non_stop: Sequence[str], prefix_len: int
) -> int:
    return _count_non_shared_after_prefix_counts(tokens, _count_dict(other_non_stop), prefix_len)


def _is_excluded_or_interjection_unit(
    word_indices: Sequence[int],
    tokens: Sequence[str],
    excluded_word_indexes: frozenset[int],
) -> bool:
    """True when every word in a unit is a filler/backchannel lexicon hit or interjection."""
    return bool(tokens) and all(
        idx in excluded_word_indexes or tok in _INTERJECTION_WORDS
        for idx, tok in zip(word_indices, tokens, strict=True)
    )


def _has_modality_flip(
    take1_meta: Sequence[tuple[str, bool]],
    take2_meta: Sequence[tuple[str, bool]],
    *,
    take1_clean_end: bool,
    has_explicit_retake_phrase: bool,
) -> bool:
    """True when clean-ending units flip between declarative (.) and interrogative (?).

    Each metadata entry is ``(last_raw_text, ends_question)``. Incomplete Take 1 units
    (``take1_clean_end=False``) and explicit retake phrases bypass this guard.
    """
    if has_explicit_retake_phrase:
        return False
    _, t1_last_q = take1_meta[-1]
    t2_last_raw, t2_last_q = take2_meta[-1]
    if take1_clean_end and t1_last_q and not t2_last_q:
        return True
    if take1_clean_end and _ends_clean_sentence(t2_last_raw) and (t1_last_q != t2_last_q):
        return True
    return any(
        _ends_clean_sentence(raw1) and _ends_clean_sentence(raw2) and (q1 != q2)
        for (raw1, q1), (raw2, q2) in zip(take1_meta, take2_meta, strict=False)
    )


@dataclass(frozen=True, slots=True)
class _SimilarityBounds:
    prefix_len: int
    prefix_content: int
    cue_short_redo: bool
    shared_content: int
    content_overlap: float
    content_a: tuple[str, ...]
    non_shared_after_prefix: int
    non_stop_b_counts: dict[str, int]


def _eval_similarity_bounds(
    tokens_a: tuple[str, ...],
    tokens_b: tuple[str, ...],
    *,
    has_repair_cue: bool,
    stats_a: _TokenStatsA | None = None,
) -> _SimilarityBounds | None:
    """Lossless O(|A| + |B|) multiset/prefix upper-bound check shared by prefilter and similarity."""
    la, lb = len(tokens_a), len(tokens_b)
    if la < 3 or lb < 3 or (lb < la and lb / la < 0.70 and (2.0 * lb) / (la + lb) < 0.72):
        return None
    sa = stats_a if stats_a is not None else _build_token_stats_a(tokens_a)
    if len(sa.counts) < 2:
        return None
    seen_b = set(tokens_b)
    if len(seen_b) < 2 or sa.content_set.isdisjoint(seen_b):
        return None
    rem = sa.counts.copy()
    shared_tokens = 0
    shared_content = 0
    for tok in tokens_b:
        cnt = rem.get(tok, 0)
        if cnt > 0:
            rem[tok] = cnt - 1
            shared_tokens += 1
            if tok not in _NON_CONTENT_WORDS:
                shared_content += 1
    if shared_content == 0:
        return None

    prefix_len = _shared_prefix_len(tokens_a, tokens_b)
    prefix_content = sum(1 for t in tokens_a[:prefix_len] if t not in _NON_CONTENT_WORDS)
    cue_short_redo = (
        has_repair_cue and prefix_len >= 3 and prefix_content >= 1 and shared_tokens >= 3
    )
    if not cue_short_redo and (
        shared_content < 2
        or sa.unique_content < 2
        or sum(1 for t in seen_b if t not in _NON_CONTENT_WORDS) < 2
    ):
        return None

    max_cov = shared_tokens / la
    max_ratio = (2.0 * shared_tokens) / (la + lb)
    content_overlap = shared_content / max(1, len(sa.content))
    can_prefix = (
        prefix_len >= 3
        and (prefix_content >= 2 or prefix_len >= 4 or cue_short_redo)
        and max_cov >= 0.70
    )
    can_refined = (
        (max_ratio >= 0.72 or max_cov >= 0.75)
        and content_overlap >= 0.65
        and shared_content >= 3
        and _has_opening_anchor(tokens_a, tokens_b, sa.content)
    )
    if not (can_prefix or can_refined):
        return None

    if cue_short_redo or prefix_len > 4:
        return _SimilarityBounds(
            prefix_len=prefix_len,
            prefix_content=prefix_content,
            cue_short_redo=cue_short_redo,
            shared_content=shared_content,
            content_overlap=content_overlap,
            content_a=sa.content,
            non_shared_after_prefix=0,
            non_stop_b_counts={},
        )

    non_stop_b_counts = _non_stop_counts_dict(tokens_b)
    non_shared_after_prefix = _count_non_shared_after_prefix_counts(
        tokens_a, non_stop_b_counts, prefix_len
    )
    if non_shared_after_prefix >= 2 or (non_shared_after_prefix >= 1 and shared_content < 2):
        return None
    return _SimilarityBounds(
        prefix_len=prefix_len,
        prefix_content=prefix_content,
        cue_short_redo=cue_short_redo,
        shared_content=shared_content,
        content_overlap=content_overlap,
        content_a=sa.content,
        non_shared_after_prefix=non_shared_after_prefix,
        non_stop_b_counts=non_stop_b_counts,
    )


def _passes_similarity_bounds(
    tokens_a: tuple[str, ...],
    tokens_b: tuple[str, ...],
    *,
    has_repair_cue: bool,
    stats_a: _TokenStatsA | None = None,
) -> bool:
    return (
        _eval_similarity_bounds(tokens_a, tokens_b, has_repair_cue=has_repair_cue, stats_a=stats_a)
        is not None
    )


_SimCache = dict[
    tuple[tuple[str, ...], tuple[str, ...], bool, bool, bool], tuple[float, float] | None
]


def _retake_similarity(
    tokens_a: tuple[str, ...],
    tokens_b: tuple[str, ...],
    *,
    has_repair_cue: bool = False,
    take1_clean_end: bool = False,
    multi_sentence_redo: bool = False,
    stats_a: _TokenStatsA | None = None,
    sim_cache: _SimCache | None = None,
) -> tuple[float, float] | None:
    """Return ``(ordered_coverage, seq_ratio)`` when ``tokens_a`` is a retake of ``tokens_b``."""
    cache_key: tuple[tuple[str, ...], tuple[str, ...], bool, bool, bool] | None = None
    if sim_cache is not None:
        cache_key = (tokens_a, tokens_b, has_repair_cue, take1_clean_end, multi_sentence_redo)
        if cache_key in sim_cache:
            return sim_cache[cache_key]
    res = _retake_similarity_uncached(
        tokens_a,
        tokens_b,
        has_repair_cue=has_repair_cue,
        take1_clean_end=take1_clean_end,
        multi_sentence_redo=multi_sentence_redo,
        stats_a=stats_a,
    )
    if sim_cache is not None and cache_key is not None:
        if len(sim_cache) >= 4096:
            sim_cache.clear()
        sim_cache[cache_key] = res
    return res


def _retake_similarity_uncached(
    tokens_a: tuple[str, ...],
    tokens_b: tuple[str, ...],
    *,
    has_repair_cue: bool = False,
    take1_clean_end: bool = False,
    multi_sentence_redo: bool = False,
    stats_a: _TokenStatsA | None = None,
) -> tuple[float, float] | None:
    bounds = _eval_similarity_bounds(
        tokens_a, tokens_b, has_repair_cue=has_repair_cue, stats_a=stats_a
    )
    if bounds is None:
        return None
    # Exact identity passes contrast checks and has coverage = ratio = 1.0 when bounds hold.
    if tokens_a == tokens_b:
        return 1.0, 1.0

    ordered_cov: float | None = None
    seq_ratio: float | None = None
    if not has_repair_cue:
        check_semantic: Literal["none", "any", "interior"] = "none"
        if not multi_sentence_redo:
            if bounds.non_shared_after_prefix == 0 and (
                bounds.cue_short_redo or bounds.prefix_len > 4
            ):
                non_shared_after_prefix = _count_non_shared_after_prefix_counts(
                    tokens_a, _non_stop_counts_dict(tokens_b), bounds.prefix_len
                )
            else:
                non_shared_after_prefix = bounds.non_shared_after_prefix
            if take1_clean_end:
                if non_shared_after_prefix >= 1:
                    return None
                check_semantic = "any"
            else:
                non_shared_b_after_prefix = _count_non_shared_after_prefix_counts(
                    tokens_b, _non_stop_counts_dict(tokens_a), bounds.prefix_len
                )
                if (
                    non_shared_after_prefix >= 1 and non_shared_b_after_prefix == 0
                ) or non_shared_after_prefix >= 2:
                    return None
                check_semantic = "interior"
        exp_a = _expand_contractions(tokens_a)
        exp_b = _expand_contractions(tokens_b)
        if exp_a == tokens_a and exp_b == tokens_b:
            opcodes = SequenceMatcher(None, tokens_a, tokens_b, autojunk=False).get_opcodes()
            if _contrast_from_opcodes(exp_a, exp_b, opcodes, check_semantic=check_semantic):
                return None
            matches = sum(i2 - i1 for tag, i1, i2, _, _ in opcodes if tag == "equal")
            ordered_cov = matches / len(tokens_a)
            seq_ratio = (2.0 * matches) / (len(tokens_a) + len(tokens_b))
        else:
            opcodes = SequenceMatcher(None, exp_a, exp_b, autojunk=False).get_opcodes()
            if _contrast_from_opcodes(exp_a, exp_b, opcodes, check_semantic=check_semantic):
                return None

    if ordered_cov is None or seq_ratio is None:
        matcher = SequenceMatcher(None, tokens_a, tokens_b, autojunk=False)
        ordered_cov = sum(block.size for block in matcher.get_matching_blocks()) / len(tokens_a)
        seq_ratio = matcher.ratio()

    prefix_redo = (
        bounds.prefix_len >= 3
        and (bounds.prefix_content >= 2 or bounds.prefix_len >= 4 or bounds.cue_short_redo)
        and ordered_cov >= 0.70
    )
    refined_redo = (
        (seq_ratio >= 0.72 or ordered_cov >= 0.75)
        and bounds.content_overlap >= 0.65
        and bounds.shared_content >= 3
        and _has_opening_anchor(tokens_a, tokens_b, bounds.content_a)
    )
    if not (prefix_redo or refined_redo):
        return None
    return ordered_cov, seq_ratio


def _sentence_pair_matches(
    tokens_a: tuple[str, ...],
    clean_a: bool,
    tokens_b: tuple[str, ...],
    *,
    has_repair_cue: bool,
    allow_revised_tail: bool,
    sim_cache: _SimCache | None = None,
) -> bool:
    if (
        _retake_similarity(
            tokens_a,
            tokens_b,
            has_repair_cue=has_repair_cue,
            take1_clean_end=clean_a,
            multi_sentence_redo=False,
            sim_cache=sim_cache,
        )
        is not None
    ):
        return True
    if not allow_revised_tail:
        return False
    prefix_len = _shared_prefix_len(tokens_a, tokens_b)
    prefix_content = sum(1 for t in tokens_a[:prefix_len] if t not in _NON_CONTENT_WORDS)
    if prefix_len < 3 or prefix_content < 2 or prefix_len / len(tokens_a) < 0.60:
        return False
    if not has_repair_cue:
        non_stop_b_counts = _non_stop_counts_dict(tokens_b)
        non_stop_a_counts = _non_stop_counts_dict(tokens_a)
        non_shared_a = _count_non_shared_after_prefix_counts(
            tokens_a, non_stop_b_counts, prefix_len
        )
        non_shared_b = _count_non_shared_after_prefix_counts(
            tokens_b, non_stop_a_counts, prefix_len
        )
        if non_shared_a >= 1 and non_shared_b == 0:
            return False
        if _has_contrast_opcodes(tokens_a, tokens_b, check_semantic="interior"):
            return False
    return True


def _verify_multi_sentence_alignment(
    sents_a: Sequence[tuple[tuple[str, ...], bool]],
    sents_b: Sequence[tuple[tuple[str, ...], bool]],
    *,
    has_repair_cue: bool,
    sim_cache: _SimCache | None = None,
) -> bool:
    """Verify every logical sentence in Take 1 maps monotonically to a distinct Take 2 sentence."""
    if len(sents_a) < 2:
        return True
    if len(sents_a) > len(sents_b):
        return False
    last_a = len(sents_a) - 1
    if len(sents_a) == len(sents_b):
        return all(
            _sentence_pair_matches(
                s_a,
                clean_a,
                s_b,
                has_repair_cue=has_repair_cue,
                allow_revised_tail=(idx == last_a),
                sim_cache=sim_cache,
            )
            for idx, ((s_a, clean_a), (s_b, _clean_b)) in enumerate(
                zip(sents_a, sents_b, strict=True)
            )
        )
    next_b = 0
    for idx, (s_a, clean_a) in enumerate(sents_a):
        matched_b = -1
        for b_idx in range(next_b, len(sents_b)):
            if _sentence_pair_matches(
                s_a,
                clean_a,
                sents_b[b_idx][0],
                has_repair_cue=has_repair_cue,
                allow_revised_tail=(idx == last_a),
                sim_cache=sim_cache,
            ):
                matched_b = b_idx
                break
        if matched_b < 0:
            return False
        next_b = matched_b + 1
    return True


def _group_logical_sentences(take_units: Sequence[_Unit]) -> list[tuple[tuple[str, ...], bool]]:
    """Merge mid-sentence pause-split fragments into logical ``(tokens, clean_end)`` entries."""
    grouped: list[tuple[tuple[str, ...], bool]] = []
    pending: list[str] = []
    for unit in take_units:
        pending.extend(unit.tokens)
        if unit.ends_clean_sentence:
            grouped.append((tuple(pending), True))
            pending = []
        elif unit.ends_restart_marker:
            grouped.append((tuple(pending), False))
            pending = []
    if pending:
        grouped.append((tuple(pending), take_units[-1].ends_clause))
    return grouped


def _unit_shares_tokens(unit: _Unit, other_tokens: tuple[str, ...]) -> bool:
    if unit.content_set:
        return not unit.content_set.isdisjoint(other_tokens)
    if any(t not in _NON_CONTENT_WORDS for t in other_tokens):
        return False
    rem = _count_dict(unit.tokens)
    shared = 0
    for tok in other_tokens:
        cnt = rem.get(tok, 0)
        if cnt > 0:
            rem[tok] = cnt - 1
            shared += 1
            if shared >= 2:
                return True
    return False


def _has_unit_modality_flip(
    take1_units: Sequence[_Unit],
    take2_units: Sequence[_Unit],
    *,
    take1_clean_end: bool,
    has_explicit_retake_phrase: bool,
) -> bool:
    if has_explicit_retake_phrase:
        return False
    t1_last_q = take1_units[-1].ends_question
    t2_last = take2_units[-1]
    if take1_clean_end and t1_last_q and not t2_last.ends_question:
        return True
    if take1_clean_end and t2_last.ends_clean_sentence and (t1_last_q != t2_last.ends_question):
        return True
    return any(
        u1.ends_clean_sentence and u2.ends_clean_sentence and (u1.ends_question != u2.ends_question)
        for u1, u2 in zip(take1_units, take2_units, strict=False)
    )


@dataclass(frozen=True, slots=True)
class _ScoreContext:
    """Shared invariant parameters for scoring candidate Take 2 windows against one Take 1."""

    tokens_a: tuple[str, ...]
    has_repair_cue: bool = False
    has_explicit_retake_phrase: bool = False
    take1_clean_sentence: bool = False
    take1_clause_end: bool = False
    stats_a: _TokenStatsA | None = None
    sents_a: list[tuple[tuple[str, ...], bool]] | None = None
    check_m2_anchor: bool = True
    sim_cache: _SimCache | None = None


def _score_take2_window(
    take1_units: Sequence[_Unit],
    take2_units: tuple[_Unit, ...],
    cfg: _ScoreContext,
) -> tuple[float, float, int] | None:
    k = len(take1_units)
    m = len(take2_units)
    tokens_a = cfg.tokens_a
    if _has_unit_modality_flip(
        take1_units,
        take2_units,
        take1_clean_end=cfg.take1_clean_sentence,
        has_explicit_retake_phrase=cfg.has_explicit_retake_phrase,
    ):
        return None
    if m >= 2 and cfg.check_m2_anchor:
        take1_first_content = [t for t in take1_units[0].tokens if t not in _NON_CONTENT_WORDS]
        if not _unit_shares_tokens(
            take2_units[0], take1_units[0].tokens
        ) or not _has_opening_anchor(
            take1_units[0].tokens, take2_units[0].tokens, take1_first_content
        ):
            return None
    tokens_b = (
        take2_units[0].tokens
        if m == 1
        else tuple(tok for unit in take2_units for tok in unit.tokens)
    )
    # Single-unit k==1, m==1 skips redundant prefilter because _retake_similarity checks identical bounds first.
    if k == 1 and m == 1:
        sim = _retake_similarity(
            tokens_a,
            tokens_b,
            has_repair_cue=cfg.has_repair_cue,
            take1_clean_end=cfg.take1_clause_end,
            multi_sentence_redo=False,
            stats_a=cfg.stats_a,
            sim_cache=cfg.sim_cache,
        )
        if sim is None:
            return None
        return (round(sim[0], 6), round(sim[1], 6), -1)
    if not _passes_similarity_bounds(
        tokens_a, tokens_b, has_repair_cue=cfg.has_repair_cue, stats_a=cfg.stats_a
    ):
        return None
    if k >= 2 and not _take1_units_aligned(
        tuple(len(unit.tokens) for unit in take1_units), tokens_a, tokens_b
    ):
        return None
    resolved_sents_a = (
        cfg.sents_a if cfg.sents_a is not None else _group_logical_sentences(take1_units)
    )
    sents_b = _group_logical_sentences(take2_units)
    if len(resolved_sents_a) >= 2 and not _verify_multi_sentence_alignment(
        resolved_sents_a, sents_b, has_repair_cue=cfg.has_repair_cue, sim_cache=cfg.sim_cache
    ):
        return None
    if m >= 2 and m > k and not _unit_shares_tokens(take2_units[-1], tokens_a):
        prefix_tokens_b = tuple(tok for unit in take2_units[:k] for tok in unit.tokens)
        if (
            _retake_similarity(
                tokens_a,
                prefix_tokens_b,
                has_repair_cue=cfg.has_repair_cue,
                take1_clean_end=cfg.take1_clause_end,
                stats_a=cfg.stats_a,
                sim_cache=cfg.sim_cache,
            )
            is None
        ):
            return None
    multi_sentence_redo = len(resolved_sents_a) >= 2 and len(sents_b) >= 2
    sim = _retake_similarity(
        tokens_a,
        tokens_b,
        has_repair_cue=cfg.has_repair_cue,
        take1_clean_end=cfg.take1_clause_end,
        multi_sentence_redo=multi_sentence_redo,
        stats_a=cfg.stats_a,
        sim_cache=cfg.sim_cache,
    )
    if sim is None:
        return None
    return (round(sim[0], 6), round(sim[1], 6), -m)
