"""Split a long unity mix into spans that meet in quiet blocks, so its true peak can be
measured span by span in parallel and still equal the single-pass measurement.

FFmpeg's true-peak meter oversamples through a resampler whose first and last few dozen
output samples of a stream see zeros instead of their real neighbours. Two spans therefore
overlap on one whole quiet block: every sample is measured with its real neighbours in at
least one span, and the edge samples measured without them come from audio so far under the
ceiling that they can never set the trim.
"""

from __future__ import annotations

import wave
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from podcast_mcp.util.wav import open_wav
from podcast_mcp.util.wav_pcm import decode_integer_pcm

MIN_SPAN_SEC = 60.0
MAX_SPANS = 8
_SEARCH_SEC = 5.0
_BLOCK_SEC = 0.1
# Dense fallback cuts sit in active audio: 50 ms overlap gives FFmpeg's 4x true-peak
# resampler >2000 real neighbour samples inside the interior after a 10 ms edge taper.
_PEAK_OVERLAP_SEC = 0.05
# An oversampling interpolator's output is at most the sum of its absolute taps (well
# under 10x) times its loudest input; 24 dB under the ceiling leaves ample room for that.
_QUIET_MARGIN_DB = 24.0


@dataclass(frozen=True)
class PeakSpan:
    """Time window for parallel true-peak measurement; ``taper_*`` soften non-quiet cuts."""

    start: float
    end: float | None
    taper_in: bool = False
    taper_out: bool = False


def _wav_layout(path: Path) -> tuple[int, int] | None:
    """``(sample rate, frame count)`` of an integer PCM WAV, or None when unreadable."""
    try:
        with open_wav(path) as audio:
            return audio.getframerate(), audio.getnframes()
    except (wave.Error, OSError, EOFError):
        return None


def _track_duration_sec(
    path: Path, duration_fn: Callable[[Path], float | None] | None
) -> float | None:
    """Track duration in seconds without probing synthetic/missing files."""
    layout = _wav_layout(path)
    if layout is not None:
        rate, frames = layout
        return frames / rate if rate > 0 else None
    if not path.is_file() or duration_fn is None:
        return None
    return duration_fn(path)


def _block_envelope(
    opened: list[tuple[wave.Wave_read, int, float]], start: int, blocks: int, block: int
) -> np.ndarray:
    """Per-block upper bound on the mix's absolute level across ``opened`` tracks."""
    bound = np.zeros(blocks, dtype=np.float64)
    frames = blocks * block
    for audio, nframes, scale in opened:
        if start >= nframes:
            continue
        audio.setpos(start)
        raw = audio.readframes(frames)
        samples = decode_integer_pcm(
            raw,
            width=audio.getsampwidth(),
            channels=audio.getnchannels(),
            dtype="float32",
        )
        n_full = len(samples) // block
        if n_full:
            reshaped = samples[: n_full * block].reshape(n_full, block, -1)
            blk_max = np.maximum(-reshaped.min(axis=(1, 2)), reshaped.max(axis=(1, 2))).astype(
                np.float64
            )
            bound[:n_full] += blk_max * scale
        tail = samples[n_full * block :]
        if len(tail) and n_full < blocks:
            bound[n_full] += float(np.abs(tail).max()) * scale
    return bound


def quiet_spans(
    track_wavs: list[tuple[Path, float]], ceiling_db: float, count: int = MAX_SPANS
) -> list[tuple[float, float | None]]:
    """Up to ``count`` ``(start, end)`` spans in seconds covering the mix; ``end`` None is EOF.

    Each inner boundary is a quiet block near an even split, shared by the spans on both
    sides of it. A boundary with no quiet block within a few seconds is dropped, so a mix
    with no pauses, or inputs that aren't PCM WAVs at one rate, is one span.
    """
    layouts = [layout for path, _ in track_wavs if (layout := _wav_layout(path)) is not None]
    if not layouts or len(layouts) != len(track_wavs) or len({r for r, _ in layouts}) != 1:
        return [(0.0, None)]
    rate = layouts[0][0]
    total = max(frames for _, frames in layouts)
    count = min(count, int(total / (rate * MIN_SPAN_SEC)))
    if count <= 1:
        return [(0.0, None)]
    block = max(1, int(rate * _BLOCK_SEC))
    search = int(rate * _SEARCH_SEC) // block * block
    limit = 10 ** ((ceiling_db - _QUIET_MARGIN_DB) / 20)
    quiet: list[tuple[int, int]] = []
    with ExitStack() as stack:
        opened: list[tuple[wave.Wave_read, int, float]] = []
        for path, gain_db in track_wavs:
            try:
                audio = stack.enter_context(open_wav(path))
            except (wave.Error, OSError, EOFError):
                return [(0.0, None)]
            opened.append((audio, audio.getnframes(), 10 ** (gain_db / 20)))
        for k in range(1, count):
            # Search whole blocks inside the mix and after the previous boundary.
            lo = max(
                quiet[-1][1] if quiet else block, (total * k // count - search) // block * block
            )
            blocks = (min(total - block, lo + 2 * search) - lo) // block
            if blocks < 1:
                continue
            peaks = _block_envelope(opened, lo, blocks, block)
            best = int(peaks.argmin())
            if peaks[best] <= limit:
                quiet.append((lo + best * block, lo + (best + 1) * block))
    starts = [0, *(start for start, _ in quiet)]
    ends: list[int | None] = [*(end for _, end in quiet), None]
    return [(s / rate, None if e is None else e / rate) for s, e in zip(starts, ends, strict=True)]


def peak_spans(
    track_wavs: list[tuple[Path, float]],
    ceiling_db: float,
    *,
    count: int = MAX_SPANS,
    duration_fn: Callable[[Path], float | None] | None = None,
) -> list[PeakSpan]:
    """Parallel spans for true-peak measurement, splitting long dense spans with tapered overlaps."""
    target = max(1, count)
    base_spans = quiet_spans(track_wavs, ceiling_db, count=target)
    if target <= 1 or not track_wavs:
        return [PeakSpan(start, end) for start, end in base_spans]
    durations = [_track_duration_sec(path, duration_fn) for path, _ in track_wavs]
    if any(dur is None for dur in durations):
        return [PeakSpan(start, end) for start, end in base_spans]
    total = max(dur for dur in durations if dur is not None)
    if total < 2 * MIN_SPAN_SEC:
        return [PeakSpan(start, end) for start, end in base_spans]
    max_piece = max(2 * MIN_SPAN_SEC, (total / target) * 1.25)
    result: list[PeakSpan] = []
    for start, end in base_spans:
        span_end = total if end is None else min(total, end)
        span_dur = span_end - start
        if span_dur <= max_piece or span_dur < 2 * MIN_SPAN_SEC:
            result.append(PeakSpan(start, end))
            continue
        pieces = min(target, max(2, int(span_dur / max(MIN_SPAN_SEC, total / target))))
        step = span_dur / pieces
        for idx in range(pieces):
            sub_start = start if idx == 0 else max(start, start + idx * step - _PEAK_OVERLAP_SEC)
            is_last = idx == pieces - 1
            sub_end = (
                end if is_last else min(span_end, start + (idx + 1) * step + _PEAK_OVERLAP_SEC)
            )
            result.append(PeakSpan(sub_start, sub_end, taper_in=idx > 0, taper_out=not is_last))
    return result
