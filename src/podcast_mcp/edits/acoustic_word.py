"""Does a proposed acoustic span hold a word the transcript missed?

An acoustic gap run is voiced audio the transcript has no word for. Most are hesitations,
laughs and backchannels, but some are real words the ASR dropped, and cutting those loses
speech. The test is the recogniser itself: the span, taken alone with a little silence
either side, goes through the project's own Whisper model. A word that comes back flags the
proposal ``possible_word``; it is still proposed, because detection labels and never hides
(``docs/filler-cut-quality.md`` § Non-speech sounds).

Shape tests (voiced length, spectral motion) cannot tell a drawn-out "Then" from "umm", and
a backchannel moves as much as a word does, so they are not used. The model hears the
difference.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Callable, Mapping
from typing import Any

import numpy as np

from podcast_mcp.edits.pending_ops import require_track_id
from podcast_mcp.edits.tighten_reasons import (
    POSSIBLE_WORD_FLAG,
    is_acoustic_filler_reason,
    is_possible_word_reason,
)
from podcast_mcp.engines.models.whisper import (
    ENGLISH_ONLY_REFUSAL_CODE,
    WhisperWeightsMissingError,
)
from podcast_mcp.models import EditDecision
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.model_missing import ModelMissing
from podcast_mcp.util.progress import (
    CancelledProgress,
    raise_if_cancel_requested,
    resolve_progress_task,
)
from podcast_mcp.util.project_state import current_cancel_check

log = logging.getLogger(__name__)

WHISPER_SAMPLE_RATE = 16_000
# Silence either side of the span when isolated: bare bursts read as clicks at edges.
SPAN_PAD_SEC = 0.3
# Real surrounding track audio on each side for the differential context-window probe (#2648).
CONTEXT_PAD_SEC = 1.5
# Linear edge ramp when muting the candidate span in the differential pass (no click edges).
MUTE_RAMP_SEC = 0.005
# Sensitive Silero VAD so quiet real speech survives while noise/silence is suppressed.
PROBE_VAD_PARAMETERS: Mapping[str, float | int] = {
    "threshold": 0.3,
    "min_speech_duration_ms": 80,
    "min_silence_duration_ms": 100,
}
# Keeps the model from tidying a hesitation away and lets it write the sound it hears.
DISFLUENCY_PROMPT = "Umm, uh, hmm. Uh, um, mm-hmm. Uhh."
# A fixed count, so the same span reads the same from run to run (#2632).
PROBE_CPU_THREADS = 4

# Sounds a model writes down that are not words: hesitations, laughs, backchannels, breaths.
_NON_WORD = re.compile(
    r"^(u+h+|u+m+|h+m+|m+|m+h+m+|a+h+|o+h+|e+h+|(?:h+a+h*-)*(?:h+a+)+h*|(?:h+e+h*-)*(?:h+e+)+h*|uh-?huh|mm-?hmm|huh)$"
)

SpanTranscriber = Callable[[np.ndarray, str | None], str]


def content_words(text: str) -> list[str]:
    """Normalized non-hesitation tokens (Unicode letters and digits) in ``text``."""
    words: list[str] = []
    for token in text.replace("...", " ").split():
        letters = "".join(ch for ch in token.lower() if ch.isalnum() or ch == "-").strip("-")
        if letters and not _NON_WORD.match(letters):
            words.append(letters)
    return words


def heard_a_word(text: str) -> bool:
    """True when ``text`` holds a token that is not a hesitation, laugh or backchannel."""
    return bool(content_words(text))


def _mute_span(samples: np.ndarray, start_idx: int, end_idx: int) -> np.ndarray:
    """Return a float32 copy of ``samples`` with ``[start_idx, end_idx)`` muted via 5 ms ramps."""
    out = np.array(samples, dtype=np.float32, copy=True)
    n = out.size
    lo = max(0, min(start_idx, n))
    hi = max(lo, min(end_idx, n))
    out[lo:hi] = 0.0
    ramp_len = round(MUTE_RAMP_SEC * WHISPER_SAMPLE_RATE)
    if ramp_len > 0:
        pre_len = min(ramp_len, lo)
        if pre_len > 0:
            out[lo - pre_len : lo] *= np.linspace(
                1.0, 0.0, pre_len, endpoint=False, dtype=np.float32
            )
        post_len = min(ramp_len, n - hi)
        if post_len > 0:
            out[hi : hi + post_len] *= np.linspace(
                0.0, 1.0, post_len, endpoint=False, dtype=np.float32
            )
    return out


def span_heard_a_word(
    samples: np.ndarray,
    transcribe: SpanTranscriber,
    language: str | None,
    *,
    before: np.ndarray | None = None,
    after: np.ndarray | None = None,
) -> bool:
    """Whether ``transcribe`` hears a word attributable to 16 kHz ``samples``."""
    span_f32 = samples.astype(np.float32, copy=False)
    pre = (
        before.astype(np.float32, copy=False)
        if before is not None and before.size > 0
        else np.zeros(0, dtype=np.float32)
    )
    post = (
        after.astype(np.float32, copy=False)
        if after is not None and after.size > 0
        else np.zeros(0, dtype=np.float32)
    )
    if pre.size > 0 or post.size > 0:
        ctx = np.concatenate([pre, span_f32, post])
        intact = Counter(content_words(transcribe(ctx, language)))
        if not intact:
            return False
        muted_ctx = _mute_span(ctx, pre.size, pre.size + span_f32.size)
        muted = Counter(content_words(transcribe(muted_ctx, language)))
        return bool(intact - muted)
    pad = np.zeros(round(SPAN_PAD_SEC * WHISPER_SAMPLE_RATE), dtype=np.float32)
    padded = np.concatenate([pad, span_f32, pad])
    return heard_a_word(transcribe(padded, language))


def flag_possible_words(
    decisions: list[EditDecision],
    window: Callable[[str, float, float], np.ndarray | None],
    transcribe: SpanTranscriber,
    languages: Mapping[str, str | None],
    skip_counts: dict[str, int] | None = None,
) -> int:
    """Add ``:possible_word`` to each acoustic decision whose span the model hears as a word.

    ``window(track_id, start, end)`` returns the track's 16 kHz samples, or ``None`` when
    there are none to read; ``languages`` maps each track to its transcript's language.
    A non-missing decode error on one span increments ``word_probe:failed`` on
    ``skip_counts`` and leaves the rest of the loop to finish. An English-only
    model refusing a track's language increments ``word_probe:language_unsupported``
    once for that track and the track's later spans are not heard. Returns how many
    decisions were flagged.
    """
    counts = skip_counts if skip_counts is not None else {}
    to_hear: list[tuple[EditDecision, np.ndarray, np.ndarray | None, np.ndarray | None]] = []
    for decision in decisions:
        if decision.track_id is None:
            continue
        if not is_acoustic_filler_reason(decision.reason):
            continue
        if is_possible_word_reason(decision.reason):
            continue
        samples = window(decision.track_id, decision.start, decision.end)
        if samples is None or samples.size == 0:
            continue
        before = (
            window(decision.track_id, max(0.0, decision.start - CONTEXT_PAD_SEC), decision.start)
            if decision.start > 0.0
            else None
        )
        after = window(decision.track_id, decision.end, decision.end + CONTEXT_PAD_SEC)
        to_hear.append((decision, samples, before, after))
    if not to_hear:
        return 0

    flagged = 0
    refused: set[str] = set()
    with resolve_progress_task(
        "word-probe",
        "Listening for missed words",
        total=len(to_hear),
    ) as task:
        task.set_phase("span", "Hearing acoustic runs…")
        for decision, samples, before, after in to_hear:
            raise_if_cancel_requested(current_cancel_check())
            track_id = require_track_id(decision)
            if track_id in refused:
                task.advance(1)
                continue
            try:
                heard = span_heard_a_word(
                    samples, transcribe, languages.get(track_id), before=before, after=after
                )
            except (WhisperWeightsMissingError, ModelMissing):
                raise
            except CancelledProgress:
                raise
            except CodedValueError as exc:
                if exc.code == ENGLISH_ONLY_REFUSAL_CODE:
                    refused.add(track_id)
                    key = "word_probe:language_unsupported"
                else:
                    key = "word_probe:failed"
                counts[key] = counts.get(key, 0) + 1
            except Exception:
                log.debug("Word probe failed for %s", decision.track_id, exc_info=True)
                counts["word_probe:failed"] = counts.get("word_probe:failed", 0) + 1
            else:
                if heard:
                    decision.reason = f"{decision.reason}:{POSSIBLE_WORD_FLAG}"
                    flagged += 1
            task.advance(1)
    return flagged


def whisper_span_transcriber(defaults: dict[str, Any]) -> SpanTranscriber:
    """A transcriber over the project's configured Whisper model, loaded on first use."""
    from podcast_mcp.engines.asr_options import normalize_language
    from podcast_mcp.engines.models.whisper import DEFAULT_WHISPER_MODEL
    from podcast_mcp.engines.transcribe import TranscriptionEngine

    transcribe_cfg = defaults.get("transcribe") or {}
    model = transcribe_cfg.get("model", DEFAULT_WHISPER_MODEL)
    default_lang = normalize_language(transcribe_cfg.get("language")) or "en"
    # The span check compares short phrases against a threshold: keep it on the CPU until
    # GPU output is proven equivalent there (#2248).
    engine = TranscriptionEngine(
        model_size=model, device="cpu", defaults=defaults, cpu_threads=PROBE_CPU_THREADS
    )

    def transcribe(samples: np.ndarray, language: str | None) -> str:
        return engine.transcribe_samples(
            samples,
            language=normalize_language(language) or default_lang,
            initial_prompt=DISFLUENCY_PROMPT,
            vad_filter=True,
            vad_parameters=PROBE_VAD_PARAMETERS,
        )

    return transcribe
