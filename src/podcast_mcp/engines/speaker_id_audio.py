"""Source-clock audio resolution, bounded WAV reading, and voiced chunking for speaker ID."""

from __future__ import annotations

import wave
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import numpy as np

from podcast_mcp.engines.align import (
    _MAX_WAV_CHANNELS,
    _MAX_WAV_RATE,
    read_open_wav_mono_window,
)
from podcast_mcp.models import EpisodeProject, TranscriptWord
from podcast_mcp.util.tracks import recording_audio_path
from podcast_mcp.util.wav import open_wav

# Shortest span worth embedding: below it the pinned networks cannot pad the input.
MIN_EMBED_SEC = 0.05
# Target minimum voiced chunk length for ECAPA enrollment (avoids isolated-word embeddings).
ENROLL_CHUNK_MIN_SEC = 1.5


def resolve_source_audio(
    project: EpisodeProject,
    track_id: str,
    source_id: str | None = None,
) -> tuple[Path | None, str | None]:
    """Resolve raw source-clock media for ``(track_id, source_id)``.

    Speaker-ID word and window timestamps live on the recording's source clock, so
    enrollment and scoring must always read raw source media rather than timeline-clock
    rendered stems (which carry alignment shifts, cuts, FX, and transcript-gate mutes).
    """
    try:
        path = recording_audio_path(project, track_id, source_id, from_project=True)
    except (KeyError, ValueError, OSError):
        return None, None
    if path.is_file():
        return path, "raw"
    return None, None


class _WavWindowReader:
    """One bounded PCM reader per serial track operation."""

    def __init__(self, stack: ExitStack, wf: wave.Wave_read) -> None:
        self._stack = stack
        self._wf = wf

    @classmethod
    def open(cls, path: Path) -> _WavWindowReader | None:
        stack = ExitStack()
        try:
            fh = stack.enter_context(path.open("rb"))
            wf = stack.enter_context(open_wav(fh))
            if (
                wf.getframerate() <= 0
                or wf.getnframes() <= 0
                or wf.getframerate() > _MAX_WAV_RATE
                or wf.getnchannels() > _MAX_WAV_CHANNELS
                or wf.getsampwidth() not in (1, 2, 4)
                or wf.getcomptype() != "NONE"
            ):
                stack.close()
                return None
            return cls(stack, wf)
        except (OSError, wave.Error):
            stack.close()
            return None

    def close(self) -> None:
        self._stack.close()

    def window(self, start_sec: float, duration_sec: float, out_rate: int) -> np.ndarray:
        samples, _bytes_read = read_open_wav_mono_window(
            self._wf,
            start_sec=start_sec,
            duration_sec=duration_sec,
            out_rate=out_rate,
            antialias=True,
        )
        return np.asarray(samples, dtype=np.float32)


def select_enrollment_windows(
    words: Sequence[TranscriptWord],
    *,
    min_confidence: float,
    min_word_sec: float = MIN_EMBED_SEC,
) -> list[tuple[float, float]]:
    """Select clean audible non-suppressed word spans for speaker enrollment."""
    windows: list[tuple[float, float]] = []
    for w in words:
        if w.suppressed or w.ignored:
            continue
        if w.audibility_status not in (None, "audible"):
            continue
        conf = w.confidence if w.confidence is not None else 1.0
        if conf < min_confidence:
            continue
        if w.end - w.start < min_word_sec:
            continue
        windows.append((w.start, w.end))
    return windows


def plan_enrollment_chunks(
    windows: Sequence[tuple[float, float]],
    max_total_sec: float,
    *,
    min_chunk_sec: float = ENROLL_CHUNK_MIN_SEC,
    min_span_sec: float = MIN_EMBED_SEC,
) -> list[list[tuple[float, float]]]:
    """Group clean word spans into ``>= min_chunk_sec`` voiced chunks up to ``max_total_sec``.

    Any trailing spans shorter than ``min_chunk_sec`` are merged into the preceding chunk
    so every chunk reaches ``min_chunk_sec`` whenever at least ``min_chunk_sec`` of clean
    speech is available. When total available speech is shorter than ``min_chunk_sec``,
    all selected spans form one combined chunk so short fixtures still enroll.
    """
    selected: list[tuple[float, float]] = []
    total = 0.0
    for start, end in windows:
        remaining = max_total_sec - total
        if remaining < min_span_sec:
            break
        dur = min(end - start, remaining)
        if dur < min_span_sec:
            continue
        selected.append((start, dur))
        total += dur

    if not selected:
        return []

    chunks: list[list[tuple[float, float]]] = []
    current: list[tuple[float, float]] = []
    cur_dur = 0.0
    for start, dur in selected:
        current.append((start, dur))
        cur_dur += dur
        if cur_dur + 1e-9 >= min_chunk_sec:
            chunks.append(current)
            current = []
            cur_dur = 0.0

    if current:
        if chunks:
            chunks[-1].extend(current)
        else:
            chunks.append(current)
    return chunks


def decode_window_bounds(
    start_sec: float,
    end_sec: float,
    min_window_sec: float,
) -> tuple[float, float]:
    """Return ``(decode_start, decode_dur)`` center-padded to at least ``min_window_sec``."""
    span = max(0.0, end_sec - start_sec)
    if span >= min_window_sec:
        return start_sec, span
    center = (start_sec + end_sec) / 2.0
    return max(0.0, center - min_window_sec / 2.0), min_window_sec


def collect_enrollment_chunks(
    chunks: Sequence[Sequence[tuple[float, float]]],
    *,
    sample_rate: int,
    read_span: Callable[[float, float], np.ndarray],
    min_chunk_samples: int | None = None,
) -> list[tuple[np.ndarray, float]]:
    """Decode and concatenate each planned chunk's spans into one contiguous PCM buffer."""
    min_samples = (
        min_chunk_samples if min_chunk_samples is not None else int(MIN_EMBED_SEC * sample_rate)
    )
    collected: list[tuple[np.ndarray, float]] = []
    for chunk in chunks:
        parts: list[np.ndarray] = []
        chunk_dur = 0.0
        for start, dur in chunk:
            samples = np.asarray(read_span(start, dur), dtype=np.float32)
            if samples.size:
                parts.append(samples)
                chunk_dur += dur
        if not parts:
            continue
        merged = parts[0] if len(parts) == 1 else np.concatenate(parts)
        if merged.size < min_samples:
            continue
        collected.append((merged, chunk_dur))
    return collected


def attribution_word_update(
    w: TranscriptWord,
    *,
    track_id: str,
    best_track_id: str | None,
    match_score: float,
    role: str,
    auto_suppress: bool,
) -> dict[str, Any] | None:
    """Compute ``TranscriptWord`` update fields for ``run_speaker_attribution``, or None to skip.

    Confirms ``bleed`` words (suppressing when ``auto_suppress`` is set, respecting locks) and
    restores false-positive reconciled ``bleed`` words when embeddings confirm ``role == "own"``.
    """
    if w.ignored:
        return None
    if role == "bleed":
        return {
            "speaker_match_track": best_track_id,
            "speaker_match_score": round(match_score, 4),
            "suppressed": w.resolve_auto_suppression(auto_suppress or w.suppressed),
        }
    if role == "own" and w.audibility_status == "bleed":
        new_suppressed = w.resolve_auto_suppression(False)
        update: dict[str, Any] = {
            "speaker_match_track": track_id,
            "speaker_match_score": round(match_score, 4),
            "suppressed": new_suppressed,
        }
        if not w.audibility_locked:
            update["audibility_status"] = "audible"
            update["dominant_track"] = None
        return update
    return None
