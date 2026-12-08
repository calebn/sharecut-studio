from __future__ import annotations

import logging
import os
import wave
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from podcast_mcp.engines.media_probe import audio_start_sec
from podcast_mcp.engines.media_seek import MediaSeek
from podcast_mcp.engines.mono_downmix import ffmpeg_mono_mean_layout
from podcast_mcp.util.binaries import resolve_ffmpeg
from podcast_mcp.util.dsp import DIGITAL_SILENCE_RMS
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.pcm_stream import no_audio_decoded_message
from podcast_mcp.util.process import run
from podcast_mcp.util.wav import open_wav

log = logging.getLogger(__name__)


class AudioWindowUnavailableError(ValueError):
    """An analysis window decoded no (or too little) audio, e.g. it starts past EOF."""


_MAX_WAV_RATE = 192_000
_MAX_WAV_CHANNELS = 8
_MAX_WAV_WINDOW_BYTES = 16 * 1024 * 1024


# Lags within this of the peak are its main lobe, not background, when scoring the peak.
PEAK_LOBE_SEC = 0.010
# An acoustic confirm window's peak must stand this many standard deviations above its
# other lags. Measured on real speech (lab_bleed, asr_gold, #5589): at 8 s windows
# unrelated speech stays under z 6 and -20 dB bleed scores 14 to 22, while raw peaks of
# unrelated speech reach 0.14. The lab clips only fit 2 to 4 s windows, where the ranges
# overlap: bleed scored 11.2 to 18.3 and one unrelated pair of 96 reached 11.9.
ACOUSTIC_MIN_PEAK_Z = 10.0
# The wide cross-speaker search clips each track at this many robust standard deviations
# (from the median absolute sample that is not digital silence) before correlating.
# Unclipped, one click or bump that lands in both tracks carries the whole peak: unrelated
# real speech peaked at z 30 to 65 on 60 to 90 s windows
# (scripts/benchmark_cross_speaker_offsets.py, #5589).
ROBUST_CLIP_SIGMA = 2.0
# A cross-speaker lag is used only when its clipped peak stands this far above the other
# lags, with at least this much live audio (not digital silence) in both windows. Chance
# peaks grow as live audio shrinks, and faster between gated mics. With 60 to 120 s live,
# none of 1,080 unrelated pairs reached 9 (highest 8.6); with 45 s, 2 of 360 reached 9 and
# one 10.1; gated pairs with 2 to 33 s live reached 12.8
# (scripts/benchmark_cross_speaker_offsets.py, #5589).
CROSS_SPEAKER_MIN_PEAK_Z = 10.0
CROSS_SPEAKER_MIN_LIVE_SEC = 60.0
# A first window that cannot confirm a lag (a speaker who joins late, a long pause) slides
# on one window at a time, up to this many more, until the files end. Each extra window is
# another chance for an unrelated pair to clear the bar, so a later lag is used only when
# a second later window confirms the same lag within CROSS_SPEAKER_AGREE_SEC (#5589).
CROSS_SPEAKER_EXTRA_WINDOWS = 8
CROSS_SPEAKER_AGREE_SEC = 0.02


@dataclass
class AlignmentResult:
    reference: Path
    source: Path
    offset_sec: float
    correlation_peak: float
    # How far the peak stands above the other lags, in their standard deviations.
    # Chance peaks between unrelated speech reach 0.05 to 0.14 raw; this tells them apart.
    peak_z: float | None = None
    # Seconds of live audio (not digital silence) in the sparser of the two windows.
    live_sec: float | None = None
    # How far past the requested analysis start both scored windows began (a later window
    # after the first could not confirm a lag; ``cross_speaker_offsets``).
    window_shift_sec: float = 0.0


