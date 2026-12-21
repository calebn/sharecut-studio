"""CTC forced-alignment pass over Whisper's words (#714; on by default when installed, #780).

Re-times Whisper's word boundaries with a local wav2vec2 CTC aligner
(``models.word_aligner.WORD_ALIGNER_CATALOG``). Words the aligner cannot
place keep Whisper's times — this module never invents a boundary.
``align`` streams the 16 kHz decode once, forward-only, through
``FFmpegEngine.stream_mono_f32`` + ``util.pcm_stream.SequentialWindowReader``
rather than holding the whole track in memory (#730).
"""

from __future__ import annotations

import contextlib
import json
import math
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from podcast_mcp.engines.ctc_forced_align import (
    ALIGNMENT_SCORE_METHOD,
    DEFAULT_MAX_GAP_SEC,
    DEFAULT_MAX_WINDOW_SEC,
    DEFAULT_PAD_SEC,
    SAMPLE_RATE_WAV2VEC2,
    SILENCE_MARGIN_ABOVE_DIGITAL_DB,
    CtcVocab,
    LogProbBackend,
    RetimeStats,
    log_softmax,
    normalize_waveform,
    place_spans_stream,
)
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.models import load_probe
from podcast_mcp.engines.models.word_aligner import (
    DEFAULT_WORD_ALIGNER,
    WordAlignerLoadError,
    WordAlignerMissingError,
    WordAlignerModel,
    resolve_word_aligner_dir,
    verify_word_aligner_snapshot,
    word_aligner_model,
    word_aligner_override_dir,
)
from podcast_mcp.engines.onnx_session import OnnxModel
from podcast_mcp.models.transcript import TranscriptWord
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, clamp
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.hardware import cpu_budget
from podcast_mcp.util.pcm_stream import NoAudioDecodedError, SequentialWindowReader

# The #641 measurement setting.
DEFAULT_ALIGNER_THREADS = 4
# Off until the Mac lab shows the accelerator is faster, within tolerance and affordable (#2249).
ACCELERATE_ALIGNER = False
# Reject CTC placement when mean emitting-frame posterior falls below this floor, keeping
# Whisper's timestamps and any `deferred` status intact instead of committing drifted spans.
DEFAULT_MIN_ALIGNMENT_SCORE = 0.05


class OnnxRuntimeMissingError(RuntimeError):
    """onnxruntime is not importable: an install problem, not a snapshot problem."""


class OnnxCtcBackend:
    def __init__(self, model_path: Path, *, threads: int = DEFAULT_ALIGNER_THREADS) -> None:
        try:
            import onnxruntime  # noqa: F401
        except ImportError as exc:
            raise OnnxRuntimeMissingError(
                "word alignment needs onnxruntime (a core dependency): run uv sync"
            ) from exc

        self._session = OnnxModel(model_path, accelerate=ACCELERATE_ALIGNER, threads=threads)
        self._input_name = self._session.get_inputs()[0].name

    def log_probs(self, samples: np.ndarray) -> np.ndarray:
        feed = {self._input_name: normalize_waveform(samples)[None, :].astype(np.float32)}
        return log_softmax(self._session.run(None, feed)[0][0])


@dataclass(frozen=True)
class WordAlignResult:
    spans: list[tuple[float, float] | None]
    stats: RetimeStats
    runtime_sec: float
    # One per word, None when not placed; empty = no scores (test stubs).
    scores: tuple[float | None, ...] = ()
    # Measured window RMS (dBFS) per word; empty when unavailable (cache hits / stubs).
    window_rms_db: tuple[float | None, ...] = ()


