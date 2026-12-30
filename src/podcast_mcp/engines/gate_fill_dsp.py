"""DSP primitives for source-gate hole hold estimation, spectrum measurement, and noise synthesis."""

from __future__ import annotations

import hashlib
import math
from collections.abc import Iterator, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from podcast_mcp.engines.room_tone_floor import TrackFloor
from podcast_mcp.util.pcm_stream import SequentialWindowReader

# Below half a 16-bit step: a 16-bit recording rounds it to zero.
SILENT_AMPLITUDE = 2.0**-16
MIN_HOLE_SEC = 0.02
# Analysis frames of about 20 ms (a power of two), hopped by half.
FRAME_SEC = 0.02
# A hold never reaches back within EDGE_SEC of the gate opening, its own ramp.
EDGE_SEC = 0.01
# Samples within this many quantization steps of zero are a gate's rounding residue.
RESIDUE_LSB = 2.0
# A track's pauses are its room once its quiet runs add up to this.
MIN_ROOM_SEC = 1.0
# The hold is read from the median level of each BLOCK_SEC going back from the closures, up
# to MAX_HOLD_SEC; a block's median needs MIN_CLOSURES closures that reach it. A steady run
# stays within FLAT_DB of its quietest block and rises slower than MAX_RISE_DB_PER_SEC (a
# tail decays 60 dB per RT60, so in a room under 1.5 s it rises faster), over at least
# MIN_HOLD_SEC: fewer blocks give no slope to judge.
BLOCK_SEC = 0.005
MAX_HOLD_SEC = 0.5
FLAT_DB = 3.0
MAX_RISE_DB_PER_SEC = 40.0
MIN_HOLD_SEC = 0.015
MIN_CLOSURES = 8
# Frames read per window, so a long quiet run is never held whole.
READ_FRAMES = 512
# A hold's voice sits at least this far over it, further back from the closure.
SPEECH_ABOVE_NOISE_DB = 10.0
# Periodograms more than this over the median carry a word, a breath or bleed: a steady
# floor keeps nearly every frame within it.
NOISE_SPREAD_DB = 3.0
# The fill carries nothing under this: a decoder's DC offset and its drift are not room.
MIN_FILL_HZ = 20.0
LOOP_SEC = 20.0
WRITE_CHUNK = 1 << 16

Span = tuple[float, float]


@dataclass(frozen=True)
class GateHoles:
    """A media file's source-gate holes, as half-open sample ranges."""

    sample_rate: int
    channels: int
    frames: int
    # First and last+1 live sample: the silence outside them is never a hole.
    live: tuple[int, int]
    bounds: tuple[tuple[int, int], ...]
    # The smallest nonzero sample magnitude: one step of the media's quantization.
    lsb: float

    @property
    def spans(self) -> tuple[Span, ...]:
        return tuple((a / self.sample_rate, b / self.sample_rate) for a, b in self.bounds)

    @property
    def seconds(self) -> float:
        return sum(b - a for a, b in self.bounds) / self.sample_rate


@dataclass(frozen=True)
class FillLoop:
    """Mono fill audio at the track's rate, read at ``index % len`` on the media's clock."""

    samples: np.ndarray
    level_db: float
    noise_db: float | None
    # How the noise was read ("from 31.2 s of its own room"); None for a recorded bed.
    basis: str | None = None
    # The noise power spectrum (Hann periodogram bins of ``nfft`` samples at
    # ``sample_rate``): the one a comfort-noise loop was synthesised from, or a recorded
    # bed's measured one, None when the bed is shorter than one frame.
    psd: np.ndarray | None = None
    nfft: int = 0
    sample_rate: int = 0


@dataclass(frozen=True)
class _Noise:
    psd: np.ndarray
    nfft: int
    basis: str


def _frame_len(sample_rate: int) -> int:
    return 1 << round(math.log2(FRAME_SEC * sample_rate))


def _open_stretches(holes: GateHoles) -> Iterator[tuple[int, int, bool]]:
    """``(start, end, closes)`` of live audio between holes; ``closes`` when a gate shuts at ``end``."""
    start, last = holes.live
    for a, b in holes.bounds:
        yield start, a, True
        start = b
    yield start, last, holes.frames - last >= round(MIN_HOLE_SEC * holes.sample_rate)


