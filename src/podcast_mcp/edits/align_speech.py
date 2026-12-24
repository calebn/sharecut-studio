"""Transcript speech evidence: tokens, bleed n-gram offsets and own-speech islands."""

from __future__ import annotations

import collections
import statistics
from collections.abc import Sequence
from typing import NamedTuple

from podcast_mcp.engines.ranges import merge_timeline_ranges
from podcast_mcp.engines.transcript_align import WordToken, speech_intervals
from podcast_mcp.models import Clip, EpisodeProject, Track, TranscriptWord
from podcast_mcp.util.wer import normalize_token

MIN_BLEED_MATCHES = 5
BLEED_MIN_SHARE = 0.3  # weighted share of matched n-grams that must agree
COMMON_NGRAM_WEIGHT = 0.2  # n-grams made only of filler/stopwords count less
COMMON_BLEED_WORDS = frozenset(
    {
        "i", "i'm", "you", "know", "yeah", "yes", "no", "don't", "dont", "the", "a", "an",
        "and", "it", "it's", "that", "like", "so", "um", "uh", "right", "okay", "ok", "oh",
        "well", "mean", "just", "is", "was", "to", "of", "in", "we", "think", "really",
        "what", "do", "not", "but", "this", "be", "have", "sure", "mm", "hmm", "mhm",
    }
)  # fmt: skip
BLEED_AGREE_SEC = 0.75
NGRAM_N = 3
MAX_WORD_AUDIBILITY_SEC = 2.0  # drop Whisper silence hallucinations from occupancy


def words_to_tokens(words: list[TranscriptWord]) -> list[WordToken]:
    out: list[WordToken] = []
    for w in words:
        if getattr(w, "suppressed", False):
            continue
        conf = w.confidence if w.confidence is not None else 1.0
        if w.end <= w.start:
            continue
        out.append(WordToken(text=w.text, start=w.start, end=w.end, confidence=float(conf)))
    return out


def transcript_for_clip(
    project: EpisodeProject,
    track_id: str,
    source_id: str | None,
) -> list[WordToken]:
    """Tokens from this recording; primary-media aliases may use track-level words."""
    chosen = project.transcript_for_source(track_id, source_id)
    if chosen is None:
        return []
    return words_to_tokens(list(chosen.words or []))


def peer_ngram_set(
    peers: list[list[WordToken]],
    *,
    n: int = NGRAM_N,
    min_confidence: float = 0.5,
) -> set[str]:
    """Normalized n-grams of every peer list (grams never cross a list boundary)."""
    peer_ngrams: set[str] = set()
    for peer in peers:
        parts = [normalize_token(w.text) for w in peer if w.confidence >= min_confidence]
        parts = [p for p in parts if p]
        for i in range(len(parts) - n + 1):
            peer_ngrams.add(" ".join(parts[i : i + n]))
    return peer_ngrams


def own_speech_tokens(
    tokens: list[WordToken],
    peers: list[list[WordToken]],
    *,
    n: int = NGRAM_N,
    min_confidence: float = 0.5,
    peer_ngrams: set[str] | None = None,
) -> list[WordToken]:
    """Drop tokens that belong to n-grams shared with a peer (bleed copies).

    ``peer_ngrams`` is the precomputed ``peer_ngram_set(peers, n=n, min_confidence=...)``;
    when given, ``peers`` is not read.
    """
    if peer_ngrams is None:
        peer_ngrams = peer_ngram_set(peers, n=n, min_confidence=min_confidence)

    if not peer_ngrams:
        return [w for w in tokens if w.confidence >= min_confidence]

    keep = [False] * len(tokens)
    parts = [normalize_token(w.text) for w in tokens]
    conf_ok = [w.confidence >= min_confidence for w in tokens]
    for i, _w in enumerate(tokens):
        if not conf_ok[i] or not parts[i]:
            continue
        is_bleed = False
        for start in range(max(0, i - n + 1), i + 1):
            end = start + n
            if end > len(parts):
                continue
            if not all(conf_ok[j] and parts[j] for j in range(start, end)):
                continue
            gram = " ".join(parts[start:end])
            if gram in peer_ngrams:
                is_bleed = True
                break
        if not is_bleed:
            keep[i] = True
    return [w for i, w in enumerate(tokens) if keep[i]]


