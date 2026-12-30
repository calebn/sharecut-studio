"""A long recording's samples read a slice at a time, for a check that needs only a few (#6503).

Rating one join reads about a tenth of a second beside it and two dozen short stretches for the
track's natural baseline. Decoding the whole recording for that cost most of an assistant's first
cut on a long episode. :class:`RecordingSlices` answers a slice with the samples the whole decode
holds and decodes the whole recording once if it cannot. The slices of a mono or stereo recording
are bit for bit the same (``windowed_rms``).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

import numpy as np

from podcast_mcp.edits.audio_cache import primary_track_recording
from podcast_mcp.engines.decode_memo import decode_held
from podcast_mcp.engines.level_profile import SILENT
from podcast_mcp.engines.ungated_audio import held_mono_full
from podcast_mcp.engines.windowed_rms import WindowedTrackRmsCache, windowed_recording_rms_cache
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.project_state import FileRevision, file_revision

# Each slice starts FFmpeg, about 1.5 s for one join and its baseline however long the recording.
# The whole decode took as long at about 15 minutes of 48 kHz mono, and 20 s at 3 hours.
MIN_SLICED_RECORDING_SEC = 1200.0
# Read around a slice, so its neighbours at the shifted placements of one edge need no read.
_MARGIN_SEC = 0.1

_BaselineKey = tuple[str, FileRevision, object]
# A baseline is one number per recording and config. The tuple tells "no baseline" from a miss.
_BASELINES: BoundedCache[_BaselineKey, tuple[float | None]] = BoundedCache(256)
_SEED_JOIN_WINDOW: ContextVar[tuple[float, float] | None] = ContextVar(
    "seed_join_window", default=None
)


@contextmanager
def seed_join_window(span: tuple[float, float] | None) -> Iterator[None]:
    """Hint the join span so ``join_samples`` reads that window first instead of ``(0.0, 0.0)``."""
    token = _SEED_JOIN_WINDOW.set(span)
    try:
        yield
    finally:
        _SEED_JOIN_WINDOW.reset(token)


class RecordingSlices:
    """``size`` and ``[a:b]`` of the array ``full`` returns, without calling it while it can."""

    def __init__(
        self,
        path: Path,
        sample_rate: int,
        window: WindowedTrackRmsCache,
        full: Callable[[], np.ndarray],
        revision: FileRevision,
        *,
        extra_windows: tuple[WindowedTrackRmsCache, ...] = (),
    ) -> None:
        self.size = window.total_size
        self.revision = revision
        self.path = path
        self._rate = sample_rate
        self._windows = [*extra_windows, window]
        self._full = full
        self._whole: np.ndarray | None = None

    def __getitem__(self, span: slice) -> np.ndarray:
        lo, hi, step = span.indices(self.size)
        hi = max(lo, hi)
        if self._whole is None and step == 1:
            for window in self._windows:
                begin, end = window.coverage
                if begin <= lo and hi <= end:
                    return window.held[lo - begin : hi - begin]
            read = self._read(lo, hi)
            if read is not None:
                self._windows.append(read)
                return read.held[lo - read.first_index : hi - read.first_index]
        if self._whole is None:
            self._whole = self._full()
        return self._whole[span]

    def _read(self, lo: int, hi: int) -> WindowedTrackRmsCache | None:
        read = _window(
            self.path, lo / self._rate - _MARGIN_SEC, hi / self._rate + _MARGIN_SEC, self._rate
        )
        if read is None or read.total_size != self.size:
            return None
        begin, end = read.coverage
        return read if begin <= lo and hi <= end else None


Samples = np.ndarray | RecordingSlices


def _window(path: Path, lo: float, hi: float, sample_rate: int) -> WindowedTrackRmsCache | None:
    return windowed_recording_rms_cache(
        path,
        lo,
        hi,
        sample_rate=sample_rate,
        profile=lambda: SILENT,
        min_duration_sec=MIN_SLICED_RECORDING_SEC,
    )


def join_samples(
    project: EpisodeProject,
    track_id: str,
    sample_rate: int,
    full: Callable[[EpisodeProject, str, int], np.ndarray],
) -> Samples:
    """A track's recording as ``full`` decodes it: in slices from a long PCM WAV, else decoded now.

    A gate-filled recording is summed with its fill, so it is always decoded. So is one whose
    decode is already held, and one whose header claims more audio than the file has.
    """

    def decode() -> np.ndarray:
        return full(project, track_id, sample_rate)

    path, fill_path = primary_track_recording(project, track_id)
    if fill_path is not None:
        return decode()
    try:
        revision = file_revision(path)
    except OSError:
        return decode()
    if held_mono_full(path, sample_rate=sample_rate) is not None or decode_held(path, sample_rate):
        return decode()
    seed = _SEED_JOIN_WINDOW.get()
    seed_lo, seed_hi = seed if seed is not None else (0.0, 0.0)
    first = _window(path, seed_lo, seed_hi, sample_rate)
    if first is None:
        return decode()
    end = first.total_size / sample_rate
    last = _window(path, end - _MARGIN_SEC, end, sample_rate)
    if last is None or last.total_size != first.total_size:
        return decode()
    extra = (first,) if seed is not None else ()
    return RecordingSlices(path, sample_rate, last, decode, revision, extra_windows=extra)


def once_per_recording(
    samples: Samples, config: object, compute: Callable[[], float | None]
) -> float | None:
    """``compute()``, kept per file revision and ``config`` for a recording read in slices."""
    if not isinstance(samples, RecordingSlices):
        return compute()
    key = (str(samples.path), samples.revision, config)
    known = _BASELINES.get(key)
    if known is None:
        known = (compute(),)
        _BASELINES.put(key, known)
    return known[0]
