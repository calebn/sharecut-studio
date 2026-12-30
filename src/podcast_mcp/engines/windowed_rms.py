"""A track's 8 kHz samples over a stretch of the timeline, read as the whole track is (#2357).

An approve check reads a few seconds around its cut, but the whole-track build behind
``TrackRmsCache`` evaluates and resamples the entire track. :class:`WindowedTrackRmsCache` holds
only a stretch of that track and answers a read inside the stretch with the samples the
whole-track cache holds, bit for bit. A read outside it raises :class:`WindowMiss`, never an
empty or partial answer, so a consumer that needs more than the stretch falls back to the
whole-track build instead of judging a hole.

The cache reports the level profile it was given (a batch's base profile, see
``cut_proof.BatchBase``); a profile measured from the stretch would not be the track's.
"""

from __future__ import annotations

import math
import threading
import wave
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from podcast_mcp.engines.audio_eval import Piece
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.level_profile import LevelProfile
from podcast_mcp.engines.mono_downmix import channel_mean_pan_filter
from podcast_mcp.engines.pcm_cache import TrackRmsCache
from podcast_mcp.engines.ungated_audio import (
    ffmpeg_build_id,
    resampler_grid,
    resampler_locality,
)
from podcast_mcp.util.batch_scope import scoped_by_file
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.parallel import run_parallel
from podcast_mcp.util.process import SubprocessError
from podcast_mcp.util.wav import open_wav
from podcast_mcp.util.wav_pcm import decode_integer_pcm_mono

_NO_SAMPLES = np.empty(0, dtype=np.float32)
_RESAMPLED_TOTAL_CACHE: BoundedCache[
    tuple[int, int, int, tuple[int, int], tuple[object, ...]], int
] = BoundedCache(512)


@dataclass(frozen=True)
class TimelineWindow:
    """The stretch of the timeline a check reads, and the profile each track reports (#2357)."""

    start_sec: float
    end_sec: float
    profiles: Mapping[str, LevelProfile]


class WindowMiss(RuntimeError):
    """A read needed samples the windowed cache does not hold.

    Not an ``OSError`` or ``ValueError``: the checks that tolerate an unreadable file must not
    take a miss for one. It is a ``RuntimeError``, and no handler between a cache read and
    ``cut_source_remove._observe`` catches that (the approve path was read for it in review of
    #2357; ``cut_safety`` catches ``Exception`` only around speaker identification, which reads
    no timeline cache). A new ``except RuntimeError`` or ``except Exception`` around a cache read
    there would turn a miss into an answer.
    """


class WindowedTrackRmsCache(TrackRmsCache):
    """``window`` samples from ``first_index`` of a ``total_size``-sample track at ``sample_rate``.

    ``window`` and ``_index_range`` follow ``TrackRmsCache`` for the index arithmetic, so a read
    that lands inside the held stretch returns the slice the whole-track cache returns, and a
    read past the end of the track returns what it returns there. Anything that wants the
    whole array (``samples``, ``speech_profile``) raises ``WindowMiss``.
    """

    def __init__(
        self,
        window: np.ndarray,
        *,
        first_index: int,
        total_size: int,
        sample_rate: int,
        profile: LevelProfile,
    ) -> None:
        super().__init__(samples=_NO_SAMPLES, sample_rate=sample_rate, recording_profile=profile)
        self.held = window.view()
        self.held.flags.writeable = False
        self.first_index = first_index
        self.total_size = total_size

    @property
    def samples(self) -> np.ndarray:
        raise WindowMiss("the whole track was asked of a windowed cache")

    @samples.setter
    def samples(self, value: np.ndarray) -> None:
        """The dataclass constructor assigns the field; this cache keeps ``held`` instead."""

    def __repr__(self) -> str:
        return (
            f"WindowedTrackRmsCache({self.coverage[0]}..{self.coverage[1]} "
            f"of {self.total_size} at {self.sample_rate} Hz)"
        )

    def __eq__(self, other: object) -> bool:
        return self is other

    __hash__ = object.__hash__

    @property
    def coverage(self) -> tuple[int, int]:
        return self.first_index, self.first_index + self.held.size

    @property
    def speech_profile(self) -> LevelProfile:
        raise WindowMiss("the speech profile needs the whole track")

    def with_profile(self, profile: LevelProfile) -> TrackRmsCache:
        if profile is self.profile:
            return self
        return WindowedTrackRmsCache(
            self.held,
            first_index=self.first_index,
            total_size=self.total_size,
            sample_rate=self.sample_rate,
            profile=profile,
        )

    def _index_range(self, t_start: float, t_end: float) -> tuple[int, int] | None:
        lo = max(0.0, t_start - self.timeline_offset_sec)
        hi = max(0.0, t_end - self.timeline_offset_sec)
        i0 = round(lo * self.sample_rate)
        i1 = i0 + round((hi - lo) * self.sample_rate)
        if i1 <= i0 or i0 >= self.total_size:
            return None
        return i0, min(i1, self.total_size)

    def window(self, t_start: float, t_end: float) -> np.ndarray:
        rng = self._index_range(t_start, t_end)
        if rng is None:
            return np.empty(0, dtype=self.held.dtype)
        first, last = self.coverage
        if rng[0] < first or rng[1] > last:
            raise WindowMiss(
                f"samples {rng[0]}..{rng[1]} lie outside the window {first}..{last} "
                f"of a {self.total_size}-sample track"
            )
        return self.held[rng[0] - first : rng[1] - first]


