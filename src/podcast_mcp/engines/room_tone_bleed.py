"""Whether a room tone window holds another speaker's voice, read from 10 ms level envelopes.

Bleed from a peer's microphone sits near this track's floor and passes every level check, but
its level envelope follows the peer's. ``follows`` compares the two over the same moment; see
docs/filler-cut-quality.md and ``scripts/benchmark_room_tone_bleed.py`` for what it catches.
"""

from __future__ import annotations

import math

import numpy as np

# Envelopes correlating this well as they are: a voice tens of ms late keeps its slow shape
# (onsets, pauses) though its syllables no longer line up.
BLEED_ENVELOPE_CORRELATION = 0.5
MIN_ENVELOPE_FRAMES = 8
# Less a 0.5 s running mean, a floor's slow swell (an air handler) is no longer read as a voice,
# and an unrelated voice's correlation spreads about 1.1/sqrt(frames): ``bleed_bar`` is three
# such spreads, never above 0.5 nor, for a floor with fan texture, under 0.15 (4 s and up).
DRIFT_FRAMES = 50
_DRIFT_MEAN = np.full(DRIFT_FRAMES, 1.0 / DRIFT_FRAMES)
LONG_WINDOW_BAR = 0.15


def envelope_db(audio: np.ndarray, frame: int) -> np.ndarray:
    """Level in dB of each ``frame`` samples of ``audio``."""
    count = audio.shape[0] // frame
    shaped = audio[: count * frame].reshape(count, frame)
    return 10.0 * np.log10(np.mean(shaped**2, axis=1) + 1e-12)


def bleed_bar(frames: int) -> float:
    """The bar for envelopes ``frames`` long, less their running means."""
    return min(BLEED_ENVELOPE_CORRELATION, max(LONG_WINDOW_BAR, 3.0 / math.sqrt(max(frames, 1))))


def _pearson(a: np.ndarray, b: np.ndarray) -> float:
    flat = a.size < MIN_ENVELOPE_FRAMES or np.ptp(a) == 0.0 or np.ptp(b) == 0.0
    return 0.0 if flat else float(np.corrcoef(a, b)[0, 1])


def envelope_correlations(own: np.ndarray, other: np.ndarray) -> tuple[float, float]:
    """Pearson r of the two envelopes as they are, and less their running means (the same r
    again under ``DRIFT_FRAMES``, where there is no swell to remove)."""
    count = min(own.shape[0], other.shape[0])
    a, b = own[:count], other[:count]
    if count < DRIFT_FRAMES:
        return _pearson(a, b), _pearson(a, b)
    pad = (DRIFT_FRAMES // 2, DRIFT_FRAMES // 2 - 1)
    steady = (x - np.convolve(np.pad(x, pad, mode="edge"), _DRIFT_MEAN, "valid") for x in (a, b))
    return _pearson(a, b), _pearson(*steady)


def follows(own: np.ndarray, other: np.ndarray) -> bool:
    """Whether ``own`` holds the voice whose envelope is ``other``, over the frames both have."""
    raw, steady = envelope_correlations(own, other)
    bar = bleed_bar(min(own.shape[0], other.shape[0]))
    return raw >= BLEED_ENVELOPE_CORRELATION or steady >= bar
