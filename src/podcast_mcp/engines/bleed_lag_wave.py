"""Waveform evidence for a lane's lag behind another recording's bleed (#5589).

Level envelopes tell a copy's lag only as sharply as the room lets them: on headsets that share
a real room the correlation is about 0.6, a second of talk says little and the room's decay
pulls the lag 10-25 ms late. The waveform under it still lines up to a sample, if weakly. So
both recordings are whitened once (:func:`whitened`: every frequency bin at one level, which
leaves the timing) and :func:`wave_fits` correlates them a second of talk at a time over the
frames the envelopes chose.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import replace

import numpy as np

from podcast_mcp.engines.bleed_lag_path import Blocks, Evidence, running_max, window_of
from podcast_mcp.engines.bleed_latency import HOP_SEC

# A bin this far over the pitch of a voice's harmonics flattens them too: 64 ms is 16 Hz.
_WHITEN_SEC = 0.064
# Bins this far under a window's median are its silence, not something to bring up.
_WHITEN_FLOOR = 1e-3
_WHITEN_WINDOWS = 4096
# Rumble and mains hum under this repeat at any lag; speech has plenty over it.
_LOWEST_HZ = 200.0
# An int8 sample at this many steps per standard deviation clips one in ten thousand.
_STEPS = 32
# Talk correlated at once: the fastest clock moves the lag 0.3 ms over it.
CHUNK_SEC = 1.0
# The most one chunk may say, so that no single second pays for a step there and back.
CHUNK_NATS = 12.0
# What a lag keeps of the score of the hop beside it. A waveform's peak is a sample wide, so a
# drift line that rounds to the wrong hop would otherwise read nothing at all.
BESIDE = 0.8


def whitened(samples: np.ndarray, *, sample_rate: int) -> np.ndarray:
    """``samples`` with every bin of every short window at one level, as int8. Zeros stay zero."""
    half = round(_WHITEN_SEC * sample_rate / 2)
    size = 2 * half
    window = np.sqrt(0.5 - 0.5 * np.cos(np.arange(size) * math.pi / half)).astype(np.float32)
    count = math.ceil(samples.size / half) + 1
    lowest = math.ceil(_LOWEST_HZ * size / sample_rate)
    out = np.zeros((count + 1) * half, dtype=np.int8)
    tail = np.zeros(half, dtype=np.float32)
    for at in range(0, count, _WHITEN_WINDOWS):
        end = min(at + _WHITEN_WINDOWS, count)
        # Window ``w`` starts half a window before sample ``w * half``.
        part = window_of(samples, (at - 1) * half, end * half, 0.0).astype(np.float32)
        views = np.lib.stride_tricks.sliding_window_view(part, size)[::half]
        spectra = np.fft.rfft(views * window)
        level = np.abs(spectra)
        floor = _WHITEN_FLOOR * np.median(level, axis=1, keepdims=True)
        spectra /= level + floor + np.finfo(np.float32).tiny
        spectra[:, :lowest] = 0
        flat = np.fft.irfft(spectra, size).astype(np.float32) * window
        first, second = flat[:, :half], flat[:, half:]
        first[1:] += second[:-1]
        first[0] += tail
        tail = second[-1].copy()
        # A flat unit spectrum has samples of 1 / sqrt(size).
        scaled = np.clip(first.ravel() * (math.sqrt(size) * _STEPS), -127, 127)
        out[at * half : end * half] = np.round(scaled).astype(np.int8)
    return out[half : half + samples.size]


def _window(wave: np.ndarray, use: np.ndarray, first: int, end: int, hop: int) -> np.ndarray:
    """Frames ``[first, end)`` of ``wave`` where ``use`` holds, zero elsewhere and outside."""
    out = window_of(wave, first * hop, end * hop, 0.0).astype(np.float32)
    return (out.reshape(-1, hop) * window_of(use, first, end, 0.0)[:, None]).ravel()


def _energy(wave: np.ndarray, hop: int) -> np.ndarray:
    return np.square(wave.reshape(-1, hop)).sum(axis=1)


def wave_fits(
    lane: np.ndarray,
    other: np.ndarray,
    blocks: Blocks,
    levels: Evidence,
    *,
    lane_open: np.ndarray,
    use: np.ndarray,
) -> Evidence:
    """``levels`` scored on the whitened waveforms instead, over the same frames and lags.

    Each second's correlation at each sample of lag, over what unrelated noise of the same
    energy gives, is a normal deviate ``z``, worth ``z^2 / 2`` nats. A hop of lag scores its best
    sample less the best that chance finds over the whole search, never under nothing.
    """
    hop = lane.size // lane_open.size
    reach, width = levels.reach, levels.fit.shape[1]
    chance = math.log(width * hop)
    most = round(CHUNK_SEC / HOP_SEC)
    fit = np.zeros_like(levels.fit)
    for b, (start, stop) in enumerate(zip(blocks.bounds, blocks.bounds[1:], strict=False)):
        if not levels.weight[b].any():
            continue
        parts = max(1, round((stop - start) / most))
        edges = np.linspace(start, stop, parts + 1).round().astype(int).tolist()
        for a, e in itertools.pairwise(edges):
            y = _window(lane, lane_open, a, e, hop)
            if not y.any():
                continue
            # From half a hop early, so that each hop of lag is read half a hop either side.
            first, end = a - levels.centre - reach, e - levels.centre + reach
            x = _window(other, use, first - 1, end + 1, hop)
            if not x.any():
                continue
            size = 1 << math.ceil(math.log2(x.size))
            c = np.fft.irfft(np.fft.rfft(x, size) * np.conj(np.fft.rfft(y, size)), size)
            c = c[hop - hop // 2 :][: width * hop].reshape(width, hop)
            # What unrelated noise as loud would give: frame by frame, and never less than with
            # the same energy spread evenly, which a few overlapping frames would fall under.
            # A hop of lag reaches half a frame into the next one either side.
            copy, voice = _energy(x, hop), _energy(y, hop)
            even = np.convolve(copy, np.ones(voice.size), "valid") * voice.sum() / voice.size
            power = np.maximum(np.correlate(copy, voice, "valid"), even) / hop
            best = np.square(np.abs(c).max(axis=1)) / np.maximum(running_max(power, 3), 1.0)
            fit[b] -= np.clip(best[::-1] / 2 - chance, 0.0, CHUNK_NATS)
    beside = np.pad(fit, ((0, 0), (1, 1)))
    beside = np.minimum(beside[:, :-2], beside[:, 2:])
    return replace(levels, fit=np.minimum(fit, BESIDE * beside))