def resampled_window(
    piece: Piece, from_rate: int, rate: int, first: int, last: int
) -> tuple[np.ndarray, int, int] | None:
    """Samples ``[first, last)`` of ``piece`` converted to ``rate`` as the whole conversion gives.

    Returns ``(samples, first, total)``: the samples, the index of the first one (``first``
    kept inside the track), and the length of the whole conversion. The range is clipped
    to the track. ``None`` when the conversion is not local on this ffmpeg build
    (``resampler_locality``), so the caller keeps the whole-track build.

    The conversion restarts ``warm_up`` input samples before the first wanted output and
    feeds ``guard`` samples past the last one, both calibrated by ``resampler_locality``; the
    restart is on a whole resampling period, counted from the start of the track, because a
    restart on another sample changes the resampler's phase. A window that stops short of
    the end of the track learns the length of the conversion from a restart near the end.
    """
    if from_rate == rate:
        stop = min(last, piece.size)
        begin = min(first, stop)
        return piece.read(begin, stop), begin, piece.size
    found = resampler_locality(from_rate, rate)
    if found is None:
        return None
    warm_up, guard = found
    inputs, outputs = resampler_grid(from_rate, rate)
    size = piece.size

    def convert(samples: np.ndarray) -> np.ndarray:
        return FFmpegEngine.resample_streams(iter([samples]), from_rate, [rate])[rate]

    # A run of under a couple of hundred samples emits fewer outputs than its length implies, so
    # every run is at least a few widths long, whatever the window asks.
    shortest = 4 * (warm_up + guard)
    reachable = size // inputs * inputs
    # The period holding output ``first`` starts at this input sample; the period ending at output
    # ``last`` (rounded up) ends at ``last_input``, and ``guard`` is fed past it.
    first_input = max(first, 0) // outputs * inputs
    begin = max(0, min(first_input, reachable) - warm_up)
    begin = min(begin, max(0, (size - shortest) // inputs * inputs))
    last_input = -(-last // outputs) * inputs
    stop = min(size, max(last_input + guard, begin + shortest))
    tail = max(0, (size - shortest) // inputs * inputs)
    begin_out = begin // inputs * outputs
    unpatched = (
        getattr(FFmpegEngine.resample_streams, "__module__", "") == "podcast_mcp.engines.ffmpeg"
    )
    cache_key = (from_rate, rate, size, found, ffmpeg_build_id())
    cached_total = _RESAMPLED_TOTAL_CACHE.get(cache_key) if (unpatched and stop != size) else None
    if stop == size:
        got = convert(piece.read(begin, stop))
        total = begin_out + got.size
    elif cached_total is not None:
        got = convert(piece.read(begin, stop))
        total = cached_total
    else:
        runs = [(begin, stop), (tail, size)]
        # The reads stay on this thread; only the two ffmpeg conversions run together.
        converted = run_parallel(
            [piece.read(first_sample, last_sample) for first_sample, last_sample in runs],
            convert,
            max_workers=2,
        )
        got = converted[0]
        total = tail // inputs * outputs + converted[1].size
    kept_first = min(max(first, 0), total)
    kept_last = min(last, total)
    lo = kept_first - begin_out
    if lo + max(0, kept_last - kept_first) > got.size:
        return None
    if unpatched and cached_total is None:
        _RESAMPLED_TOTAL_CACHE.put(cache_key, total)
    return got[lo : lo + max(0, kept_last - kept_first)], kept_first, total


class _TruncatedWavError(Exception):
    """A WAV read stopped short of its declared frame count."""


def _stereo_mean(raw: bytes, *, width: int, rate: int) -> np.ndarray:
    """Stereo PCM frames as mono float32, mixed as the whole read mixes them.

    The bytes go through the whole decode's own ``pan`` in ffmpeg: it rounds the mean of 16- and
    32-bit input in integers, which a float mean here would not.
    """
    return FFmpegEngine.mix_stereo_pcm(
        raw, width=width, rate=rate, mix_filter=channel_mean_pan_filter(2)
    )


class _BatchWindowBucket:
    """Thread-safe list of decoded windows for one file revision inside a batch scope."""

    __slots__ = ("entries", "lock")

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.entries: list[WindowedTrackRmsCache] = []

    def find(self, first: int, last: int) -> WindowedTrackRmsCache | None:
        with self.lock:
            for cached in self.entries:
                want_first = min(first, cached.total_size)
                want_last = max(want_first, min(last, cached.total_size))
                if (
                    cached.first_index <= want_first
                    and want_last <= cached.first_index + cached.held.size
                ):
                    return cached
        return None

    def record(self, entry: WindowedTrackRmsCache) -> None:
        with self.lock:
            self.entries.append(entry)


def _wav_piece_reader(
    wf: wave.Wave_read, *, in_rate: int, channels: int, width: int
) -> Callable[[int, int], np.ndarray]:
    def read_piece(a: int, b: int) -> np.ndarray:
        if b <= a:
            return np.empty(0, dtype=np.float32)
        try:
            wf.setpos(a)
            raw = wf.readframes(b - a)
        except RuntimeError as exc:  # The data chunk claims to outlast its RIFF chunk.
            raise _TruncatedWavError from exc
        if len(raw) != (b - a) * channels * width:
            raise _TruncatedWavError
        decoded = (
            _stereo_mean(raw, width=width, rate=in_rate)
            if channels == 2
            else decode_integer_pcm_mono(raw, width=width, channels=channels).astype(np.float32)
        )
        if decoded.size != b - a:
            raise _TruncatedWavError
        return decoded

    return read_piece


@dataclass(frozen=True)
class _WavWindowMeta:
    """Validated PCM WAV metadata and tail-frame check for windowed RMS reads."""

    in_rate: int
    nframes: int
    channels: int
    width: int
    duration_sec: float


def _wav_window_meta(resolved: Path, sample_rate: int) -> _WavWindowMeta | None:
    def make_meta() -> _WavWindowMeta | None:
        with open_wav(resolved) as wf:
            in_rate = int(wf.getframerate() or 0)
            channels = int(wf.getnchannels() or 0)
            width = int(wf.getsampwidth() or 0)
            nframes = int(wf.getnframes() or 0)
            comptype = str(wf.getcomptype() or "NONE")
            if (
                in_rate <= 0
                or nframes <= 0
                or channels not in (1, 2)
                or width not in (2, 3, 4)
                or comptype != "NONE"
            ):
                return None
            if in_rate != sample_rate and resampler_locality(in_rate, sample_rate) is None:
                return None
            try:
                wf.setpos(nframes - 1)
                if len(wf.readframes(1)) != channels * width:
                    return None
            except RuntimeError:
                return None
            return _WavWindowMeta(
                in_rate=in_rate,
                nframes=nframes,
                channels=channels,
                width=width,
                duration_sec=nframes / in_rate,
            )

    return scoped_by_file("windowed_rms_meta", resolved, sample_rate, make_meta)


def windowed_recording_rms_cache(
    path: Path,
    start_sec: float,
    end_sec: float,
    *,
    sample_rate: int,
    profile: Callable[[], LevelProfile],
    min_duration_sec: float = 0.0,
    max_window_fraction: float = 1.0,
    slack_samples: int = 4,
) -> WindowedTrackRmsCache | None:
    """Bounded PCM WAV window at ``sample_rate``, matching :meth:`TrackRmsCache.from_recording`.

    Reads only the frames needed for ``[start_sec, end_sec]`` (plus local resampler margin
    when ``in_rate != sample_rate``). Calls ``profile()`` only after confirming the WAV is
    supported and the window succeeded, so non-WAV or non-local recordings fall back to a
    full decode without computing a throwaway profile first.
    """
    if path.suffix.lower() != ".wav" or sample_rate <= 0:
        return None
    lo = max(0.0, float(start_sec))
    hi = max(lo, float(end_sec))
    cached: WindowedTrackRmsCache | None = None
    bucket: _BatchWindowBucket | None = None
    found: tuple[np.ndarray, int, int] | None = None
    try:
        resolved = path.resolve()
        meta = _wav_window_meta(resolved, sample_rate)
        if meta is None:
            return None
        if min_duration_sec > 0.0 and meta.duration_sec <= min_duration_sec:
            return None
        if max_window_fraction < 1.0 and (hi - lo) >= meta.duration_sec * max_window_fraction:
            return None
        first = max(0, math.floor(lo * sample_rate) - slack_samples)
        last = math.ceil(hi * sample_rate) + slack_samples
        bucket = scoped_by_file(
            "windowed_rms_windows",
            resolved,
            (sample_rate, meta.in_rate, meta.nframes),
            _BatchWindowBucket,
        )
        cached = bucket.find(first, last)
        if cached is None:
            with open_wav(resolved) as wf:
                read_piece = _wav_piece_reader(
                    wf, in_rate=meta.in_rate, channels=meta.channels, width=meta.width
                )
                found = resampled_window(
                    Piece(meta.nframes, read_piece), meta.in_rate, sample_rate, first, last
                )
    except (OSError, EOFError, wave.Error, SubprocessError, _TruncatedWavError):
        return None
    if cached is not None:
        return WindowedTrackRmsCache(
            cached.held,
            first_index=cached.first_index,
            total_size=cached.total_size,
            sample_rate=sample_rate,
            profile=profile(),
        )
    if found is None or found[2] == 0:
        return None
    window, kept_first, total = found
    result = WindowedTrackRmsCache(
        window,
        first_index=kept_first,
        total_size=total,
        sample_rate=sample_rate,
        profile=profile(),
    )
    bucket.record(result)
    return result
