"""Shared block-level band-energy cache and derived room-floor views."""

from __future__ import annotations

import threading
from collections.abc import Callable

import numpy as np

from podcast_mcp.edits.room_model import LOCAL_ROOM_SEC, local_floor, smoothed
from podcast_mcp.engines.level_profile import LEVEL_FRAME_SEC
from podcast_mcp.util.dsp import (
    DIGITAL_SILENCE_DB,
    SPEECH_BAND,
    BandShape,
    frame_bands_filtered_db,
)
from podcast_mcp.util.parallel import run_parallel
from podcast_mcp.util.process import CalledProcessError


class _SharedBandStore:
    """Block-level cache for one or more bands over one reader, sharing read + RMS + FFT."""

    def __init__(
        self,
        read: Callable[[float, float], np.ndarray],
        sample_rate: int,
        bands: tuple[BandShape, ...],
        *,
        block_frames: int,
        margin_frames: int,
        total_samples: int | None = None,
    ) -> None:
        self._read = read
        self._rate = sample_rate
        self._bands = bands
        self._frame = max(1, round(sample_rate * LEVEL_FRAME_SEC))
        self._block = block_frames
        self._margin = margin_frames
        self._total_samples = total_samples
        self._blocks: dict[int, tuple[np.ndarray, ...] | None] = {}
        self._all_levels: dict[int, np.ndarray] = {}
        self._smoothed: dict[int, tuple[np.ndarray, np.ndarray]] = {}
        self._local_floors: dict[int, tuple[np.ndarray, np.ndarray | None]] = {}
        self._lock = threading.Lock()
        self._prefetch_lock = threading.Lock()

    def _make_block(self, index: int) -> tuple[np.ndarray, ...] | None:
        first = index * self._block
        lead = min(first, self._margin)
        start = (first - lead) * LEVEL_FRAME_SEC
        duration = (self._block + lead + self._margin) * LEVEL_FRAME_SEC
        try:
            samples = self._read(start, duration)
        except (OSError, ValueError, CalledProcessError):
            return None
        if not np.all(np.isfinite(samples)):
            return None
        if not samples.size:
            empty = np.empty(0, dtype=np.float32)
            return tuple(empty for _ in self._bands)
        band_levels = frame_bands_filtered_db(
            samples, self._rate, self._frame, self._bands, floor_db=DIGITAL_SILENCE_DB
        )
        return tuple(levels[lead : lead + self._block].astype(np.float32) for levels in band_levels)

    def get_band_block(self, index: int, band_index: int) -> np.ndarray | None:
        if index not in self._blocks:
            with self._lock:
                if index not in self._blocks:
                    self._blocks[index] = self._make_block(index)
        block = self._blocks[index]
        return None if block is None else block[band_index]

    def cached_all_levels(self, band_index: int) -> np.ndarray | None:
        with self._lock:
            return self._all_levels.get(band_index)

    def store_all_levels(self, band_index: int, levels: np.ndarray) -> np.ndarray:
        levels.setflags(write=False)
        with self._lock:
            return self._all_levels.setdefault(band_index, levels)

    def smoothed_and_floor(
        self, band_index: int, levels: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray | None]:
        """Return cached ``(smoothed(levels), local_floor(smooth))`` when ``levels`` matches."""
        with self._lock:
            cached_sm = self._smoothed.get(band_index)
            smooth = cached_sm[1] if cached_sm is not None and cached_sm[0] is levels else None
        if smooth is None:
            smooth = smoothed(levels)
            smooth.setflags(write=False)
            with self._lock:
                existing_sm = self._smoothed.get(band_index)
                if existing_sm is not None and existing_sm[0] is levels:
                    smooth = existing_sm[1]
                else:
                    self._smoothed[band_index] = (levels, smooth)
        width = 2 * round(LOCAL_ROOM_SEC / LEVEL_FRAME_SEC) + 1
        if smooth.size < width:
            return smooth, None
        with self._lock:
            cached_fl = self._local_floors.get(band_index)
            if cached_fl is not None and cached_fl[0] is smooth:
                return smooth, cached_fl[1]
        floor = local_floor(smooth)
        floor.setflags(write=False)
        with self._lock:
            existing_fl = self._local_floors.get(band_index)
            if existing_fl is not None and existing_fl[0] is smooth:
                return smooth, existing_fl[1]
            self._local_floors[band_index] = (smooth, floor)
            return smooth, floor

    def prefetch_all(self) -> None:
        if self._total_samples is None:
            return
        total_frames = self._total_samples // self._frame
        n_blocks = (total_frames + self._block - 1) // self._block
        if n_blocks <= 1:
            return
        with self._prefetch_lock:
            with self._lock:
                missing = [idx for idx in range(n_blocks) if idx not in self._blocks]
            if len(missing) <= 1:
                return
            computed = run_parallel(missing, self._make_block)
            with self._lock:
                for idx, block in zip(missing, computed, strict=True):
                    self._blocks.setdefault(idx, block)


class BandLevels:
    """A recording's 10 ms levels through one :class:`~podcast_mcp.util.dsp.BandShape`, filtered once.

    Pause trims read the levels of every dialogue recording, and the filter is an FFT over
    the audio, so reading each window afresh costs more than the decision it feeds. The
    levels are made a block of ``_BLOCK_SEC`` at a time, from audio read with
    ``_MARGIN_SEC`` either side so the filter's ringing at a block's edge is trimmed away,
    and kept. ``read(start, duration)`` returns the recording's mono samples at
    ``sample_rate``. Blocks are made under a lock, so concurrent candidates share them.
    """

    _BLOCK_SEC = 30.0
    _MARGIN_SEC = 1.0

    def __init__(
        self,
        read: Callable[[float, float], np.ndarray],
        sample_rate: int,
        band: BandShape = SPEECH_BAND,
        *,
        _store: _SharedBandStore | None = None,
        _band_index: int = 0,
    ) -> None:
        self.band = band
        self._block = round(self._BLOCK_SEC / LEVEL_FRAME_SEC)
        margin = round(self._MARGIN_SEC / LEVEL_FRAME_SEC)
        if _store is None:
            self._store = _SharedBandStore(
                read,
                sample_rate,
                (band,),
                block_frames=self._block,
                margin_frames=margin,
            )
            self._band_index = 0
        else:
            self._store = _store
            self._band_index = _band_index

    def _get(self, index: int) -> np.ndarray | None:
        return self._store.get_band_block(index, self._band_index)

    def all_levels(self) -> np.ndarray | None:
        """The levels of every frame of the recording, to where its audio ends.

        The length comes from the audio itself, never from a duration the media record
        may lack or get wrong. ``None`` when a block cannot be read or the recording is
        empty.
        """
        cached = self._store.cached_all_levels(self._band_index)
        if cached is not None:
            return cached
        self._store.prefetch_all()
        parts: list[np.ndarray] = []
        index = 0
        while True:
            block = self._get(index)
            if block is None:
                return None
            parts.append(block)
            if block.size < self._block:
                break
            index += 1
        levels = np.concatenate(parts).astype(np.float64)
        if not levels.size:
            return None
        return self._store.store_all_levels(self._band_index, levels)

    def smoothed_and_floor(self, levels: np.ndarray) -> tuple[np.ndarray, np.ndarray | None]:
        """Return cached ``(smoothed(levels), local_floor(smooth))`` for ``levels``."""
        return self._store.smoothed_and_floor(self._band_index, levels)