class WordAligner:
    def __init__(
        self,
        model: WordAlignerModel,
        backend: LogProbBackend,
        vocab: CtcVocab,
        *,
        local_source: dict[str, Any] | None = None,
    ) -> None:
        self.model = model
        self._backend = backend
        self._vocab = vocab
        # Set when PODCAST_MCP_WORD_ALIGNER_MODEL loaded a local dir instead of the pinned snapshot.
        self._local_source = local_source
        # Built on the first align() without engine=, then reused (one aligner per run).
        self._default_engine: FFmpegEngine | None = None
        self._default_engine_lock = threading.Lock()

    @classmethod
    def load(
        cls, model_id: str = DEFAULT_WORD_ALIGNER, *, threads: int | None = None
    ) -> WordAligner:
        model = word_aligner_model(model_id)
        model_dir = resolve_word_aligner_dir(model.id)
        onnx_path = model_dir / model.onnx_file
        local_source: dict[str, Any] | None = None
        if word_aligner_override_dir() is not None:
            stamp = file_stamp(onnx_path)
            local_source = {
                "dir": str(model_dir.resolve()),
                "onnx_size": stamp.size,
                "onnx_mtime_ns": stamp.mtime_ns,
            }
        else:
            # User-supplied override dirs are not the pinned bytes; only the pinned
            # snapshot is verified, every file (#728).
            verify_word_aligner_snapshot(model_dir, model)
        try:
            vocab = CtcVocab.from_token_map(
                json.loads((model_dir / "vocab.json").read_text(encoding="utf-8"))
            )
        except Exception as exc:
            raise WordAlignerLoadError(model.id, model_dir, exc) from exc
        try:
            backend = OnnxCtcBackend(
                onnx_path,
                threads=threads or min(DEFAULT_ALIGNER_THREADS, cpu_budget()),
            )
        except WordAlignerMissingError:
            raise
        except Exception as exc:
            if not isinstance(exc, MemoryError):
                load_probe.record(onnx_path, load_probe.error_text(exc, onnx_path))
            if isinstance(exc, OnnxRuntimeMissingError):
                raise
            # A present snapshot whose files do not parse (an override dir with a stray
            # ONNX, a torn write): name the dir and the fix instead of a raw runtime error.
            raise WordAlignerLoadError(model.id, model_dir, exc) from exc
        load_probe.record(onnx_path, None)
        return cls(model, backend, vocab, local_source=local_source)

    def supports_language(self, language: str | None) -> bool:
        return self.model.supports_language(language)

    def cache_identity(self) -> dict[str, Any]:
        identity: dict[str, Any] = {
            "model": self.model.id,
            "repo": self.model.hf_repo,
            "revision": self.model.revision,
            "onnx_file": self.model.onnx_file,
            "max_gap_sec": DEFAULT_MAX_GAP_SEC,
            "max_window_sec": DEFAULT_MAX_WINDOW_SEC,
            "pad_sec": DEFAULT_PAD_SEC,
            "score": ALIGNMENT_SCORE_METHOD,
            "min_window_rms_db": DIGITAL_SILENCE_DB + SILENCE_MARGIN_ABOVE_DIGITAL_DB,
        }
        if self._local_source is not None:
            identity["local_source"] = self._local_source
        return identity

    def align(
        self,
        audio_path: Path,
        words: Sequence[TranscriptWord],
        *,
        engine: FFmpegEngine | None = None,
    ) -> WordAlignResult:
        start = time.perf_counter()
        if engine is None:
            with self._default_engine_lock:
                if self._default_engine is None:
                    self._default_engine = FFmpegEngine()
                engine = self._default_engine
        chunks = engine.stream_mono_f32(audio_path, sample_rate=SAMPLE_RATE_WAV2VEC2)
        window_rms_out: list[float | None] = [None] * len(words)
        with contextlib.closing(SequentialWindowReader(chunks, SAMPLE_RATE_WAV2VEC2)) as reader:
            placed, stats = place_spans_stream(
                reader,
                [(w.text, w.start, w.end) for w in words],
                self._backend,
                self._vocab,
                window_rms_out=window_rms_out,
            )
            # Only a decode with no samples at all, and only once a window read drained
            # the stream (end_sec stays None if every padded window ended at sample <= 0,
            # which ASR timestamps cannot produce). Not full decode validation: a short
            # but nonzero decode (truncated media) is not an error; its windows fall
            # under MIN_WINDOW_SAMPLES and those words keep Whisper's times.
            if words and reader.end_sec == 0.0:
                raise NoAudioDecodedError(audio_path)
        spans = [None if p is None else (p.start, p.end) for p in placed]
        scores = tuple(None if p is None else p.score for p in placed)
        return WordAlignResult(
            spans, stats, time.perf_counter() - start, scores, tuple(window_rms_out)
        )


