"""Small shared numpy DSP primitives (level, pitch-lag autocorrelation, runs).

Callers keep their own thresholds and policy; these helpers only measure, so
level floors and pitch ranges cannot silently drift between private copies.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Hashable, Iterable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Protocol

import numpy as np

# What a frame of zeros reads: the one absolute level a detector may compare with, since
# it is the same at any recording gain (docs/audio-engineering.md § Detection levels).
DIGITAL_SILENCE_DB = -200.0
# Below this linear RMS a frame is treated as digital silence.
DIGITAL_SILENCE_RMS = 10 ** (DIGITAL_SILENCE_DB / 20)


def clamp01(value: float) -> float:
    """Clamp a scalar to the unit interval."""
    return float(max(0.0, min(1.0, value)))


def clamp(value: float, lo: float | None = None, hi: float | None = None) -> float:
    """Clamp ``value`` to ``[lo, hi]``; a ``None`` bound is open and ``lo`` wins if ``hi < lo``."""
    if hi is not None:
        value = min(value, hi)
    if lo is not None:
        value = max(value, lo)
    return value


def linear_rms(samples: np.ndarray, *, epsilon: float = 0.0) -> float:
    """Linear RMS with caller-selected squared-amplitude floor."""
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(samples, dtype=np.float64)) + epsilon))


def rms_db(samples: np.ndarray, *, floor_db: float = DIGITAL_SILENCE_DB) -> float:
    """RMS level in dBFS; empty or digitally silent input returns ``floor_db``."""
    if samples.size == 0:
        return floor_db
    rms = linear_rms(samples)
    if rms < DIGITAL_SILENCE_RMS:
        return floor_db
    return 20.0 * math.log10(rms)


def db_to_amplitude(db: float) -> float:
    """Linear amplitude factor for a level in dB (0 dB -> 1.0, -6 dB -> ~0.501)."""
    return float(10.0 ** (db / 20.0))


def frame_rms_db(
    samples: np.ndarray,
    frame: int,
    hop: int,
    *,
    max_frames: int | None = None,
    floor_db: float = DIGITAL_SILENCE_DB,
) -> np.ndarray:
    """Vectorized per-frame RMS dB for overlapping ``frame``-sample windows every ``hop``."""
    if frame <= 0 or hop <= 0 or samples.size < frame:
        return np.empty(0, dtype=np.float64)
    if hop == frame:
        count = samples.size // frame
        windows = samples[: count * frame].reshape(count, frame)
        if max_frames is not None:
            windows = windows[:max_frames]
        rms = np.sqrt(np.square(windows, dtype=np.float64).sum(axis=1) / frame)
    elif frame % hop == 0:
        count = (samples.size - frame) // hop + 1
        if max_frames is not None:
            count = max(0, min(count, max_frames))
        return _step_block_rms_db(samples, frame, hop, count=count, floor_db=floor_db)
    else:
        if max_frames is not None:
            samples = samples[: max(max_frames - 1, 0) * hop + frame]
        # Square each sample once, not once per window that holds it.
        squares = np.square(samples, dtype=np.float64)
        windows = np.lib.stride_tricks.sliding_window_view(squares, frame)[::hop]
        if max_frames is not None:
            windows = windows[:max_frames]
        rms = np.sqrt(np.mean(windows, axis=1))
    out = np.full(rms.shape, floor_db, dtype=np.float64)
    loud = rms >= DIGITAL_SILENCE_RMS
    out[loud] = 20.0 * np.log10(rms[loud])
    return out


_RMS_CHUNK_FRAMES = 1 << 15


def sliding_rms_db(
    samples: np.ndarray, frame: int, hop: int, *, floor_db: float = DIGITAL_SILENCE_DB
) -> np.ndarray:
    """Per-frame RMS dB for ``frame``-sample windows every ``hop`` samples, from one running sum.

    The same frames as :func:`frame_rms_db`, but the cost is linear in ``samples`` however
    small ``hop`` is, so a window can be read every sample or every millisecond.
    """
    if frame <= 0 or hop <= 0 or samples.size < frame:
        return np.empty(0, dtype=np.float64)
    count = (samples.size - frame) // hop + 1
    if frame % hop == 0:
        return _step_block_rms_db(samples, frame, hop, count=count, floor_db=floor_db)
    out = np.empty(count, dtype=np.float64)
    for first in range(0, count, _RMS_CHUNK_FRAMES):
        last = min(count, first + _RMS_CHUNK_FRAMES)
        part = samples[first * hop : (last - 1) * hop + frame]
        running = np.cumsum(np.square(part, dtype=np.float64))
        ends = running[frame - 1 :: hop]
        power = ends.copy()
        np.subtract(ends[1:], running[hop - 1 :: hop][: ends.size - 1], out=power[1:])
        out[first:last] = _power_db(power, frame, floor_db)
    return out


def _power_db(power: np.ndarray, frame: int, floor_db: float) -> np.ndarray:
    """dB of the RMS of ``frame``-sample windows whose summed squares are ``power``."""
    rms = np.sqrt(np.maximum(power, 0.0) / frame)
    level = np.full(rms.shape, floor_db, dtype=np.float64)
    loud = rms >= DIGITAL_SILENCE_RMS
    level[loud] = 20.0 * np.log10(rms[loud])
    return level


def _step_block_rms_db(
    samples: np.ndarray, frame: int, hop: int, *, count: int, floor_db: float
) -> np.ndarray:
    """``count`` frames of ``frame`` samples every ``hop``, ``frame`` a whole multiple of ``hop``.

    Each ``hop``-sample block is squared and summed once, and a frame is the sum of the
    ``frame // hop`` blocks it holds, so the work is one pass over the samples however
    many frames hold each one. Read in chunks so a long recording's running sum stays small.
    """
    per_frame = frame // hop
    out = np.empty(count, dtype=np.float64)
    for first in range(0, count, _RMS_CHUNK_FRAMES):
        last = min(count, first + _RMS_CHUNK_FRAMES)
        n_blocks = last - first + per_frame - 1
        seg = samples[first * hop : (first + n_blocks) * hop].reshape(n_blocks, hop)
        seg = seg.astype(np.float64, copy=False)
        blocks = np.einsum("ij,ij->i", seg, seg)
        if per_frame == 2:
            power = blocks[:-1] + blocks[1:]
        else:
            running = np.zeros(n_blocks + 1)
            np.cumsum(blocks, out=running[1:])
            power = running[per_frame:] - running[:-per_frame]
        out[first:last] = _power_db(power, frame, floor_db)
    return out


class BandShape(Hashable, Protocol):
    """The gain a zero-phase band applies, and how much white noise it passes."""

    def gain(self, freqs: np.ndarray) -> np.ndarray:
        """Amplitude gain at ``freqs`` (Hz)."""
        ...

    def noise_bandwidth(self, sample_rate: int) -> float:
        """The width (Hz) of a flat band that passes as much white noise."""
        ...


@dataclass(frozen=True)
class HighPassBand:
    """A raised-cosine high-pass: stopped at ``low_stop`` Hz, passed from ``low_pass``.

    The edge is a half cosine, so a tone on the ramp reads ``(1 - cos(pi * x)) / 2`` of its
    amplitude, ``x`` the share of the ramp it is across.
    """

    low_stop: float
    low_pass: float

    def gain(self, freqs: np.ndarray) -> np.ndarray:
        rise = np.clip((freqs - self.low_stop) / (self.low_pass - self.low_stop), 0.0, 1.0)
        return (1.0 - np.cos(np.pi * rise)) / 2.0

    def noise_bandwidth(self, sample_rate: int) -> float:
        # A half-cosine ramp passes 3/8 of its width.
        return (self.low_pass - self.low_stop) * 3.0 / 8.0 + (sample_rate / 2.0 - self.low_pass)


@dataclass(frozen=True)
class GaussianBand:
    """A band whose gain is a Gaussian of frequency: ``exp(-(f - center)^2 / (2 sigma^2))``.

    A narrow band rings for as long as its edges are sharp: a raised-cosine one from 80 to
    160 Hz read as sound for 140 ms past a loud word that had stopped. A Gaussian has no
    sidelobes, its impulse response a Gaussian envelope a few ``1 / (2 pi sigma)`` seconds
    long, and the same band read 50 ms.
    """

    center: float
    sigma: float

    def gain(self, freqs: np.ndarray) -> np.ndarray:
        return np.exp(-((freqs - self.center) ** 2) / (2.0 * self.sigma**2))

    def noise_bandwidth(self, sample_rate: int) -> float:
        return self.sigma * math.sqrt(math.pi)


# The speech band: a raised-cosine high-pass, stopped at 100 Hz and passed from 160 Hz.
# Room rumble reaches past 100 Hz, and what a band passes of it is room the levels read
# (a 25-110 Hz rumble put the room 7 dB high through a band from 120 Hz, swinging, and a
# breath 12 dB over the true room stayed under the line). A breath sits at 300 Hz to
# 3.5 kHz; a voice keeps its harmonics; only a sound carried by content under 160 Hz alone
# reads lower (130 Hz by 6 dB, 120 Hz by 12).
SPEECH_BAND = HighPassBand(low_stop=100.0, low_pass=160.0)
# The low band reads what the speech band cannot: a tonal tail or a beat at 100 to 160 Hz
# (a room mode ringing after a word, two hums beating) that is audible after the render's
# 80 Hz high-pass at conversation level. A Gaussian around 120 Hz, 30 Hz wide: 2 dB down at
# 100 and 140 Hz, 8 dB at 80 and 160, 17 at 60. It only adds sounds; its room, line and
# ceiling are its own (``edits/room_model.py``).
LOW_BAND = GaussianBand(center=120.0, sigma=30.0)


@lru_cache(maxsize=512)
def next_fast_len(n: int) -> int:
    """The smallest length ``>= n`` whose only prime factors are 2, 3 and 5.

    The FFT is fast at such a length and slow at a prime one (a pause plus 10 s is any
    sample count at all), so callers pad to it.
    """
    best = 1 << max(0, n - 1).bit_length()
    five = 1
    while five < best:
        smooth = five
        while smooth < best:
            length = smooth
            while length < n:
                length *= 2
            best = min(best, length)
            smooth *= 3
        five *= 5
    return best


@lru_cache(maxsize=64)
def _band_gain_curve(size: int, sample_rate: int, band: BandShape) -> np.ndarray:
    """Cached read-only frequency-response amplitude gain for ``(size, sample_rate, band)``."""
    gain = band.gain(np.fft.rfftfreq(size, d=1.0 / sample_rate))
    gain.setflags(write=False)
    return gain


def band_filter(samples: np.ndarray, sample_rate: int, band: BandShape) -> np.ndarray:
    """``samples`` through ``band``: zero-phase, applied over the whole array.

    A noise gate's digital silence stays digital silence: the filter's ringing is not let
    into the gate's zeros.
    """
    if samples.size < 64:
        return samples
    size = next_fast_len(samples.size)
    spectrum = np.fft.rfft(samples, n=size)
    spectrum *= _band_gain_curve(size, sample_rate, band)
    filtered = np.fft.irfft(spectrum, n=size)[: samples.size]
    return np.where(samples != 0.0, filtered, 0.0).astype(samples.dtype, copy=False)


def band_filters(
    samples: np.ndarray, sample_rate: int, bands: tuple[BandShape, ...]
) -> tuple[np.ndarray, ...]:
    """:func:`band_filter` through each of ``bands``, with the forward FFT done once."""
    if samples.size < 64:
        return tuple(samples for _ in bands)
    size = next_fast_len(samples.size)
    spectrum = np.fft.rfft(samples, n=size)
    n = samples.size
    gated = np.flatnonzero(samples == 0.0) if np.count_nonzero(samples) < n else None
    out = []
    for band in bands:
        # ``irfft`` allocates, so the result is ours to zero in place.
        filtered = np.fft.irfft(spectrum * _band_gain_curve(size, sample_rate, band), n=size)[:n]
        filtered = filtered.astype(samples.dtype, copy=False)
        if gated is not None:
            filtered[gated] = 0.0
        out.append(filtered)
    return tuple(out)


def frame_bands_filtered_db(
    samples: np.ndarray,
    sample_rate: int,
    frame: int,
    bands: tuple[BandShape, ...],
    *,
    floor_db: float = DIGITAL_SILENCE_DB,
) -> tuple[np.ndarray, ...]:
    """Per-frame dB levels of ``samples`` through each band in ``bands``, sharing RMS and FFT.

    Bit-for-bit identical to calling :func:`frame_band_filtered_db` once per band, while
    computing the unfiltered frame RMS, forward FFT, and non-zero gate mask only once.
    """
    if not bands:
        return ()
    full = frame_rms_db(samples, frame, frame, floor_db=floor_db)
    if samples.size < 64 or full.size == 0:
        return tuple(full.copy() for _ in bands)
    size = next_fast_len(samples.size)
    spectrum = np.fft.rfft(samples, n=size)
    scaled = np.empty_like(spectrum)
    nonzero = samples != 0.0
    out: list[np.ndarray] = []
    for band in bands:
        np.multiply(
            spectrum, _band_gain_curve(size, sample_rate, band), out=scaled, casting="same_kind"
        )
        filtered = np.fft.irfft(scaled, n=size)[: samples.size]
        gated = np.where(nonzero, filtered, 0.0).astype(samples.dtype, copy=False)
        heard = frame_rms_db(gated, frame, frame, floor_db=floor_db)
        out.append(np.minimum(full, heard))
    return tuple(out)


def frame_band_filtered_db(
    samples: np.ndarray,
    sample_rate: int,
    frame: int,
    band: BandShape,
    *,
    floor_db: float = DIGITAL_SILENCE_DB,
) -> np.ndarray:
    """Per-frame dB level of ``samples`` through ``band``, on :func:`frame_rms_db`'s grid.

    Room rumble, desk thumps and the mains fundamental sit below the speech band and can be
    10 dB over a room tone's broadband air, hiding every breath and fade that rides on
    them. Of mains hum's harmonics, 100 Hz is removed, 120 Hz is 12 dB down and 150 Hz
    passes (0.6 dB down), so what is left of a hum shows in the levels as the room's own.
    A frame reads no louder than it does unfiltered: the filter spreads a loud
    neighbour's energy a few frames each way, and that ringing is no sound of the frame's
    own.
    """
    full = frame_rms_db(samples, frame, frame, floor_db=floor_db)
    heard = frame_rms_db(band_filter(samples, sample_rate, band), frame, frame, floor_db=floor_db)
    return np.minimum(full, heard)


def frame_level_noise_db(band: BandShape, sample_rate: int, frame_sec: float) -> float:
    """The std, in dB, of one frame's level over stationary Gaussian noise in ``band``.

    A frame of band-limited noise estimates its power from ``2 * bandwidth * frame_sec``
    independent samples, so even a perfectly steady room reads a few tenths of a dB
    apart from frame to frame (about 2 dB in the narrow low band). No room is steadier
    than this, which makes it the least spread a measured room can have.
    """
    return (10.0 / math.log(10.0)) / math.sqrt(band.noise_bandwidth(sample_rate) * frame_sec)


def frame_band_db(
    samples: np.ndarray,
    sample_rate: int,
    frame: int,
    hop: int,
    *,
    lo_hz: float,
    floor_db: float = DIGITAL_SILENCE_DB,
) -> np.ndarray:
    """Per-frame dB level of the signal's content at or above ``lo_hz``.

    Same frame grid as :func:`frame_rms_db`; a frame of full-band white noise reads
    about its RMS level plus ``10 * log10(1 - 2 * lo_hz / sample_rate)``.
    """
    if frame <= 0 or hop <= 0 or samples.size < frame:
        return np.empty(0, dtype=np.float64)
    window = np.hanning(frame)
    windows = np.lib.stride_tricks.sliding_window_view(samples, frame)[::hop] * window
    power = np.abs(np.fft.rfft(windows, axis=1)) ** 2
    band = np.fft.rfftfreq(frame, d=1.0 / sample_rate) >= lo_hz
    mean_square = 2.0 * np.sum(power[:, band], axis=1) / (frame * float(np.sum(window**2)))
    out = np.full(mean_square.shape, floor_db, dtype=np.float64)
    loud = mean_square >= DIGITAL_SILENCE_RMS**2
    out[loud] = 10.0 * np.log10(mean_square[loud])
    return out


def frame_peak_db(
    samples: np.ndarray, frame: int, hop: int, *, floor_db: float = DIGITAL_SILENCE_DB
) -> np.ndarray:
    """Per-frame sample peak in dB on the :func:`frame_rms_db` frame grid."""
    if frame <= 0 or hop <= 0 or samples.size < frame:
        return np.empty(0, dtype=np.float64)
    windows = np.lib.stride_tricks.sliding_window_view(samples, frame)[::hop]
    peak = np.abs(windows).max(axis=1).astype(np.float64)
    out = np.full(peak.shape, floor_db, dtype=np.float64)
    loud = peak >= DIGITAL_SILENCE_RMS
    out[loud] = 20.0 * np.log10(peak[loud])
    return out


_STREAM_BATCH_SAMPLES = 65536


def _flush_stream_batch(
    carry: np.ndarray,
    pending: list[np.ndarray],
    frame: int,
    hop: int,
    reducers: Sequence[Callable[[np.ndarray, int, int], np.ndarray]],
    parts: list[list[np.ndarray]],
) -> np.ndarray:
    buf = np.concatenate([carry, *pending]) if carry.size or len(pending) > 1 else pending[0]
    if buf.size < frame:
        return buf
    levels = [reduce(buf, frame, hop) for reduce in reducers]
    for part, level in zip(parts, levels, strict=True):
        if level.size:
            part.append(level)
    return buf[levels[0].size * hop :] if levels else buf


def frame_db_stream(
    chunks: Iterable[np.ndarray],
    frame: int,
    hop: int,
    reducers: Sequence[Callable[[np.ndarray, int, int], np.ndarray]],
) -> tuple[np.ndarray, ...]:
    """Per-frame reductions (:func:`frame_rms_db`, :func:`frame_peak_db`) over a chunk stream.

    Same frames and values as on the concatenated samples, holding a bounded batch plus
    fewer than ``frame`` carried samples, in one pass for every reducer. The carry-buffer
    loop has the same shape as ``engines.asr_silence.peak_envelope`` and
    ``engines.waveform_levels.spool_levels``; those reduce whole blocks or bins, not
    overlapping frames, so they stay separate. A new overlapping-frame reduction is a
    reducer here, not another loop.
    """
    if frame <= 0 or hop <= 0:
        return tuple(np.empty(0, dtype=np.float64) for _ in reducers)
    batch_target = max(frame, _STREAM_BATCH_SAMPLES)
    parts: list[list[np.ndarray]] = [[] for _ in reducers]
    carry = np.zeros(0, dtype=np.float32)
    pending: list[np.ndarray] = []
    pending_samples = 0
    for chunk in chunks:
        arr = np.asarray(chunk).reshape(-1)
        if not arr.size:
            continue
        pending.append(arr)
        pending_samples += arr.size
        if carry.size + pending_samples >= batch_target:
            carry = _flush_stream_batch(carry, pending, frame, hop, reducers, parts)
            pending.clear()
            pending_samples = 0
    if pending:
        _flush_stream_batch(carry, pending, frame, hop, reducers, parts)
    return tuple(np.concatenate(part) if part else np.empty(0, dtype=np.float64) for part in parts)


def frame_rms_db_stream(
    chunks: Iterable[np.ndarray], frame: int, hop: int, *, floor_db: float = DIGITAL_SILENCE_DB
) -> np.ndarray:
    """:func:`frame_rms_db` over a forward-only chunk stream (see :func:`frame_db_stream`)."""
    return frame_db_stream(
        chunks, frame, hop, (lambda buf, f, h: frame_rms_db(buf, f, h, floor_db=floor_db),)
    )[0]


_AUTOCORR_CHUNK = 256


def _autocorr_peaks(
    frames: np.ndarray, sample_rate: int, *, fmin: float, fmax: float, interior: bool
) -> tuple[np.ndarray, np.ndarray]:
    count, size = frames.shape
    lags = np.zeros(count, dtype=np.int64)
    peaks = np.zeros(count, dtype=np.float64)
    min_lag = max(1, int(sample_rate / fmax))
    max_lag = min(int(sample_rate / fmin), size // 2)
    if size == 0 or max_lag <= min_lag + 2:
        return lags, peaks
    nfft = next_fast_len(size + max_lag)
    for lo in range(0, count, _AUTOCORR_CHUNK):
        x = frames[lo : lo + _AUTOCORR_CHUNK].astype(np.float64)
        x -= x.mean(axis=1, keepdims=True)
        energy = np.einsum("ij,ij->i", x, x)
        spectrum = np.fft.rfft(x, nfft, axis=1)
        corr = np.fft.irfft(spectrum.real**2 + spectrum.imag**2, nfft, axis=1)[:, : max_lag + 1]
        seg = corr[:, min_lag:max_lag]
        valid = energy > 1e-12
        if interior:
            around = corr[:, min_lag - 1 : max_lag + 1]
            seg = np.where((seg > around[:, :-2]) & (seg >= around[:, 2:]), seg, -np.inf)
            valid &= np.isfinite(seg).any(axis=1)
        lag = np.argmax(seg, axis=1) + min_lag
        peak = np.take_along_axis(corr, lag[:, None], axis=1)[:, 0]
        lags[lo : lo + x.shape[0]] = np.where(valid, lag, 0)
        peaks[lo : lo + x.shape[0]] = np.where(valid, peak / np.where(valid, energy, 1.0), 0.0)
    return lags, peaks


def autocorr_peak(
    samples: np.ndarray,
    sample_rate: int,
    *,
    fmin: float,
    fmax: float,
    interior: bool = False,
) -> tuple[float, float] | None:
    """Strongest normalized autocorrelation peak over pitch lags ``[sr/fmax, sr/fmin)``.

    Returns ``(f0_hz, normalized_peak)`` where the peak is divided by the
    zero-lag energy of the mean-removed frame, or ``None`` when the frame has no
    energy or is too short to cover the lag range (lags are capped at half the
    frame so the estimate always has at least two periods of support).

    ``interior`` counts only lags where the correlation is a local maximum. Low-frequency
    noise has an autocorrelation that only falls, so its strongest value sits on the
    shortest lag and reads as a high-pitched voice; a periodic signal has a true peak.
    ``None`` when no lag is one.
    """
    lags, peaks = _autocorr_peaks(
        samples.reshape(1, -1), sample_rate, fmin=fmin, fmax=fmax, interior=interior
    )
    if lags[0] == 0:
        return None
    return float(sample_rate) / float(lags[0]), float(peaks[0])


def voicing_pitch_probes(
    samples: np.ndarray,
    sample_rate: int,
    *,
    probe_sec: float,
    hop_sec: float,
    fmin: float,
    fmax: float,
    interior: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    """``(f0_hz, normalized_peak)`` of each ``probe_sec`` frame every ``hop_sec``.

    Per frame this is :func:`autocorr_peak`; a frame it cannot score reads ``(0.0, 0.0)``.
    Input shorter than one probe is scored as a single frame; empty input yields empty arrays.
    """
    if samples.size == 0:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)
    frame = min(samples.size, max(1, round(sample_rate * probe_sec)))
    hop = max(1, round(sample_rate * hop_sec))
    frames = np.lib.stride_tricks.sliding_window_view(samples, frame)[::hop]
    lags, peaks = _autocorr_peaks(frames, sample_rate, fmin=fmin, fmax=fmax, interior=interior)
    f0 = np.divide(float(sample_rate), lags, out=np.zeros(lags.size), where=lags > 0)
    return f0, peaks


def voicing_probes(
    samples: np.ndarray,
    sample_rate: int,
    *,
    probe_sec: float,
    hop_sec: float,
    fmin: float,
    fmax: float,
    interior: bool = False,
) -> np.ndarray:
    """Normalized speech-pitch autocorrelation peak of each ``probe_sec`` frame every ``hop_sec``.

    A frame :func:`autocorr_peak` cannot score (silent, too short for the lag range, or
    with ``interior`` no true peak) scores 0.0. Input shorter than one probe is scored as
    a single frame; empty input yields an empty array.
    """
    return voicing_pitch_probes(
        samples,
        sample_rate,
        probe_sec=probe_sec,
        hop_sec=hop_sec,
        fmin=fmin,
        fmax=fmax,
        interior=interior,
    )[1]


def high_band_energy_fraction(
    samples: np.ndarray,
    sample_rate: int,
    *,
    split_hz: float,
    lo_hz: float,
    hi_hz: float,
) -> float:
    """Share of the ``[lo_hz, hi_hz]`` spectral energy that lies at or above ``split_hz``.

    One Hann-windowed spectrum over the whole input; silent or too-short input
    scores 0.0.
    """
    if samples.size < 2:
        return 0.0
    x = samples.astype(np.float64, copy=True)
    x -= np.mean(x)
    power = np.abs(np.fft.rfft(x * np.hanning(x.size))) ** 2
    freqs = np.fft.rfftfreq(x.size, d=1.0 / sample_rate)
    band = (freqs >= lo_hz) & (freqs <= hi_hz)
    total = float(np.sum(power[band]))
    if total <= 1e-20:
        return 0.0
    return float(np.sum(power[band & (freqs >= split_hz)]) / total)


def bool_runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """Half-open ``(start, end)`` index spans of contiguous ``True`` values."""
    flags = np.asarray(mask, dtype=bool)
    n = flags.size
    if n == 0 or not flags.any():
        return []
    if flags.all():
        return [(0, int(n))]
    switches = np.flatnonzero(flags[1:] != flags[:-1]) + 1
    if flags[0]:
        starts = np.concatenate(([0], switches[1::2]))
        ends = np.concatenate((switches[0::2], [n])) if flags[-1] else switches[0::2]
    else:
        starts = switches[0::2]
        ends = np.concatenate((switches[1::2], [n])) if flags[-1] else switches[1::2]
    return list(zip(starts.tolist(), ends.tolist(), strict=True))


def bridge_short_dips(mask: np.ndarray, max_dip: int) -> np.ndarray:
    """Copy of ``mask`` with interior ``False`` runs of at most ``max_dip`` filled."""
    out = np.asarray(mask, dtype=bool).copy()
    if max_dip <= 0 or not out.any() or out.all():
        return out
    for start, end in bool_runs(~out):
        if start > 0 and end < out.size and end - start <= max_dip:
            out[start:end] = True
    return out


def valley_depth_db(levels: np.ndarray, k: int) -> float:
    """How far the level climbs out of frame ``k`` on its shallower side.

    Walking out either way, the level climbs to some peak before it falls under frame
    ``k``; the shallower of the two peaks over frame ``k`` is the depth of the dip it
    bottoms. A ripple on the slope down into a deeper dip is no valley, so it gets only
    the height it climbs before the deeper dip (lab 705.98: -40 dBFS on the way down
    from the ``ss`` to the -43 dBFS dip). The first or last frame has no side to
    climb on: depth 0.
    """
    bottom = levels[k]
    depth = math.inf
    for side in (levels[k - 1 :: -1] if k > 0 else levels[:0], levels[k + 1 :]):
        under = side < bottom
        reach = int(np.argmax(under)) if under.any() else side.size
        depth = min(depth, float(side[:reach].max() - bottom) if reach else 0.0)
    return depth


def _shallower_side_climb(values: list[Any]) -> list[Any]:
    """Per frame, the climb over the frame on its left side, in one pass.

    That is the highest level strictly between the frame and the nearest earlier frame
    under it (or the start), less the frame's own level; ``0.0`` when no frame sits between.
    Levels keep their own dtype, so a float32 track subtracts in float32 as the walk did.
    """
    stack: list[tuple[Any, Any]] = []
    climb: list[Any] = []
    for value in values:
        peak = None
        while stack and stack[-1][0] >= value:
            top, between = stack.pop()
            for level in (top, between):
                if level is not None and (peak is None or level > peak):
                    peak = level
        climb.append(0.0 if peak is None else peak - value)
        stack.append((value, peak))
    return climb


def valley_depths_db(levels: np.ndarray) -> np.ndarray:
    """:func:`valley_depth_db` of every frame, in one linear pass per side."""
    values = list(levels)
    left = _shallower_side_climb(values)
    right = _shallower_side_climb(values[::-1])[::-1]
    return np.array([min(a, b) for a, b in zip(left, right, strict=True)], dtype=np.float64)


def is_valley(levels: np.ndarray, k: int, depth_db: float) -> bool:
    """Whether frame ``k`` is the bottom of a dip ``depth_db`` deep on both sides."""
    return valley_depth_db(levels, k) >= depth_db


def valley_basins(levels: np.ndarray, depth_db: float) -> np.ndarray:
    """Frames inside a valley ``depth_db`` deep: its bottom and the frames around it that
    sit in its lower half.

    A valley is the stretch between two sounds, not one frame: the frames on its flanks
    are as far from either sound as from the bottom. Half its own depth is measured
    from the dip itself, so the basin is the same at every recording level.
    """
    basin = np.zeros(levels.size, dtype=bool)
    depths = valley_depths_db(levels)
    for k in np.flatnonzero(depths >= depth_db).tolist():
        depth = float(depths[k])
        midline = levels[k] + depth / 2
        lo = hi = k
        while lo > 0 and levels[lo - 1] <= midline:
            lo -= 1
        while hi + 1 < levels.size and levels[hi + 1] <= midline:
            hi += 1
        basin[lo : hi + 1] = True
    return basin


_PERCENTILE_DTYPES = (np.dtype(np.float32), np.dtype(np.float64))


def percentile_linear(
    values: np.ndarray, q: float, *, overwrite_input: bool = False
) -> np.floating[Any]:
    """``np.percentile(values, q)`` without numpy's per-call argument handling.

    On the tiny arrays the level detectors reduce (tens of 10 ms frames) numpy spends
    nearly all of its ~40 us in validating arguments, not in the partition. For a 1-D,
    non-empty float32 or float64 ndarray and a Python ``int``/``float`` ``q`` in
    [0, 100], this returns what ``np.percentile`` returns, bit for bit and in the same
    scalar dtype: numpy's ``linear`` method (virtual index ``(n - 1) * q / 100``, the two
    bracketing ranks, then its own lerp, switching to ``b - (b - a) * (1 - t)`` once
    ``t >= 0.5``), with a Python-float weight so float32 input stays float32. That is
    numpy 2.4's ``_quantile``/``_lerp``; ``tests/test_percentile_linear_perf.py`` fuzzes
    it against ``np.percentile`` and fails if a numpy release changes either.

    Anything else (empty or multi-dimensional input, other dtypes or ndarray subclasses,
    a NaN in ``values``, ``q`` outside [0, 100], a numpy-scalar ``q``) is handed to
    ``np.percentile``. ``overwrite_input`` lets the caller's array be partitioned in
    place, as for numpy.
    """
    count = values.size
    if (
        type(values) is not np.ndarray
        or values.ndim != 1
        or count == 0
        or values.dtype not in _PERCENTILE_DTYPES
        or type(q) not in (int, float)
        or not 0 <= q <= 100
    ):
        return np.percentile(values, q, overwrite_input=overwrite_input)
    virtual = (count - 1) * (q / 100)
    if virtual >= count - 1:
        low = high = -1
        weight = virtual + 1.0
    else:
        low = math.floor(virtual)
        high = low + 1
        weight = virtual - low
    # numpy's own rank set: the same introselect run leaves ties (a -0.0 beside a 0.0) in
    # the same order, so the same one is read.
    ranks = sorted({-1, 0, low, high})
    if overwrite_input:
        ordered = values
        ordered.partition(ranks)
    else:
        ordered = np.partition(values, ranks)
    if np.isnan(ordered[-1]):
        return np.percentile(values, q, overwrite_input=overwrite_input)
    below = ordered[low]
    above = ordered[high]
    step = above - below
    if weight >= 0.5:
        return above - step * (1 - weight)
    return below + step * weight
