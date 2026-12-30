"""ASR decoding, alignment execution, and pure JSON/alignment cache parsers."""

from __future__ import annotations

import json
import logging
import math
import re
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

import numpy as np

from podcast_mcp.engines.asr_input import asr_input, info_duration
from podcast_mcp.engines.asr_loops import LoopReport, guard_transcript
from podcast_mcp.engines.asr_options import AsrOptions, normalize_language
from podcast_mcp.engines.asr_segments import (
    extract_segment_words,
    record_low_posterior_evidence,
    resolve_transcript_languages,
)
from podcast_mcp.engines.models.whisper import WhisperWeightsMissingError
from podcast_mcp.engines.transcribe_jobs import (
    TRANSCRIBE_CANCELLED as TRANSCRIBE_CANCELLED,
)
from podcast_mcp.engines.transcribe_jobs import TranscribeJob
from podcast_mcp.engines.whisper_device import CPU_PLACEMENT, WhisperPlacement
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.model_missing import ModelMissing
from podcast_mcp.util.progress import (
    CancelledProgress,
    raise_if_cancel_requested,
    resolve_progress_task,
)
from podcast_mcp.util.project_state import current_cancel_check

if TYPE_CHECKING:
    from podcast_mcp.engines.word_align import WordAligner, WordAlignResult

log = logging.getLogger(__name__)

_T = TypeVar("_T")

# Seed for the fallback-temperature sampler, so decoding the same audio twice gives the same words (#2530).
DECODE_SEED = 1
# A bare "out of memory" is left out: the host raises it too, and the CPU needs more host memory.
_GPU_ERROR = re.compile(r"cuda|cublas|cudnn|\bgpu\b", re.IGNORECASE)
# The probe's loop ratio is faster-whisper's own compression_ratio_threshold.
_PROBE_MAX_NEW_TOKENS = 64
_PROBE_LOOP_RATIO = 2.4
_PROBE_REPETITION_PENALTY = 1.3


