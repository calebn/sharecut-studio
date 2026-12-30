"""Transcript quality flags, alignment success checks, and silence/evidence gating."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from podcast_mcp.engines.asr_options import AsrOptions, normalize_language
from podcast_mcp.engines.asr_silence import (
    SpeechLevels,
    below_evidence_floor,
    refresh_silence_flags,
    silence_filter_fingerprint,
)
from podcast_mcp.engines.asr_timing import (
    ANOMALOUS_WORD_DURATION_REASON,
    DEFAULT_MAX_WORD_DURATION_SEC,
    word_duration_is_anomalous,
)
from podcast_mcp.engines.media_probe import has_several_audio_streams
from podcast_mcp.engines.transcribe_jobs import TranscribeJob
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord

log = logging.getLogger(__name__)

# ``forced_alignment_jobs`` statuses where the aligner's times replaced Whisper's
# (set in ``_align_words``); ``keep_whisper`` records ``failed`` / ``skipped``.
ALIGNMENT_SUCCESS_STATUSES = frozenset({"aligned", "cached"})


def forced_alignment_succeeded(entry: Mapping[str, Any]) -> bool:
    """True when a ``forced_alignment_jobs`` entry re-timed at least one word."""
    return entry.get("status") in ALIGNMENT_SUCCESS_STATUSES and entry.get("aligned_words", 0) > 0


def flag_anomalous_asr_durations(
    words: list[TranscriptWord],
    *,
    max_word_sec: float = DEFAULT_MAX_WORD_DURATION_SEC,
    track_id: str | None = None,
    mutate: bool = True,
) -> list[dict[str, Any]]:
    """Mark stretched ASR tokens as deferred without changing start/end.

    Whisper sometimes emits one token spanning many seconds of real speech.
    Clamping ``end`` would invent false boundaries; instead keep timestamps
    and surface the span for refine / audition. A word the span trim marked
    ``overlong`` (#979) is that case under the duration cap, so it is flagged too.
    """
    flags: list[dict[str, Any]] = []
    for i, w in enumerate(words):
        dur = w.end - w.start
        if not (w.overlong or word_duration_is_anomalous(dur, max_word_sec)):
            continue
        # Only fill None; a rescan does not upgrade an existing status.
        if mutate and w.audibility_status is None:
            w.audibility_status = "deferred"
        entry: dict[str, Any] = {
            "word_index": i,
            "text": w.text,
            "start": w.start,
            "end": w.end,
            "duration_sec": round(dur, 3),
            "reason": ANOMALOUS_WORD_DURATION_REASON,
        }
        if track_id is not None:
            entry["track_id"] = track_id
        flags.append(entry)
    return flags


def collect_anomalous_asr_duration_flags(
    project: EpisodeProject,
    *,
    max_word_sec: float = DEFAULT_MAX_WORD_DURATION_SEC,
    mutate: bool = True,
) -> list[dict[str, Any]]:
    """Scan project transcripts for stretched words (flag-only; no time rewrite)."""
    flags: list[dict[str, Any]] = []
    for tr in project.transcripts:
        flags.extend(
            flag_anomalous_asr_durations(
                tr.words,
                max_word_sec=max_word_sec,
                track_id=tr.track_id,
                mutate=mutate,
            )
        )
    return flags


PUNCTUATION_RATE_OUTLIER_REASON = "punctuation_rate_outlier"

# A track below this floor never trips the check: with everyone's rate this low
# (e.g. a language Whisper doesn't punctuate, or very short, filler-only tracks)
# there is no reliable peer baseline to compare against.
_PUNCTUATION_OUTLIER_MIN_PEER_RATE = 0.05
# Flag a track whose own rate is this fraction of its peers' average or less.
_PUNCTUATION_OUTLIER_RATIO = 0.25
# Below this many words, per-track punctuation rate is too noisy to trust: simulating a
# healthy 0.12-true-rate track against 0.17 peers false-flagged 5-11% of the time at
# 20-50 words and 0.5% at 100.
_PUNCTUATION_OUTLIER_MIN_WORDS = 100

# ASCII, then CJK/full-width IDEOGRAPHIC FULL STOP, FULLWIDTH EXCLAMATION MARK and
# FULLWIDTH QUESTION MARK (written by codepoint, not literally, so they can't be
# mistaken for their ASCII lookalikes when read in a diff).
_TERMINAL_MARKS = frozenset(".!?" + "".join(chr(cp) for cp in (0x3002, 0xFF01, 0xFF1F)))
# A word ending in a closing quote or bracket around real terminal punctuation
# ('."', ."]) must not read as unpunctuated: RIGHT SINGLE QUOTATION MARK, RIGHT DOUBLE
# QUOTATION MARK, SINGLE RIGHT-POINTING ANGLE QUOTATION MARK, RIGHT-POINTING DOUBLE
# ANGLE QUOTATION MARK.
_TRAILING_CLOSERS = "\"')]}" + "".join(chr(cp) for cp in (0x2019, 0x201D, 0x203A, 0x00BB))


def _end_punctuated(word: TranscriptWord) -> bool:
    text = word.text.rstrip().rstrip(_TRAILING_CLOSERS)
    return text[-1:] in _TERMINAL_MARKS


def track_punctuation_rate(words: list[TranscriptWord]) -> float | None:
    """Fraction of ``words`` ending in terminal punctuation; None below the minimum sample."""
    if len(words) < _PUNCTUATION_OUTLIER_MIN_WORDS:
        return None
    return sum(1 for w in words if _end_punctuated(w)) / len(words)


def collect_punctuation_outlier_flags(project: EpisodeProject) -> list[dict[str, Any]]:
    """Flag a dialogue track whose punctuation rate is far below its peers'.

    ``condition_on_previous_text`` can lock a track into an unpunctuated, uncased
    style for its whole length once its first decode window comes out that way
    (#769); this catches the result without redecoding anything. Needs at least
    two tracks with a large enough sample to have a peer baseline.
    """
    rates = {
        tr.track_id: rate
        for tr in project.transcripts
        if (rate := track_punctuation_rate(tr.words)) is not None
    }
    if len(rates) < 2:
        return []
    flags: list[dict[str, Any]] = []
    for track_id, rate in rates.items():
        peers = [r for tid, r in rates.items() if tid != track_id]
        peer_average = sum(peers) / len(peers)
        if peer_average < _PUNCTUATION_OUTLIER_MIN_PEER_RATE:
            continue
        if rate <= peer_average * _PUNCTUATION_OUTLIER_RATIO:
            flags.append(
                {
                    "track_id": track_id,
                    "punctuation_rate": round(rate, 4),
                    "peer_average_rate": round(peer_average, 4),
                    "reason": PUNCTUATION_RATE_OUTLIER_REASON,
                }
            )
    return flags


def apply_job_silence_and_evidence(
    transcript: Transcript,
    job: TranscribeJob,
    options: AsrOptions,
    *,
    sha: str,
    evidence: SpeechLevels | None,
    align_entry: dict[str, Any] | None,
) -> bool:
    """Run post-alignment silence filtering and evidence gating for one job.

    Returns True when the silence filter could not decode the job's audio.
    """
    n = refresh_silence_flags(
        transcript.words,
        job.audio,
        options,
        evidence=evidence,
        track_id=job.track_id,
    )
    min_score = options.forced_alignment_min_word_score
    if (
        align_entry is not None
        and min_score > 0
        and (
            forced_alignment_succeeded(align_entry)
            or any(w.alignment_score is not None for w in transcript.words)
        )
    ):
        align_entry["no_evidence_words"] = sum(
            1
            for w in transcript.words
            if w.suspect_hallucination and below_evidence_floor(w.alignment_score, min_score)
        )
    if n is None:
        transcript.silence_filter_fingerprint = None
        return True
    transcript.silence_filter_fingerprint = silence_filter_fingerprint(
        transcript.words,
        sha,
        options,
        evidence=evidence.fingerprint_term(job.track_id) if evidence is not None else "own",
        first_stream=has_several_audio_streams(job.audio),
    )
    if n:
        log.info(
            "%s: %d word(s) flagged suspect_hallucination (silence or no aligner evidence)",
            job.label,
            n,
        )
    return False


def prepare_job_transcript(
    transcript: Transcript,
    job: TranscribeJob,
    *,
    sha: str,
    language: str | None,
) -> None:
    """Stamp job identity onto ``transcript`` and clear alignment/silence markers."""
    transcript.track_id = job.track_id
    transcript.source_id = job.source_id
    transcript.audio_sha256 = sha
    if requested := normalize_language(language):
        transcript.asr_language = requested
    # Whisper's own times until _align_words re-times them (the ASR cache never holds a marker).
    transcript.word_aligner = None
    transcript.alignment_score_method = None
    # Cached words carry no silence flags or alignment scores: they are recomputed
    # from the current transcribe.silence_filter settings (not a cache input)
    # on every read, and _align_words re-derives the scores.
    for word in transcript.words:
        word.suspect_hallucination = False
        word.alignment_score = None