def _is_common_ngram(gram: str) -> bool:
    return all(tok in COMMON_BLEED_WORDS for tok in gram.split())


def _weighted_median(values: list[float], weights: list[float]) -> float:
    """Lower weighted median: first value whose cumulative weight reaches half the total.

    Zero total weight returns the smallest value; NaN weights fall through to the largest.
    """
    pairs = sorted(zip(values, weights, strict=True))
    half = sum(w for _v, w in pairs) / 2.0
    acc = 0.0
    for v, w in pairs:
        acc += w
        if acc >= half:
            return float(v)
    return float(pairs[-1][0])


class BleedRef(NamedTuple):
    """Reference-side bleed data: it depends only on the reference words, n and min_confidence.

    Fields: ``parts`` is (normalized text, start, end) per kept word; ``grams`` is the n-gram
    starting at each part, in order; ``counts`` is the multiplicity of each n-gram;
    ``positions`` maps each n-gram to its ascending indexes in ``grams``.
    """

    parts: list[tuple[str, float, float]]
    grams: list[str]
    counts: collections.Counter[str]
    positions: dict[str, list[int]]


def build_bleed_ref(
    tokens: list[WordToken], *, n: int = NGRAM_N, min_confidence: float = 0.5
) -> BleedRef:
    """Index the reference words' bleed parts and n-grams for reuse across clips."""
    parts = bleed_parts(tokens, min_confidence=min_confidence)
    grams = [" ".join(p[0] for p in parts[i : i + n]) for i in range(len(parts) - n + 1)]
    positions: dict[str, list[int]] = {}
    for i, gram in enumerate(grams):
        positions.setdefault(gram, []).append(i)
    return BleedRef(parts, grams, collections.Counter(grams), positions)


def bleed_parts(
    tokens: list[WordToken], *, min_confidence: float = 0.5
) -> list[tuple[str, float, float]]:
    """(normalized text, start, end) of each confident, non-empty word."""
    out: list[tuple[str, float, float]] = []
    for w in tokens:
        if w.confidence >= min_confidence and (norm := normalize_token(w.text)):
            out.append((norm, w.start, w.end))
    return out


def bleed_phrase_offsets(
    reference: list[WordToken],
    source: list[WordToken],
    *,
    n: int = NGRAM_N,
    min_confidence: float = 0.5,
    ref_index: BleedRef | None = None,
    agree_sec: float = BLEED_AGREE_SEC,
    min_matches: int = MIN_BLEED_MATCHES,
    min_share: float = BLEED_MIN_SHARE,
) -> tuple[float | None, list[float], str | None]:
    """Return (median_offset, clustered_offsets, detail) when bleed n-grams agree.

    Offset is ``ref_start - src_start`` so positive means the source file's t=0
    plays later on the session clock.

    Pairing: unique (one hit) n-grams form a provisional median; each ref match
    then picks the source hit nearest that median (not always ``hits[0]``).

    Agreement rule: at least ``min_matches`` matches must cluster within
    ``agree_sec`` of the weighted median **and** carry at least ``min_share`` of
    the total weight. Weight is ``1/(ref_count*src_count)`` per n-gram, times
    ``COMMON_NGRAM_WEIGHT`` for filler-only n-grams ("i don't know").

    ``ref_index`` is the precomputed ``build_bleed_ref(reference, n=n, min_confidence=...)``;
    when given, ``reference`` is not read.
    """
    if ref_index is None:
        ref_index = build_bleed_ref(reference, n=n, min_confidence=min_confidence)
    ref_parts, ref_grams, ref_counts, ref_positions = ref_index
    src_parts = bleed_parts(source, min_confidence=min_confidence)
    if len(ref_parts) < n or len(src_parts) < n:
        return None, [], None

    src_index: dict[str, list[tuple[float, float]]] = {}
    for i in range(len(src_parts) - n + 1):
        gram = " ".join(p[0] for p in src_parts[i : i + n])
        src_index.setdefault(gram, []).append((src_parts[i][1], src_parts[i + n - 1][2]))

    order: list[int] = []
    for gram in src_index:
        at = ref_positions.get(gram)
        if at is not None:
            order.extend(at)
    order.sort()
    matches = [(ref_grams[i], ref_parts[i][1], src_index[ref_grams[i]]) for i in order]

    if len(matches) < min_matches:
        return None, [], None

    provisional: list[float] = []
    for _gram, ref_start, hits in matches:
        if len(hits) == 1:
            provisional.append(ref_start - hits[0][0])
    seed = float(statistics.median(provisional)) if provisional else 0.0

    deltas: list[float] = []
    weights: list[float] = []
    samples: list[str] = []
    for gram, ref_start, hits in matches:
        best_hit = min(hits, key=lambda h: abs((ref_start - h[0]) - seed))
        delta = ref_start - best_hit[0]
        deltas.append(delta)
        w = 1.0 / (ref_counts[gram] * len(hits))
        weights.append(w * COMMON_NGRAM_WEIGHT if _is_common_ngram(gram) else w)
        if len(samples) < 5:
            samples.append(f"'{gram}' Δ={delta:+.2f}s")

    if len(deltas) < min_matches:
        return None, deltas, None

    center = _weighted_median(deltas, weights)
    keep = [i for i, d in enumerate(deltas) if abs(d - center) <= agree_sec]
    clustered = [deltas[i] for i in keep]
    total_w = sum(weights) or 1.0
    share = sum(weights[i] for i in keep) / total_w
    if len(clustered) < min_matches or share < min_share:
        return (
            None,
            deltas,
            (
                f"bleed rejected: {len(clustered)}/{len(deltas)} n-grams agree "
                f"(weighted share {share:.0%}; need >= {min_matches} and >= {min_share:.0%})"
            ),
        )
    med = _weighted_median(clustered, [weights[i] for i in keep])
    detail = f"{len(clustered)}/{len(deltas)} bleed n-grams (share {share:.0%}); " + "; ".join(
        samples
    )
    return med, clustered, detail