def span_is_accepted(
    span: tuple[float, float] | None,
    score: float | None = None,
    window_rms_db: float | None = None,
    *,
    min_score: float = DEFAULT_MIN_ALIGNMENT_SCORE,
) -> bool:
    """True when ``apply_word_spans`` accepts ``span`` rather than keeping Whisper's times."""
    if span is None:
        return False
    if score is not None and (not math.isfinite(score) or score < min_score):
        return False
    min_rms_db = DIGITAL_SILENCE_DB + SILENCE_MARGIN_ABOVE_DIGITAL_DB
    return not (window_rms_db is not None and window_rms_db <= min_rms_db)


def apply_word_spans(
    words: list[TranscriptWord],
    spans: Sequence[tuple[float, float] | None],
    scores: Sequence[float | None] = (),
    *,
    window_rms_db: Sequence[float | None] = (),
    min_score: float = DEFAULT_MIN_ALIGNMENT_SCORE,
) -> int:
    """Re-time accepted spans onto ``words`` in place; return the count re-timed.

    A candidate span is rejected (treated as unaligned, preserving Whisper's
    timestamps and any ``deferred`` status) when ``span is None``, when its
    posterior ``scores[i]`` is non-finite or below ``min_score``, or when its
    measured ``window_rms_db[i]`` sits at or below
    ``DIGITAL_SILENCE_DB + SILENCE_MARGIN_ABOVE_DIGITAL_DB``.

    An accepted word loses the ``deferred`` status that Whisper's stretched span
    gave it, since an ASR result only carries the status that
    ``flag_anomalous_asr_durations`` set on Whisper's span, and the backstop
    re-judges the aligned span afterwards.

    An unaligned or rejected word keeps Whisper's times clamped between its
    nearest re-timed neighbours, so ``words`` stays in time order for consumers
    that read gaps pairwise. A kept word the clamp collapses to zero length is
    flagged ``deferred`` for refine / audition.
    """
    if len(words) != len(spans):
        raise CodedValueError(
            f"words/spans length mismatch: {len(words)} != {len(spans)}", code="invalid_arguments"
        )
    if scores and len(scores) != len(words):
        raise CodedValueError(
            f"words/scores length mismatch: {len(words)} != {len(scores)}", code="invalid_arguments"
        )
    if window_rms_db and len(window_rms_db) != len(words):
        raise CodedValueError(
            f"words/window_rms_db length mismatch: {len(words)} != {len(window_rms_db)}",
            code="invalid_arguments",
        )
    effective_spans: list[tuple[float, float] | None] = [None] * len(words)
    retimed = 0
    for i, (word, span) in enumerate(zip(words, spans, strict=True)):
        score = scores[i] if scores else None
        win_rms = window_rms_db[i] if window_rms_db else None
        if not span_is_accepted(span, score, win_rms, min_score=min_score) or span is None:
            word.alignment_score = None
            continue
        word.retime(*span)
        word.alignment_score = score
        if word.audibility_status == "deferred":
            word.audibility_status = None
        effective_spans[i] = span
        retimed += 1
    _clamp_unaligned_runs(words, effective_spans)
    return retimed


def _clamp_unaligned_runs(
    words: list[TranscriptWord], spans: Sequence[tuple[float, float] | None]
) -> None:
    n = len(words)
    i = 0
    while i < n:
        if spans[i] is not None:
            i += 1
            continue
        j = i
        while j < n and spans[j] is None:
            j += 1
        # words[i:j] kept Whisper's times; words[i - 1] and words[j] (when present) were re-timed.
        lo = words[i - 1].end if i > 0 else None
        hi = words[j].start if j < n else None
        if lo is not None and hi is not None and hi < lo:
            hi = lo
        for word in words[i:j]:
            had_length = word.end > word.start
            span = (clamp(word.start, lo, hi), clamp(word.end, lo, hi))
            if span != (word.start, word.end):
                word.retime(*span)
            if had_length and word.end <= word.start and word.audibility_status is None:
                word.audibility_status = "deferred"
        i = j