def is_gpu_failure(exc: BaseException) -> bool:
    """True when ``exc``, or an exception it was raised from, reads as a GPU error."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        if isinstance(cur, ModelMissing | CancelledProgress):
            return False
        if _GPU_ERROR.search(str(cur)):
            return True
        seen.add(id(cur))
        cur = cur.__cause__ or (None if cur.__suppress_context__ else cur.__context__)
    return False


def initial_placement(device: str) -> WhisperPlacement | None:
    """Validate Whisper device selection and return the fixed placement, or None for auto."""
    if device not in ("auto", "cpu", "cuda"):
        raise CodedValueError(
            f"Unknown Whisper device {device!r}. Choose auto, cpu or cuda",
            code="invalid_request",
        )
    return {
        "cpu": CPU_PLACEMENT,
        "cuda": WhisperPlacement("cuda", "float16"),
    }.get(device)


def load_faster_whisper_model(
    model_size: str,
    model_path: str | None,
    *,
    resolve_model_path: Callable[[str], str],
    on_model_path: Callable[[str], None],
    choose_placement: Callable[[], WhisperPlacement],
    load_model: Callable[[Any, str, WhisperPlacement], Any],
    fall_back_to_cpu: Callable[[str, BaseException | None], None],
) -> Any:
    """Seed ctranslate2 and load a faster-whisper model with CPU fallback on GPU load error."""
    import ctranslate2
    from faster_whisper import WhisperModel

    # The fallback sampler's generator lives in the model's worker threads and takes
    # this seed when they start, so a model loaded now decodes the same way every time.
    ctranslate2.set_random_seed(DECODE_SEED)
    try:
        resolved = model_path if model_path is not None else resolve_model_path(model_size)
        on_model_path(resolved)
    except WhisperWeightsMissingError:
        from podcast_mcp.engines.models.registry import require_model

        require_model("whisper", model_size, memoize=False)
        raise
    placement = choose_placement()
    try:
        return load_model(WhisperModel, resolved, placement)
    except Exception as exc:
        # No text gate: a compute-type error names no CUDA library.
        if placement.device == "cpu" or isinstance(exc, ModelMissing | CancelledProgress):
            raise
        fall_back_to_cpu(f"the GPU model would not load ({exc})", exc)
        return load_model(WhisperModel, resolved, CPU_PLACEMENT)


def read_json_cache(path: Path, what: str, parse: Callable[[Any], _T]) -> _T | None:
    """``parse`` of a JSON cache file, or None (miss) when absent or unreadable."""
    if not path.is_file():
        return None
    try:
        return parse(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        # json.JSONDecodeError and pydantic.ValidationError are ValueErrors.
        log.warning("ignoring unreadable %s %s: %s", what, path.name, exc)
        return None


def parse_align_cache(data: Any) -> tuple[list[tuple[float, float] | None], list[float | None]]:
    spans = [None if s is None else (float(s[0]), float(s[1])) for s in data["spans"]]
    scores = [None if s is None else float(s) for s in data["scores"]]
    return spans, scores


def read_align_cache(
    path: Path, count: int
) -> tuple[list[tuple[float, float] | None], list[float | None]] | None:
    """Cached aligned spans + scores, or None (miss) when absent, unreadable or not matching ``count``."""
    parsed = read_json_cache(path, "word-alignment cache", parse_align_cache)
    if parsed is None:
        return None
    spans, scores = parsed
    valid = (
        len(spans) == count
        and len(scores) == count
        and all(s is not None or sc is None for s, sc in zip(spans, scores, strict=True))
        and all(s is None or 0 <= s[0] < s[1] for s in spans)
        and all(sc is None or 0.0 <= sc <= 1.0 for sc in scores)
    )
    if not valid:
        log.warning("ignoring mismatched word-alignment cache %s", path.name)
        return None
    return spans, scores


def build_align_cache_payload(aligner: WordAligner, result: WordAlignResult) -> str:
    """Serialize aligned spans, scores, stats, and timing for the alignment cache."""
    return json.dumps(
        {
            "aligner": aligner.cache_identity(),
            "spans": [None if s is None else list(s) for s in result.spans],
            "scores": list(result.scores) if result.scores else [None] * len(result.spans),
            "stats": result.stats.as_dict(),
            "runtime_sec": round(result.runtime_sec, 3),
        },
        indent=2,
    )


def asr_cache_key(
    model_key: str,
    options: AsrOptions,
    *,
    language: str | None,
    initial_prompt: str | None,
    backend: str,
    has_mics: bool,
) -> str:
    """Compute the short digest covering ASR inputs (without filename suffixes)."""
    key_fields: dict[str, Any] = {
        "model": model_key,
        "language": language,
        "initial_prompt": initial_prompt,
        "decode": options.decode_key(),
    }
    if backend != "faster_whisper":
        key_fields["backend"] = backend
    if has_mics:
        key_fields["channels"] = "mean"
    return short_digest(json.dumps(key_fields, sort_keys=True))


def align_cache_key(
    aligner: WordAligner,
    words: list[TranscriptWord],
    *,
    multi_stream: bool,
) -> str:
    """Compute the short digest covering word-alignment inputs."""
    key_fields: dict[str, object] = {
        "aligner": aligner.cache_identity(),
        "words": [[w.text, w.start, w.end] for w in words],
    }
    if multi_stream:
        key_fields["audio_stream"] = 0
    return short_digest(json.dumps(key_fields, sort_keys=True))


@dataclass(frozen=True)
class AlignCacheHooks:
    load_aligner: Callable[[], WordAligner]
    cache_path: Callable[
        [EpisodeProject, str, Path, WordAligner, list[TranscriptWord], Path | None],
        Path,
    ]
    read_cache: Callable[
        [Path, int], tuple[list[tuple[float, float] | None], list[float | None]] | None
    ]
    write_cache: Callable[[EpisodeProject, Path, Path, WordAligner, WordAlignResult], None]


def align_transcript_words(
    project: EpisodeProject,
    job: TranscribeJob,
    transcript: Transcript,
    asr_cache: Path,
    *,
    use_cache: bool,
    hooks: AlignCacheHooks,
    entry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run forced alignment on ``transcript.words``, updating ``entry`` and returning it."""
    from podcast_mcp.engines.ctc_forced_align import ALIGNMENT_SCORE_METHOD
    from podcast_mcp.engines.word_align import apply_word_spans

    report: dict[str, Any] = (
        entry if entry is not None else {"label": job.label, "track_id": job.track_id}
    )

    def keep_whisper(status: str, reason: str) -> None:
        report.update(
            status=status,
            reason=reason,
            aligned_words=0,
            unaligned_words=len(transcript.words),
        )
        log.warning(
            "%s: forced alignment %s, keeping Whisper timestamps: %s",
            job.label,
            status,
            reason,
        )

    try:
        aligner = hooks.load_aligner()
    except Exception as exc:  # missing model / onnxruntime / corrupt snapshot
        log.debug("Word aligner load failed for %s", job.label, exc_info=True)
        keep_whisper("failed", str(exc))
        return report
    if not aligner.supports_language(transcript.language):
        keep_whisper(
            "skipped",
            f"{aligner.model.id} does not support language {transcript.language!r}",
        )
        return report
    path = hooks.cache_path(project, job.cache_id, asr_cache, aligner, transcript.words, job.audio)
    cached = hooks.read_cache(path, len(transcript.words)) if use_cache else None
    status = "cached"
    align_sec: float | None = None
    window_rms_db: Sequence[float | None] = ()
    if cached is None:
        status = "aligned"
        raise_if_cancel_requested(current_cancel_check(), TRANSCRIBE_CANCELLED)
        try:
            with resolve_progress_task(job.align_progress_task_id, f"Aligning words {job.label}"):
                result = aligner.align(job.audio, transcript.words)
        except Exception as exc:  # decode / inference failure
            log.debug("Word alignment failed for %s", job.label, exc_info=True)
            keep_whisper("failed", str(exc))
            return report
        spans = result.spans
        scores: list[float | None] = list(result.scores) or [None] * len(spans)
        window_rms_db = result.window_rms_db
        align_sec = round(result.runtime_sec, 3)
        hooks.write_cache(project, path, asr_cache, aligner, result)
    else:
        spans, scores = cached
    retimed = apply_word_spans(transcript.words, spans, scores, window_rms_db=window_rms_db)
    record_low_posterior_evidence(transcript.words, spans, scores, window_rms_db=window_rms_db)
    if not retimed:
        keep_whisper("failed", "no words aligned")
        return report
    report.update(
        status=status,
        aligned_words=retimed,
        unaligned_words=len(transcript.words) - retimed,
    )
    if align_sec is not None:
        report["align_sec"] = align_sec
    transcript.word_aligner = aligner.model.id
    transcript.alignment_score_method = ALIGNMENT_SCORE_METHOD
    return report