def union_intervals(groups: list[list[tuple[float, float]]]) -> list[tuple[float, float]]:
    return merge_timeline_ranges([iv for g in groups for iv in g])


def filter_long_tokens(
    tokens: list[WordToken],
    *,
    max_word_sec: float = MAX_WORD_AUDIBILITY_SEC,
) -> list[WordToken]:
    """Drop ASR spans longer than max_word_sec (silence hallucinations)."""
    return [t for t in tokens if (t.end - t.start) <= max_word_sec]


def _long_filtered_peer_ngrams(
    peers: list[list[WordToken]], *, ngram_n: int, max_word_sec: float
) -> set[str]:
    peers_occ = [filter_long_tokens(p, max_word_sec=max_word_sec) for p in peers]
    return peer_ngram_set(peers_occ, n=ngram_n)


def _own_speech_intervals(
    tokens: list[WordToken],
    peers: list[list[WordToken]],
    *,
    ngram_n: int = NGRAM_N,
    max_word_sec: float = MAX_WORD_AUDIBILITY_SEC,
    peer_ngrams: set[str] | None = None,
) -> list[tuple[float, float]]:
    """Own-speech islands after dropping long ASR tokens and peer bleed n-grams.

    ``peer_ngrams`` must be ``peer_ngram_set`` of the long-word-filtered peers
    (see ``_long_filtered_peer_ngrams``); when given, ``peers`` is not read.
    """
    tokens_occ = filter_long_tokens(tokens, max_word_sec=max_word_sec)
    if peer_ngrams is None:
        peer_ngrams = _long_filtered_peer_ngrams(peers, ngram_n=ngram_n, max_word_sec=max_word_sec)
    own = own_speech_tokens(tokens_occ, [], n=ngram_n, peer_ngrams=peer_ngrams)
    return speech_intervals(own)


def _track_peer_ngrams(
    units: Sequence[tuple[Track, Clip, list[WordToken], float]],
    track_id: str,
    *,
    ngram_n: int,
    max_word_sec: float,
) -> set[str]:
    """Bleed n-grams of every other track's units, as ``_own_speech_intervals`` builds them."""
    peers = [tok for t, _c, tok, _d in units if t.id != track_id]
    return _long_filtered_peer_ngrams(peers, ngram_n=ngram_n, max_word_sec=max_word_sec)