def lag_peak_z(corr: np.ndarray, peak_idx: int, center_idx: int, *, lobe: int, n: int) -> float:
    """(peak - mean) / std of the lags off the peak's lobe, within half the window.

    Lags past half the window overlap too little to be comparable background, and lags
    past the window are zero fill.
    """
    reach = max(1, n // 2)
    lo = max(0, center_idx - reach)
    hi = min(len(corr), center_idx + reach + 1)
    background = np.concatenate(
        (
            corr[lo : min(hi, max(lo, peak_idx - lobe))],
            corr[max(lo, min(hi, peak_idx + lobe + 1)) : hi],
        )
    )
    if background.size < 2:
        return 0.0
    spread = float(np.std(background))
    if spread <= 0.0:
        return 0.0
    return (float(corr[peak_idx]) - float(np.mean(background))) / spread


def _xcorr_lag_window(
    ref: np.ndarray,
    src: np.ndarray,
    max_lag_samples: int,
    *,
    phat: bool = False,
) -> tuple[np.ndarray, int]:
    """Return correlation samples covering ±max_lag and the index of lag 0.

    FFT xcorr is equivalent to ``np.correlate(..., mode="full")`` but only the
    lags inside the search bound are materialized. ``phat=True`` divides the
    cross-spectrum by its magnitude (GCC-PHAT).
    """
    n = len(ref)
    fft_n = 1 << int(np.ceil(np.log2(2 * n - 1)))
    spec = np.fft.rfft(ref, fft_n) * np.conj(np.fft.rfft(src, fft_n))
    if phat:
        mag = np.abs(spec)
        spec = spec / np.maximum(mag, 1e-12)
    circ = np.fft.irfft(spec, fft_n)
    # circ[k] is lag +k; circ[-k] is lag -k (same layout as correlate full
    # after shifting so lag 0 sits at index max_lag_samples).
    width = 2 * max_lag_samples + 1
    window = np.empty(width, dtype=np.float64)
    window[max_lag_samples] = circ[0]
    take = min(max_lag_samples, n - 1)
    if take:
        window[max_lag_samples + 1 : max_lag_samples + 1 + take] = circ[1 : 1 + take]
        window[max_lag_samples - take : max_lag_samples] = circ[-take:]
    if take < max_lag_samples:
        window[max_lag_samples + 1 + take :] = 0.0
        window[: max_lag_samples - take] = 0.0
    return window, max_lag_samples


xcorr_lag_window = _xcorr_lag_window
"""Public name for callers outside alignment (the bleed echo profile)."""

GCC_PHAT_MIN_CONFIDENCE = 0.25
_SILENCE_STD = DIGITAL_SILENCE_RMS


def gcc_phat_offset(
    ref: np.ndarray,
    sig: np.ndarray,
    sample_rate: int,
    *,
    max_lag_s: float,
) -> float:
    """Lag of ``sig`` relative to ``ref`` in seconds, clamped to ±``max_lag_s``.

    GCC-PHAT TDOA for two sensors of one wideband source. Isolated dry keepers
    (independent close-mics) are not that case. Returns 0.0 when the peak is
    not distinct so tests can treat noise as "no lag"; land uses
    ``gcc_phat_result`` / sample counts instead of this 0-on-indistinct helper.
    """
    offset, _confidence = gcc_phat_result(ref, sig, sample_rate, max_lag_s=max_lag_s)
    return 0.0 if offset is None else offset


def gcc_phat_result(
    ref: np.ndarray,
    sig: np.ndarray,
    sample_rate: int,
    *,
    max_lag_s: float,
) -> tuple[float | None, float]:
    """Return ``(offset_sec, confidence)`` for a shared-source TDOA peak.

    ``offset_sec`` is None when the peak is indistinct. Confidence is
    peak-to-sidelobe over ±``max_lag_s`` (default land docs: 0.25 over ±1 s at
    8 kHz). That is a weak test on uncorrelated speech; do not treat None as
    "clocks agree" on remote dry keepers.
    """
    if sample_rate <= 0 or max_lag_s <= 0:
        return None, 0.0
    n = min(len(ref), len(sig))
    if n < 8:
        return None, 0.0
    ref_w = np.asarray(ref[:n], dtype=np.float64)
    sig_w = np.asarray(sig[:n], dtype=np.float64)
    if float(np.std(ref_w)) < _SILENCE_STD or float(np.std(sig_w)) < _SILENCE_STD:
        return None, 0.0
    ref_w = ref_w - np.mean(ref_w)
    sig_w = sig_w - np.mean(sig_w)
    max_lag_samples = min(n - 1, max(1, int(max_lag_s * sample_rate)))
    corr, center = _xcorr_lag_window(ref_w, sig_w, max_lag_samples, phat=True)
    peak_idx = int(np.argmax(np.abs(corr)))
    peak = float(np.abs(corr[peak_idx]))
    if peak <= 0:
        return None, 0.0
    # Exclude samples next to the peak so a one-bin-wide PHAT spike is distinct.
    half = 2
    rest = np.concatenate(
        [np.abs(corr[: max(0, peak_idx - half)]), np.abs(corr[peak_idx + half + 1 :])]
    )
    sidelobe = float(np.max(rest)) if rest.size else 0.0
    confidence = (peak - sidelobe) / peak
    if confidence < GCC_PHAT_MIN_CONFIDENCE:
        return None, confidence
    # Same xcorr layout as estimate_offset_from_arrays: negate so a delayed
    # ``sig`` (zeros then ref) yields a positive lag.
    lag_samples = center - peak_idx
    lag_samples = max(-max_lag_samples, min(max_lag_samples, lag_samples))
    return lag_samples / float(sample_rate), confidence


def read_wav_mono_window(
    path: Path,
    *,
    start_sec: float = 0.0,
    duration_sec: float,
    out_rate: int,
    antialias: bool = False,
) -> tuple[np.ndarray, int]:
    """Read a bounded PCM window via ``wave`` (never the whole file).

    Returns ``(float64 mono samples at out_rate, PCM bytes read)``. The reader
    accepts 8-, 16-, 24-, and 32-bit integer PCM. Keepers remain 16-bit PCM.
    ``antialias`` low-passes before downsampling, for level reads (see
    :func:`read_open_wav_mono_window`).
    """
    try:
        with open_wav(path) as wf:
            return read_open_wav_mono_window(
                wf,
                start_sec=start_sec,
                duration_sec=duration_sec,
                out_rate=out_rate,
                antialias=antialias,
            )
    except (OSError, wave.Error, RuntimeError):
        # RuntimeError: a chunk before ``data`` claims more than the RIFF chunk holds.
        return np.zeros(0, dtype=np.float64), 0


def _wav_window_readable(wf: wave.Wave_read) -> bool:
    """Whether ``read_open_wav_mono_window`` reads this WAV (integer PCM, bounded rate and
    channels) rather than leaving it to ffmpeg."""
    return (
        0 < int(wf.getframerate() or 0) <= _MAX_WAV_RATE
        and int(wf.getnframes() or 0) > 0
        and 0 < int(wf.getnchannels() or 0) <= _MAX_WAV_CHANNELS
        and int(wf.getsampwidth() or 0) in (1, 2, 3, 4)
        and str(wf.getcomptype() or "NONE") == "NONE"
    )


def _readable_wav(path: Path) -> bool:
    try:
        with open_wav(path) as wf:
            return _wav_window_readable(wf)
    except (OSError, wave.Error, EOFError, RuntimeError):
        return False


def _cut_off_wav(path: Path) -> bool:
    """Whether ``path`` ends before any audio: under 12 bytes (nothing decodes that), or a
    RIFF/RF64 WAVE whose chunks run out before a complete ``data`` chunk header. Read from the
    file's structure: ``wave`` raises EOFError or ``wave.Error`` depending on where it ends."""
    try:
        with path.open("rb") as fh:
            head = fh.read(12)
            if len(head) < 12:
                return True
            if head[:4] not in (b"RIFF", b"RF64") or head[8:12] != b"WAVE":
                return False
            while len(chunk := fh.read(8)) == 8:
                if chunk[:4] == b"data":
                    return False
                size = int.from_bytes(chunk[4:8], "little")
                fh.seek(size + (size & 1), 1)
            return True
    except OSError:
        return False


def read_open_wav_mono_window(
    wf: wave.Wave_read,
    *,
    start_sec: float = 0.0,
    duration_sec: float,
    out_rate: int,
    antialias: bool = False,
) -> tuple[np.ndarray, int]:
    """Read one bounded window from an already open ``wave.Wave_read``.

    ``antialias`` low-passes to ``out_rate``'s Nyquist before downsampling, reading a
    margin of frames either side so the filter has no edge. Unfiltered, content above the
    new Nyquist folds into the band (white room tone read about 7 dB hot at 8 kHz), where
    the whole-file decode filters it (#1542). Level and speaker reads ask for it (#2034); the
    correlation reader keeps the plain resample.
    """
    start_sec = max(0.0, start_sec)
    duration_sec = max(0.0, duration_sec)
    if duration_sec <= 0 or out_rate <= 0:
        return np.zeros(0, dtype=np.float64), 0
    if not _wav_window_readable(wf):
        return np.zeros(0, dtype=np.float64), 0
    in_rate = int(wf.getframerate())
    channels = int(wf.getnchannels())
    width = int(wf.getsampwidth())
    nframes = int(wf.getnframes())
    start = min(nframes, round(start_sec * in_rate))
    count = min(nframes - start, round(duration_sec * in_rate))
    frame_bytes = channels * width
    if frame_bytes <= 0 or count <= 0:
        return np.zeros(0, dtype=np.float64), 0
    count = min(count, _MAX_WAV_WINDOW_BYTES // frame_bytes)
    if count <= 0:
        return np.zeros(0, dtype=np.float64), 0
    filtered = antialias and in_rate > out_rate
    margin = _antialias_margin(in_rate, out_rate) if filtered else 0
    lead = min(margin, start)
    tail = min(margin, nframes - start - count)
    try:
        wf.setpos(start - lead)
        raw = wf.readframes(lead + count + tail)
    except RuntimeError:
        # ``wave`` raises RuntimeError seeking past the RIFF chunk: a header that claims more
        # audio than the file holds (cut-off copy, unfinished 0xFFFFFFFF size). The window
        # starts past the real end.
        return np.zeros(0, dtype=np.float64), 0
    bytes_read = len(raw)
    from podcast_mcp.util.wav_pcm import decode_integer_pcm_mono

    samples = decode_integer_pcm_mono(raw, width=width, channels=channels)
    if filtered and samples.size:
        core = slice(lead, samples.size - tail)
        # Digital silence stays exactly silent: the filter would carry a neighbour's
        # sound a hair into the window.
        samples = (
            _lowpass(samples, in_rate, out_rate, margin)[core]
            if samples[core].any()
            else np.zeros_like(samples[core])
        )
    if in_rate != out_rate and samples.size:
        n_out = max(1, round(samples.size * out_rate / in_rate))
        x = np.linspace(0.0, 1.0, samples.size, endpoint=False)
        xi = np.linspace(0.0, 1.0, n_out, endpoint=False)
        samples = np.interp(xi, x, samples)
    return samples, bytes_read


_ANTIALIAS_CUTOFF = 0.97
_ANTIALIAS_LOBES = 8


def _antialias_margin(in_rate: int, out_rate: int) -> int:
    """Input frames the anti-alias filter reaches either side of a sample."""
    return int(np.ceil(_ANTIALIAS_LOBES * in_rate / out_rate))


def _lowpass(samples: np.ndarray, in_rate: int, out_rate: int, margin: int) -> np.ndarray:
    """``samples`` low-passed to ``out_rate``'s Nyquist (a Blackman-windowed sinc)."""
    cutoff = _ANTIALIAS_CUTOFF * 0.5 * out_rate / in_rate
    offsets = np.arange(-margin, margin + 1)
    kernel = 2 * cutoff * np.sinc(2 * cutoff * offsets) * np.blackman(offsets.size)
    kernel /= kernel.sum()
    if samples.size * kernel.size < 20_000_000:
        return np.convolve(samples, kernel)[margin : margin + samples.size]
    size = 1 << int(np.ceil(np.log2(samples.size + kernel.size)))
    full = np.fft.irfft(np.fft.rfft(samples, size) * np.fft.rfft(kernel, size), size)
    return full[margin : margin + samples.size]


class MonoWindowReader:
    """``read_wav_mono_window`` for many windows of one file through one open handle.

    The handle opens on the first window and is reused while ``os.stat(path)`` still
    reports the identity (device, inode, size, mtime) it had when opened; otherwise, and
    after any error, the next window opens the file again, as a per-window open would.
    Use as a context manager so the handle never outlives the caller; a reader is for one
    thread. On Windows an open handle blocks replacing or deleting the file, so the file
    stays locked for the whole ``with`` block (at most one handle per reader), where a
    per-window open locked it only during each read.

    A rewrite in place keeps the inode, so the held handle reads the new bytes; only a
    header change that leaves size and mtime identical (a restored mtime) can
    leave the cached frame count stale. The change time is not part of the identity because
    on Windows it is the creation time.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._stack: ExitStack | None = None
        self._wf: wave.Wave_read | None = None
        self._key: tuple[int, int, int, int] | None = None

    def __enter__(self) -> MonoWindowReader:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        stack, self._stack, self._wf, self._key = self._stack, None, None, None
        if stack is not None:
            stack.close()

    def read(
        self,
        *,
        start_sec: float = 0.0,
        duration_sec: float,
        out_rate: int,
        antialias: bool = False,
    ) -> tuple[np.ndarray, int]:
        """``read_wav_mono_window(self.path, ...)``, reusing the open handle."""
        try:
            st = os.stat(self.path)
            key = file_stamp(st).revision
            if self._wf is None or key != self._key:
                self.close()
                with ExitStack() as stack:
                    wf = stack.enter_context(open_wav(self.path))
                    self._stack = stack.pop_all()
                self._wf, self._key = wf, key
            return read_open_wav_mono_window(
                self._wf,
                start_sec=start_sec,
                duration_sec=duration_sec,
                out_rate=out_rate,
                antialias=antialias,
            )
        except (OSError, wave.Error):
            self.close()
            return np.zeros(0, dtype=np.float64), 0
        except BaseException:
            self.close()
            raise


def load_mono_window(
    path: Path,
    *,
    start_sec: float = 0.0,
    duration_sec: float = 60.0,
    sample_rate: int = 8000,
    ffmpeg: str | None = None,
    antialias: bool = False,
    reader: MonoWindowReader | None = None,
) -> np.ndarray:
    """Decode a short mono PCM window for correlation (audio only, no DAW metadata).

    8-, 16-, 24-, and 32-bit integer WAV uses ``read_wav_mono_window``; other
    containers decode through ffmpeg with a ``MediaSeek``. ``reader`` (a
    ``MonoWindowReader`` for ``path``) reads the window from its open handle; a reader
    built for another path raises ``TypeError``.
    """
    if reader is not None and reader.path != path:
        raise TypeError(f"reader is for {reader.path}, not {path}")
    try:
        if reader is not None:
            samples, _n = reader.read(
                start_sec=start_sec,
                duration_sec=duration_sec,
                out_rate=sample_rate,
                antialias=antialias,
            )
        else:
            samples, _n = read_wav_mono_window(
                path,
                start_sec=start_sec,
                duration_sec=duration_sec,
                out_rate=sample_rate,
                antialias=antialias,
            )
    except (OSError, ValueError):
        samples = np.zeros(0, dtype=np.float64)
    if samples.size:
        return np.asarray(samples, dtype=np.float32)
    seek = MediaSeek.at(max(0.0, start_sec), lead_sec=audio_start_sec(path))
    cmd = [
        ffmpeg or resolve_ffmpeg(),
        "-v",
        "error",
        *seek.input_args(),
        "-i",
        str(path),
        "-map",
        "0:a:0",
        *seek.output_args(max(0.1, duration_sec)),
        *ffmpeg_mono_mean_layout(path),
        "-ar",
        str(sample_rate),
        "-f",
        "f32le",
        "pipe:1",
    ]
    r = run(cmd, capture_output=True, check=True)
    samples = np.frombuffer(r.stdout, dtype=np.float32)
    if samples.size == 0:
        raise AudioWindowUnavailableError(no_audio_decoded_message(path))
    return samples


def load_whole_mono_window(
    path: Path,
    *,
    start_sec: float,
    duration_sec: float,
    sample_rate: int = 8000,
    ffmpeg: str | None = None,
) -> np.ndarray:
    """``load_mono_window`` for the whole duration. One WAV read stops at 16 MiB of PCM
    (29 s of 96 kHz 24-bit stereo), so a WAV is read in further windows until the duration
    or the file runs out; the file's end stops the reads, also where the header claims more
    audio than the file holds. A WAV that ends before the window, or an empty or cut-off one,
    raises ``AudioWindowUnavailableError`` without falling back to ffmpeg. Other containers
    decode the whole window in one ffmpeg run."""
    want = round(duration_sec * sample_rate)
    parts: list[np.ndarray] = []
    got = 0
    while got < want:
        try:
            part, _n = read_wav_mono_window(
                path,
                start_sec=start_sec + got / sample_rate,
                duration_sec=(want - got) / sample_rate,
                out_rate=sample_rate,
            )
        except (OSError, ValueError, EOFError):  # EOFError: empty, or a cut-off header
            part = np.zeros(0, dtype=np.float64)
        if part.size == 0:
            break
        parts.append(np.asarray(part, dtype=np.float32))
        got += part.size
    if not parts:
        if want > 0 and _readable_wav(path):
            # A WAV that ends before the window starts: a short recording, not a decode job.
            raise AudioWindowUnavailableError(f"{path.name} ends before the analysis window")
        if want > 0 and _cut_off_wav(path):
            # No audio to decode; the extract's probe reports the file.
            raise AudioWindowUnavailableError(f"{path.name} is cut off before its audio")
        return load_mono_window(
            path,
            start_sec=start_sec,
            duration_sec=duration_sec,
            sample_rate=sample_rate,
            ffmpeg=ffmpeg,
        )
    return np.concatenate(parts)[:want]


# Live audio is counted per frame this long: a frame is live when most of its samples are
# not exactly zero. Per sample, the zero crossings and quiet room tone of integer PCM would
# read a 60 s window as under 60 s live; per frame, only a gate's digital silence counts out.
_LIVE_FRAME_SEC = 0.010


def live_audio_sec(x: np.ndarray, sample_rate: int) -> float:
    """Seconds of ``x`` that are live audio, not digital silence (see ``_LIVE_FRAME_SEC``)."""
    frame = max(1, round(_LIVE_FRAME_SEC * sample_rate))
    nonzero = x != 0
    full = nonzero.size // frame * frame
    counts = nonzero[:full].reshape(-1, frame).sum(axis=1)
    live = int(np.count_nonzero(2 * counts > frame)) * frame
    tail = nonzero[full:]
    if tail.size and 2 * int(tail.sum()) > tail.size:
        live += tail.size
    return live / sample_rate


def _standardize(x: np.ndarray, clip_sigma: float | None) -> np.ndarray:
    """Zero mean, unit spread; with ``clip_sigma``, samples past that many robust standard
    deviations are clipped first, so a lone transient cannot outweigh the speech around it.

    The robust deviation is the median absolute sample over 0.6745, taken over the samples
    that are not digital silence: a gated mic is mostly exact zeros, and their median would
    clip its speech down to a sign."""
    silent = x == 0
    x = x - np.mean(x)
    if clip_sigma is not None:
        live = np.abs(x[~silent])
        robust = float(np.median(live)) / 0.6745 if live.size else 0.0
        if robust > 0.0:
            x = np.clip(x, -clip_sigma * robust, clip_sigma * robust)
            x = x - np.mean(x)
    return x / (float(np.std(x)) or 1.0)


def estimate_offset_from_arrays(
    ref: np.ndarray,
    src: np.ndarray,
    *,
    max_lag_sec: float,
    sample_rate: int,
    reference: Path,
    source: Path,
    clip_sigma: float | None = None,
) -> AlignmentResult:
    n = min(len(ref), len(src))
    if n < sample_rate:
        raise AudioWindowUnavailableError("analysis window too short for correlation")
    live_sec = min(live_audio_sec(ref[:n], sample_rate), live_audio_sec(src[:n], sample_rate))
    ref = _standardize(ref[:n], clip_sigma)
    src = _standardize(src[:n], clip_sigma)

    max_lag_samples = int(max_lag_sec * sample_rate)
    corr_window, center_idx = _xcorr_lag_window(ref, src, max_lag_samples)
    peak_idx = int(np.argmax(corr_window))
    lag_samples = peak_idx - center_idx
    offset_sec = -lag_samples / sample_rate
    peak = float(corr_window[peak_idx]) / n
    peak_z = lag_peak_z(
        corr_window,
        peak_idx,
        center_idx,
        lobe=max(1, round(PEAK_LOBE_SEC * sample_rate)),
        n=n,
    )

    return AlignmentResult(
        reference=reference,
        source=source,
        offset_sec=offset_sec,
        correlation_peak=peak,
        peak_z=peak_z,
        live_sec=live_sec,
    )


def estimate_offset_sec(
    reference: Path,
    source: Path,
    *,
    max_lag_sec: float = 180.0,
    analysis_start_sec: float = 60.0,
    reference_start_sec: float | None = None,
    source_start_sec: float | None = None,
    analysis_duration_sec: float = 90.0,
    sample_rate: int = 8000,
    ffmpeg: str | None = None,
    clip_sigma: float | None = None,
) -> AlignmentResult:
    """
    Estimate how many seconds to delay ``source`` so it aligns with ``reference``.

    Positive offset means ``source`` content starts later than ``reference``; apply that delay
    to ``source`` when mixing (FFmpeg ``adelay``). ``clip_sigma`` clips both windows before
    correlating (``_standardize``).
    """
    ref_start = reference_start_sec if reference_start_sec is not None else analysis_start_sec
    src_start = source_start_sec if source_start_sec is not None else analysis_start_sec
    ref = load_whole_mono_window(
        reference,
        start_sec=ref_start,
        duration_sec=analysis_duration_sec,
        sample_rate=sample_rate,
        ffmpeg=ffmpeg,
    )
    src = load_whole_mono_window(
        source,
        start_sec=src_start,
        duration_sec=analysis_duration_sec,
        sample_rate=sample_rate,
        ffmpeg=ffmpeg,
    )
    return estimate_offset_from_arrays(
        ref,
        src,
        max_lag_sec=max_lag_sec,
        sample_rate=sample_rate,
        reference=reference,
        source=source,
        clip_sigma=clip_sigma,
    )


def cross_speaker_confirmed(result: AlignmentResult) -> bool:
    """Whether a cross-speaker lag stands far enough above its other lags, over enough live
    audio, to be used."""
    z, live = result.peak_z, result.live_sec
    if z is None or live is None or live < CROSS_SPEAKER_MIN_LIVE_SEC:
        return False
    return z >= CROSS_SPEAKER_MIN_PEAK_Z  # NaN fails the comparison


def cross_speaker_offsets(
    speaker_paths: list[tuple[str, list[Path]]],
    *,
    analysis_start_sec: float,
    analysis_duration_sec: float = 90.0,
    max_lag_sec: float = 180.0,
    session_starts_in_file: dict[str, float] | None = None,
) -> dict[str, AlignmentResult]:
    """
    Align each speaker's first source file to the first listed speaker's reference
    (callers order the list so the session reference speaker comes first).

    Returns per-speaker AlignmentResult; subtract offset_sec from extract when trimming.
    A lag that ``cross_speaker_confirmed`` rejects comes back as offset 0 with its scores.
    """
    if not speaker_paths:
        return {}
    ref_name, ref_paths = speaker_paths[0]
    if not ref_paths:
        return {}
    reference = ref_paths[0]
    starts = session_starts_in_file or {}
    ref_file_start = starts.get(ref_name, 0.0) + analysis_start_sec
    out: dict[str, AlignmentResult] = {
        ref_name: AlignmentResult(
            reference=reference,
            source=reference,
            offset_sec=0.0,
            correlation_peak=1.0,
        )
    }
    for name, paths in speaker_paths[1:]:
        if not paths:
            continue
        result = _cross_speaker_offset(
            reference,
            paths[0],
            ref_start=ref_file_start,
            src_start=starts.get(name, 0.0) + analysis_start_sec,
            duration_sec=analysis_duration_sec,
            max_lag_sec=max_lag_sec,
            name=name,
        )
        if cross_speaker_confirmed(result):
            out[name] = result
        else:
            out[name] = AlignmentResult(
                reference=reference,
                source=paths[0],
                offset_sec=0.0,
                correlation_peak=result.correlation_peak,
                peak_z=result.peak_z,
                live_sec=result.live_sec,
                window_shift_sec=result.window_shift_sec,
            )
    return out


def _cross_speaker_offset(
    reference: Path,
    source: Path,
    *,
    ref_start: float,
    src_start: float,
    duration_sec: float,
    max_lag_sec: float,
    name: str,
) -> AlignmentResult:
    """``pick_cross_speaker_window`` over windows of the two files."""

    def window(k: int) -> AlignmentResult | None:
        try:
            result = estimate_offset_sec(
                reference,
                source,
                reference_start_sec=ref_start + k * duration_sec,
                source_start_sec=src_start + k * duration_sec,
                analysis_duration_sec=duration_sec,
                max_lag_sec=max_lag_sec,
                clip_sigma=ROBUST_CLIP_SIGMA,
            )
        except AudioWindowUnavailableError as exc:
            # Analysis window past EOF (short recording): no usable correlation.
            log.info("cross-speaker correlation window %d skipped for %s: %s", k, name, exc)
            return None
        return replace(result, window_shift_sec=k * duration_sec)

    return pick_cross_speaker_window(
        window, reference=reference, source=source, duration_sec=duration_sec
    )


def pick_cross_speaker_window(
    window: Callable[[int], AlignmentResult | None],
    *,
    reference: Path,
    source: Path,
    duration_sec: float,
) -> AlignmentResult:
    """The cross-speaker window rule over ``window(k)``, the lag of the k-th window (None past
    the end): the first window when it confirms, else a lag two later windows confirm alike
    (the stronger of the two), else the first window's scores. The benchmark scores this."""
    first = window(0) or AlignmentResult(
        reference=reference, source=source, offset_sec=0.0, correlation_peak=0.0
    )
    if cross_speaker_confirmed(first) or duration_sec < CROSS_SPEAKER_MIN_LIVE_SEC:
        return first  # a window shorter than the live-audio bar can never confirm
    confirmed: list[AlignmentResult] = []
    for k in range(1, CROSS_SPEAKER_EXTRA_WINDOWS + 1):
        later = window(k)
        if later is None:
            break
        if not cross_speaker_confirmed(later):
            continue
        for earlier in confirmed:
            if abs(earlier.offset_sec - later.offset_sec) <= CROSS_SPEAKER_AGREE_SEC:
                return max(earlier, later, key=lambda r: r.peak_z or 0.0)
        confirmed.append(later)
    return first