def decode_samples_faster_whisper(
    get_model: Callable[[], Any],
    samples: np.ndarray,
    *,
    language: str | None,
    initial_prompt: str | None,
    vad_filter: bool,
    vad_parameters: Mapping[str, Any] | None,
) -> str:
    """Decode 16 kHz mono samples with faster-whisper, retrying with a loop penalty if needed."""

    def decode(**extra: object) -> tuple[str, bool]:
        raise_if_cancel_requested(current_cancel_check(), TRANSCRIBE_CANCELLED)
        if vad_parameters is not None:
            extra["vad_parameters"] = dict(vad_parameters)
        segments, _ = get_model().transcribe(
            samples.astype(np.float32, copy=False),
            language=normalize_language(language),
            initial_prompt=initial_prompt,
            vad_filter=vad_filter,
            condition_on_previous_text=False,
            temperature=0.0,
            max_new_tokens=_PROBE_MAX_NEW_TOKENS,
            **extra,
        )
        heard = list(segments)
        raise_if_cancel_requested(current_cancel_check(), TRANSCRIBE_CANCELLED)
        looped = any(s.compression_ratio > _PROBE_LOOP_RATIO for s in heard)
        return " ".join(s.text.strip() for s in heard).strip(), looped

    text, looped = decode()
    if looped:
        text, _ = decode(repetition_penalty=_PROBE_REPETITION_PENALTY)
    return text


