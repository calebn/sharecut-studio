"""Pure semantic contrast, alignment, and similarity guards for retake detection."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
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


def _take1_units_aligned(
    unit_token_lens: Sequence[int],
    tokens_a: Sequence[str],
    tokens_b: Sequence[str],
) -> bool:
    """Require every unit in a multi-unit Take 1 to contribute aligned tokens to Take 2."""
    b_set = set(tokens_b)
    b_has_content = any(tok not in _NON_CONTENT_WORDS for tok in b_set)
    counts_b: Counter[str] | None = None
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
                counts_b = Counter(tokens_b)
            if sum((Counter(unit_tokens) & counts_b).values()) < 2:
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


def _count_non_shared_after_prefix(
    tokens: Sequence[str], other_non_stop: Sequence[str], prefix_len: int
) -> int:
    remaining = Counter(other_non_stop)
    for tok in tokens[:prefix_len]:
        if tok not in _STOPWORDS and remaining[tok] > 0:
            remaining[tok] -= 1
    non_shared = 0
    for tok in tokens[prefix_len:]:
        if tok in _STOPWORDS:
            continue
        if remaining[tok] > 0:
            remaining[tok] -= 1
        else:
            non_shared += 1
    return non_shared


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
    set_a = set(tokens_a)
    set_b = set(tokens_b)
    if len(set_a) < 2 or len(set_b) < 2:
        return None
    shared_set = set_a & set_b
    if not shared_set or not any(t not in _NON_CONTENT_WORDS for t in shared_set):
        return None

    content_a = [t for t in tokens_a if t not in _NON_CONTENT_WORDS]
    content_b = [t for t in tokens_b if t not in _NON_CONTENT_WORDS]
    shared_content = sum((Counter(content_a) & Counter(content_b)).values())
    shared_tokens = sum((Counter(tokens_a) & Counter(tokens_b)).values())

    prefix_len = _shared_prefix_len(tokens_a, tokens_b)
    prefix_content = sum(1 for t in tokens_a[:prefix_len] if t not in _NON_CONTENT_WORDS)

    cue_short_redo = (
        has_repair_cue and prefix_len >= 3 and prefix_content >= 1 and shared_tokens >= 3
    )
    if not cue_short_redo and (
        shared_content < 2 or len(set(content_a)) < 2 or len(set(content_b)) < 2
    ):
        return None

    max_cov = shared_tokens / len(tokens_a)
    max_ratio = (2.0 * shared_tokens) / (len(tokens_a) + len(tokens_b))
    content_overlap = shared_content / max(1, len(content_a))
    can_prefix = (
        prefix_len >= 3
        and (prefix_content >= 2 or prefix_len >= 4 or cue_short_redo)
        and max_cov >= 0.70
    )
    can_refined = (
        (max_ratio >= 0.72 or max_cov >= 0.75)
        and content_overlap >= 0.65
        and shared_content >= 3
        and _has_opening_anchor(tokens_a, tokens_b, content_a)
    )
    if not (can_prefix or can_refined):
        return None

    non_stop_b = [t for t in tokens_b if t not in _STOPWORDS]
    non_shared_after_prefix = _count_non_shared_after_prefix(tokens_a, non_stop_b, prefix_len)
    if (
        not cue_short_redo
        and prefix_len <= 4
        and (non_shared_after_prefix >= 2 or (non_shared_after_prefix >= 1 and shared_content < 2))
    ):
        return None

    if not has_repair_cue:
        check_semantic: Literal["none", "any", "interior"] = "none"
        if not multi_sentence_redo:
            if take1_clean_end:
                if non_shared_after_prefix >= 1:
                    return None
                check_semantic = "any"
            else:
                non_stop_a = [t for t in tokens_a if t not in _STOPWORDS]
                non_shared_b_after_prefix = _count_non_shared_after_prefix(
                    tokens_b, non_stop_a, prefix_len
                )
                if (
                    non_shared_after_prefix >= 1 and non_shared_b_after_prefix == 0
                ) or non_shared_after_prefix >= 2:
                    return None
                check_semantic = "interior"
        if _has_contrast_opcodes(tokens_a, tokens_b, check_semantic=check_semantic):
            return None

    matcher = SequenceMatcher(None, tokens_a, tokens_b, autojunk=False)
    ordered_cov = sum(block.size for block in matcher.get_matching_blocks()) / len(tokens_a)
    seq_ratio = matcher.ratio()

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


def _sentence_pair_matches(
    tokens_a: tuple[str, ...],
    clean_a: bool,
    tokens_b: tuple[str, ...],
    *,
    has_repair_cue: bool,
    allow_revised_tail: bool,
) -> bool:
    if (
        _retake_similarity(
            tokens_a,
            tokens_b,
            has_repair_cue=has_repair_cue,
            take1_clean_end=clean_a,
            multi_sentence_redo=False,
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
        non_stop_a = [t for t in tokens_a if t not in _STOPWORDS]
        non_stop_b = [t for t in tokens_b if t not in _STOPWORDS]
        non_shared_a = _count_non_shared_after_prefix(tokens_a, non_stop_b, prefix_len)
        non_shared_b = _count_non_shared_after_prefix(tokens_b, non_stop_a, prefix_len)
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
            ):
                matched_b = b_idx
                break
        if matched_b < 0:
            return False
        next_b = matched_b + 1
    return True
