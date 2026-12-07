"""Whisper segment-to-word extraction, confidence fallback, and language resolution."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from podcast_mcp.engines.asr_options import normalize_language
from podcast_mcp.engines.ctc_forced_align import SILENCE_MARGIN_ABOVE_DIGITAL_DB
from podcast_mcp.models import TranscriptWord
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB

# Conservative fallback word confidence when segment.words is empty or lacks probability.
# Kept strictly below the unsure-word (0.7) and discourse-confidence (0.6) thresholds
# so missing word probabilities never masquerade as high confidence (1.0).
FALLBACK_WORD_CONFIDENCE_MAX = 0.55
FALLBACK_WORD_CONFIDENCE_DEFAULT = 0.5


def finite_float(value: object) -> float | None:
    """Return ``float(value)`` when ``value`` is a finite real number, else ``None``."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    out = float(value)
    return out if math.isfinite(out) else None


def fallback_word_confidence(avg_logprob: float | None) -> float:
    """Derive a conservative word confidence from segment ``avg_logprob``."""
    if avg_logprob is None:
        return FALLBACK_WORD_CONFIDENCE_DEFAULT
    return round(max(0.0, min(FALLBACK_WORD_CONFIDENCE_MAX, math.exp(avg_logprob))), 4)


def resolve_transcript_languages(requested: object, info: Any) -> tuple[str, str | None]:
    """Return ``(transcript.language, transcript.asr_language)`` from config + Whisper info."""
    req = normalize_language(requested)
    detected = normalize_language(getattr(info, "language", None))
    resolved = req or detected
    return (resolved or "en"), resolved


def extract_segment_words(segment: Any) -> tuple[list[TranscriptWord], list[object]]:
    """Convert one faster-whisper segment into ``TranscriptWord`` entries and compression ratios."""
    avg_logprob = finite_float(getattr(segment, "avg_logprob", None))
    no_speech_prob = finite_float(getattr(segment, "no_speech_prob", None))
    compression_ratio = finite_float(getattr(segment, "compression_ratio", None))
    fallback_conf = fallback_word_confidence(avg_logprob)

    words: list[TranscriptWord] = []
    if segment.words:
        for w in segment.words:
            prob = finite_float(getattr(w, "probability", None))
            words.append(
                TranscriptWord(
                    text=(w.word or "").strip(),
                    start=float(w.start),
                    end=float(w.end),
                    confidence=fallback_conf if prob is None else prob,
                    segment_avg_logprob=avg_logprob,
                    segment_no_speech_prob=no_speech_prob,
                    segment_compression_ratio=compression_ratio,
                )
            )
    else:
        text = (segment.text or "").strip()
        if text:
            words.append(
                TranscriptWord(
                    text=text,
                    start=float(segment.start),
                    end=float(segment.end),
                    confidence=fallback_conf,
                    segment_avg_logprob=avg_logprob,
                    segment_no_speech_prob=no_speech_prob,
                    segment_compression_ratio=compression_ratio,
                )
            )
    ratios: list[object] = [getattr(segment, "compression_ratio", None)] * len(words)
    return words, ratios


def record_low_posterior_evidence(
    words: Sequence[TranscriptWord],
    spans: Sequence[tuple[float, float] | None],
    scores: Sequence[float | None],
    *,
    window_rms_db: Sequence[float | None] = (),
) -> None:
    """Keep finite low-posterior aligner scores on non-silent unretimed words for evidence gating.

    ``apply_word_spans`` rejects low-posterior spans so Whisper's timestamps and ``deferred``
    status stay intact; recording the finite posterior on non-silent words lets
    ``flag_words_without_acoustic_evidence`` (#195/#780) still flag hallucinations over noise
    or peer bleed.
    """
    if not scores:
        return
    min_rms_db = DIGITAL_SILENCE_DB + SILENCE_MARGIN_ABOVE_DIGITAL_DB
    for i, (word, span) in enumerate(zip(words, spans, strict=True)):
        if word.alignment_score is not None or span is None:
            continue
        win_rms = window_rms_db[i] if window_rms_db else None
        if win_rms is not None and win_rms <= min_rms_db:
            continue
        score = scores[i]
        if score is not None and math.isfinite(score):
            word.alignment_score = score