def decode_samples_whisper_cpp(
    model_size: str,
    samples: np.ndarray,
    *,
    language: str | None,
    initial_prompt: str | None,
) -> str:
    """Decode 16 kHz mono samples through a temporary WAV with whisper.cpp."""
    from podcast_mcp.engines.whisper_cpp import (
        engine_model_name,
        transcribe_file_whisper_cpp,
        write_wav_16k_mono,
    )

    raise_if_cancel_requested(current_cancel_check(), TRANSCRIBE_CANCELLED)
    with tempfile.TemporaryDirectory(prefix="whisper-cpp-samples-") as tmp:
        wav = Path(tmp) / "samples.wav"
        write_wav_16k_mono([samples.astype(np.float32, copy=False)], wav)
        heard = transcribe_file_whisper_cpp(
            wav,
            language=language,
            initial_prompt=initial_prompt,
            model=engine_model_name(model_size),
        )
    raise_if_cancel_requested(current_cancel_check(), TRANSCRIBE_CANCELLED)
    return " ".join(w.text for w in heard.words).strip()


def decode_file_whisper_cpp(
    model_size: str,
    audio_path: Path,
    language: str | None,
    *,
    initial_prompt: str | None,
    max_word_sec: float,
    progress_label: str | None,
    progress_task_id: str,
) -> tuple[Transcript, LoopReport | None]:
    """Decode an audio file with whisper.cpp and guard against ASR loops."""
    from podcast_mcp.engines.ffmpeg import FFmpegEngine
    from podcast_mcp.engines.whisper_cpp import (
        WHISPER_SAMPLE_RATE,
        engine_model_name,
        transcribe_file_whisper_cpp,
        write_wav_16k_mono,
    )

    label = progress_label or audio_path.name
    with (
        resolve_progress_task(progress_task_id, f"Transcribing {label}", total=None),
        tempfile.TemporaryDirectory(prefix="whisper-cpp-audio-") as tmp,
    ):
        raise_if_cancel_requested(current_cancel_check(), TRANSCRIBE_CANCELLED)
        wav = Path(tmp) / "audio.wav"
        write_wav_16k_mono(
            FFmpegEngine().stream_mono_f32(audio_path, sample_rate=WHISPER_SAMPLE_RATE), wav
        )
        raise_if_cancel_requested(current_cancel_check(), TRANSCRIBE_CANCELLED)
        transcript = transcribe_file_whisper_cpp(
            wav,
            language=language,
            initial_prompt=initial_prompt,
            max_word_sec=max_word_sec,
            model=engine_model_name(model_size),
        )
        raise_if_cancel_requested(current_cancel_check(), TRANSCRIBE_CANCELLED)
    transcript.asr_language = normalize_language(language)
    return transcript, guard_transcript(transcript)


def decode_file_faster_whisper(
    model: Any,
    options: AsrOptions,
    audio_path: Path,
    language: str | None,
    *,
    initial_prompt: str | None,
    progress_label: str | None,
    progress_task_id: str,
) -> tuple[Transcript, LoopReport | None]:
    """Decode an audio file with faster-whisper and guard against ASR loops."""
    kwargs: dict[str, Any] = {
        "language": normalize_language(language),
        "word_timestamps": True,
        **options.transcribe_kwargs(initial_prompt),
    }
    segments, info = model.transcribe(asr_input(audio_path), **kwargs)
    duration = info_duration(info)
    total = math.ceil(duration) if duration else None
    label = progress_label or audio_path.name
    words: list[TranscriptWord] = []
    window_ratios: list[object] = []
    with resolve_progress_task(progress_task_id, f"Transcribing {label}", total=total) as task:
        for segment in segments:
            raise_if_cancel_requested(current_cancel_check(), TRANSCRIBE_CANCELLED)
            seg_words, seg_ratios = extract_segment_words(segment)
            words.extend(seg_words)
            window_ratios.extend(seg_ratios)
            if total is not None and duration:
                done = int(min(float(segment.end), duration))
                task.advance_to(done, message=f"{label}: {done}s of {total}s", total=total)
    resolved_lang, asr_lang = resolve_transcript_languages(language, info)
    transcript = Transcript(
        track_id="",
        language=resolved_lang,
        asr_language=asr_lang,
        words=words,
    )
    return transcript, guard_transcript(transcript, window_ratios)