def _reader(path: Path, holes: GateHoles) -> SequentialWindowReader:
    """Forward-only reads of the media's interleaved samples at its own rate (``_window``)."""
    from podcast_mcp.engines.ffmpeg import FFmpegEngine

    _, channels, chunks = FFmpegEngine().stream_pcm_f32(path)
    return SequentialWindowReader(chunks, holes.sample_rate * channels)


def _window(reader: SequentialWindowReader, holes: GateHoles, start: int, end: int) -> np.ndarray:
    """Samples ``[start, end)`` as ``(frames, channels)``."""
    samples, _ = reader.window_samples(start * holes.channels, end * holes.channels)
    return samples.reshape(-1, holes.channels)


def _frames(samples: np.ndarray, length: int) -> np.ndarray:
    """``(n, length, channels)`` frames hopped by half, the last ending at ``samples``' end."""
    starts = np.arange(samples.shape[0] - length, -1, -max(1, length // 2))
    return samples[starts[:, None] + np.arange(length)]


def _periodograms(frames: np.ndarray, nfft: int) -> np.ndarray:
    """Hann periodograms (``|X|^2 / sum(w^2)``) of ``(n, length, channels)`` frames, each
    channel's DC removed, zero-padded to ``nfft`` and averaged over the channels."""
    window = np.hanning(frames.shape[1])[:, None]
    ac = frames - frames.mean(axis=1, keepdims=True)
    spectra = np.abs(np.fft.rfft(ac * window, n=nfft, axis=1)) ** 2
    return spectra.mean(axis=2) / float(np.sum(window**2))


def _noise_psd(rows: list[np.ndarray]) -> np.ndarray:
    """Mean of the periodograms within ``NOISE_SPREAD_DB`` of the median."""
    table = np.vstack(rows)
    power = table.sum(axis=1)
    return table[power <= np.median(power) * 10 ** (NOISE_SPREAD_DB / 10)].mean(axis=0)


def _room_noise(path: Path, holes: GateHoles, floor: TrackFloor) -> _Noise | None:
    """The mean spectrum of the quiet runs in the track's own pauses, when they add up to
    ``MIN_ROOM_SEC``; frames of nothing but residue are skipped."""
    return _noise_over_runs(path, holes, floor.runs)


def _noise_over_runs(
    path: Path, holes: GateHoles, runs: Sequence[tuple[float, float]]
) -> _Noise | None:
    sr = holes.sample_rate
    nfft = _frame_len(sr)
    hop = nfft // 2
    residue = RESIDUE_LSB * holes.lsb
    rows: list[np.ndarray] = []
    with closing(_reader(path, holes)) as reader:
        for a, b in ((round(a * sr), round(b * sr)) for a, b in runs):
            count = 1 + (b - a - nfft) // hop if b - a >= nfft else 0
            for f0 in range(0, count, READ_FRAMES):
                f1 = min(count, f0 + READ_FRAMES)
                samples = _window(reader, holes, a + f0 * hop, a + (f1 - 1) * hop + nfft)
                if samples.shape[0] < nfft:
                    continue
                frames = _frames(samples, nfft)
                rows.extend(
                    _periodograms(frames[np.max(np.abs(frames), axis=(1, 2)) > residue], nfft)
                )
    if len(rows) * hop < MIN_ROOM_SEC * sr:
        return None
    return _Noise(_noise_psd(rows), nfft, f"from {len(rows) * hop / sr:.1f} s of its own room")


def _before_closures(path: Path, holes: GateHoles) -> Iterator[np.ndarray]:
    """The audio before each gate closure, up to ``MAX_HOLD_SEC``, ending at its last sample
    above the closed gate's residue."""
    sr = holes.sample_rate
    edge = round(EDGE_SEC * sr)
    residue = RESIDUE_LSB * holes.lsb
    with closing(_reader(path, holes)) as reader:
        for start, end, closes in _open_stretches(holes):
            a = max(start + edge, end - round(MAX_HOLD_SEC * sr))
            if not closes or a >= end:
                continue
            samples = _window(reader, holes, a, end)
            above = np.flatnonzero(np.max(np.abs(samples), axis=1) > residue)
            yield samples[: int(above[-1]) + 1] if above.size else samples[:0]


def _closure_profile(path: Path, holes: GateHoles) -> np.ndarray:
    """Median level (dBFS, each block's DC removed) of each block going back from the gate's
    closures, residue-only blocks left out; [0] ends at one. Stops at the first block fewer
    than ``MIN_CLOSURES`` closures reach."""
    block = round(BLOCK_SEC * holes.sample_rate)
    blocks = round(MAX_HOLD_SEC / BLOCK_SEC)
    residue = RESIDUE_LSB * holes.lsb
    rows: list[np.ndarray] = []
    for samples in _before_closures(path, holes):
        n = min(blocks, samples.shape[0] // block)
        tail = samples[samples.shape[0] - n * block :].reshape(n, block, samples.shape[1])[::-1]
        power = np.mean(np.var(tail, axis=1, dtype=np.float64), axis=1)
        power[np.max(np.abs(tail), axis=(1, 2), initial=0.0) <= residue] = np.nan
        rows.append(np.pad(power, (0, blocks - n), constant_values=np.nan))
    if len(rows) < MIN_CLOSURES:
        return np.zeros(0)
    table = np.vstack(rows)
    short = np.flatnonzero(np.sum(~np.isnan(table), axis=0) < MIN_CLOSURES)
    reached = int(short[0]) if short.size else blocks
    return 10.0 * np.log10(np.maximum(np.nanmedian(table[:, :reached], axis=0), 1e-30))


def _steady_run(levels: np.ndarray) -> int:
    """Blocks from ``levels[0]`` within ``FLAT_DB`` of the quietest so far, cut to the longest
    stretch of at least ``MIN_HOLD_SEC`` whose least-squares rise is at most
    ``MAX_RISE_DB_PER_SEC``; 0 when none."""
    above = np.flatnonzero(levels > np.minimum.accumulate(levels) + FLAT_DB)
    n = int(above[0]) if above.size else levels.size
    m = np.arange(2, n + 1, dtype=np.float64)
    k = np.arange(n, dtype=np.float64)
    sy, sky = np.cumsum(levels[:n])[1:], np.cumsum(k * levels[:n])[1:]
    sk, skk = m * (m - 1) / 2, (m - 1) * m * (2 * m - 1) / 6
    rate = (m * sky - sk * sy) / (m * skk - sk**2) / BLOCK_SEC
    steady = np.flatnonzero((rate <= MAX_RISE_DB_PER_SEC) & (m * BLOCK_SEC >= MIN_HOLD_SEC - 1e-9))
    return int(steady[-1]) + 2 if steady.size else 0


def _measure_hold(profile_db: np.ndarray) -> tuple[int, int]:
    """``(release, hold)`` in blocks: the longest steady run, with the voice back above it,
    and the release between it and the closure under it and no longer. ``(0, 0)`` when no
    run qualifies."""
    best = (0, 0)
    for release in range(profile_db.size):
        run = _steady_run(profile_db[release:])
        steady = profile_db[release : release + run]
        if (
            run > best[1]
            and release <= run
            and profile_db[:release].max(initial=-np.inf) < steady.min()
            and profile_db[release + run :].max(initial=-np.inf)
            >= steady.max() + SPEECH_ABOVE_NOISE_DB
        ):
            best = (release, run)
    return best


def _hold_noise(path: Path, holes: GateHoles) -> _Noise | str:
    """The mean spectrum of the gate's measured hold before each closure (frames of about
    20 ms, or one shorter frame when the hold is shorter), or why there is none."""
    profile = _closure_profile(path, holes)
    if profile.size == 0:
        return "no noise measured under its speech"
    release, hold = _measure_hold(profile)
    if not hold:
        return "its gate holds no steady floor open before closing"
    block = round(BLOCK_SEC * holes.sample_rate)
    nfft = _frame_len(holes.sample_rate)
    a, b = (release + hold) * block, release * block
    rows = [
        _periodograms(_frames(s[s.shape[0] - a : s.shape[0] - b], min(nfft, a - b)), nfft).mean(
            axis=0
        )
        for s in _before_closures(path, holes)
        if s.shape[0] >= a
    ]
    if len(rows) < MIN_CLOSURES:
        return "no noise measured under its speech"
    return _Noise(
        _noise_psd(rows), nfft, f"over {len(rows)} gate holds of {1000 * hold * BLOCK_SEC:.0f} ms"
    )


def synthesise_noise(
    psd: np.ndarray,
    nfft: int,
    sample_rate: int,
    *,
    source_rate: int | None = None,
    seed_key: str,
    length_sec: float = LOOP_SEC,
) -> np.ndarray:
    """A seamless loop of Gaussian noise with power spectrum ``psd`` (random phase, one IFFT),
    with nothing under ``MIN_FILL_HZ``. It is at least ``length_sec`` long (``LOOP_SEC`` by
    default, the loop gate fill reads).

    ``psd`` is read at ``source_rate`` (default ``sample_rate``). At another rate the same
    noise is realised: the band above the source's Nyquist is empty, and the level follows
    the band that is there, so the noise keeps its spectral density (#1734).

    The draw is seeded from ``seed_key`` and ``sample_rate``, never from the spectrum, so a
    last-bit difference in a measurement cannot change the noise (#2556).
    """
    length = 1 << math.ceil(math.log2(length_sec * sample_rate))
    seed_text = f"gate-fill:{seed_key}:{sample_rate}"
    seed = int.from_bytes(hashlib.sha256(seed_text.encode()).digest()[:8], "little")
    white = np.random.default_rng(seed).standard_normal(length)
    freqs = np.fft.rfftfreq(length, 1.0 / sample_rate)
    source = source_rate or sample_rate
    if source == sample_rate:
        shape = np.interp(freqs, np.fft.rfftfreq(nfft, 1.0 / sample_rate), psd)
    else:
        shape = np.interp(freqs, np.fft.rfftfreq(nfft, 1.0 / source), psd, right=0.0)
        shape = shape * (sample_rate / source)
    shape[freqs < MIN_FILL_HZ] = 0.0
    return np.fft.irfft(np.fft.rfft(white) * np.sqrt(shape), length).astype(np.float32)


def measure_noise_psd(samples: np.ndarray, sample_rate: int) -> tuple[np.ndarray, int] | None:
    """``(psd, nfft)`` of mono ``samples``: the mean periodogram of the frames no more than
    ``NOISE_SPREAD_DB`` above the median, or None when ``samples`` is shorter than one frame."""
    nfft = _frame_len(sample_rate)
    if samples.shape[0] < nfft:
        return None
    return _noise_psd(list(_periodograms(_frames(samples[:, None], nfft), nfft))), nfft


def _fade(length: int, fade: int) -> np.ndarray:
    """Gain over a hole: 0 at both edges, raised-cosine ramps of ``fade`` samples inside."""
    gain = np.ones(length, dtype=np.float32)
    n = min(fade, length // 2)
    if n:
        ramp = (0.5 - 0.5 * np.cos(np.pi * np.arange(n) / n)).astype(np.float32)
        gain[:n] = ramp
        gain[length - n :] = ramp[::-1]
    return gain


def _fill_chunks(holes: GateHoles, loop: np.ndarray, fade: int) -> Iterator[np.ndarray]:
    """The fill on the media's clock, ``(frames, channels)`` per chunk."""
    period = loop.size
    pending = list(holes.bounds)
    for c0 in range(0, holes.frames, WRITE_CHUNK):
        c1 = min(holes.frames, c0 + WRITE_CHUNK)
        mono = np.zeros(c1 - c0, dtype=np.float32)
        while pending and pending[0][1] <= c0:
            pending.pop(0)
        for a, b in pending:
            if a >= c1:
                break
            lo, hi = max(a, c0), min(b, c1)
            gain = _fade(b - a, fade)[lo - a : hi - a]
            mono[lo - c0 : hi - c0] = loop[np.arange(lo, hi) % period] * gain
        yield np.repeat(mono[:, None], holes.channels, axis=1)


def _fill_digest(holes: GateHoles, loop: np.ndarray, fade: int) -> str:
    h = hashlib.sha256()
    h.update(f"{holes.sample_rate}:{holes.channels}:{holes.frames}:{fade}".encode())
    h.update(np.asarray(holes.bounds, dtype="<i8").tobytes())
    h.update(np.asarray(loop, dtype="<f4").tobytes())
    return h.hexdigest()[:16]
