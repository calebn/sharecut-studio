"""Shared block-level band-energy cache and derived room-floor views."""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence

import numpy as np

from podcast_mcp.edits.room_model import (
    ANCHOR_PERCENTILE,
    BREATH_BELOW_SPEECH_DB,
    LOCAL_ROOM_SEC,
    Room,
    Sound,
    find_sounds,
    is_one_sound,
    least_spread,
    local_floor,
    local_spread,
    mode_spread,
    read_recording_room,
    read_unwatched_room,
    smoothed,
)
from podcast_mcp.edits.session_air_types import PauseAirSkip
from podcast_mcp.edits.session_speaking import frames_in
from podcast_mcp.edits.sound_window import BandStats
from podcast_mcp.engines.level_profile import LEVEL_FRAME_SEC, speech_level_db
from podcast_mcp.util.dsp import (
    DIGITAL_SILENCE_DB,
    SPEECH_BAND,
    BandShape,
    frame_bands_filtered_db,
)
from podcast_mcp.util.parallel import run_parallel
from podcast_mcp.util.process import CalledProcessError

_ACTIVE_ROOM = Room(0.0, 0.0)
_MAX_SPAN_MASK_CACHE = 16
_MAX_SOUNDS_CACHE = 64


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
        self._local_spreads: dict[
            tuple[int, float], tuple[np.ndarray, np.ndarray | None, float | None]
        ] = {}
        self._span_masks: dict[
            tuple[tuple[tuple[float, float], ...], int, float], tuple[np.ndarray, np.ndarray]
        ] = {}
        self._whole_speech: dict[int, tuple[np.ndarray, float | None]] = {}
        self._speech_stats: dict[
            tuple[int, tuple[tuple[float, float], ...], float],
            tuple[np.ndarray, float | None, float | None],
        ] = {}
        self._sounds: dict[
            tuple[int, Room, float | None, float, bool, float | None],
            tuple[np.ndarray, np.ndarray, np.ndarray | None, tuple[Sound, ...]],
        ] = {}
        self._mode_spreads: dict[tuple[int, float, float], tuple[np.ndarray, float | None]] = {}
        self._live_p5: dict[int, tuple[np.ndarray, float | None]] = {}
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

    def local_spread(
        self,
        band_index: int,
        smooth: np.ndarray,
        floor: np.ndarray | None,
        least: float,
    ) -> float | None:
        """Return cached ``local_spread(smooth, ..., least, floor=floor)`` when inputs match."""
        key = (band_index, least)
        with self._lock:
            cached = self._local_spreads.get(key)
            if cached is not None and cached[0] is smooth and cached[1] is floor:
                return cached[2]
        spread = local_spread(smooth, _ACTIVE_ROOM, least, floor=floor)
        with self._lock:
            existing = self._local_spreads.get(key)
            if existing is not None and existing[0] is smooth and existing[1] is floor:
                return existing[2]
            self._local_spreads[key] = (smooth, floor, spread)
            return spread

    def _span_word_masks(
        self, spans_key: tuple[tuple[float, float], ...], frames: int, pad_sec: float
    ) -> tuple[np.ndarray, np.ndarray]:
        key = (spans_key, frames, pad_sec)
        with self._lock:
            cached = self._span_masks.get(key)
            if cached is not None:
                return cached
        in_words = frames_in(list(spans_key), frames)
        not_padded = ~frames_in([(a - pad_sec, b + pad_sec) for a, b in spans_key], frames)
        in_words.setflags(write=False)
        not_padded.setflags(write=False)
        with self._lock:
            existing = self._span_masks.get(key)
            if existing is not None:
                return existing
            if len(self._span_masks) >= _MAX_SPAN_MASK_CACHE:
                self._span_masks.clear()
            self._span_masks[key] = (in_words, not_padded)
            return in_words, not_padded

    def word_masks_and_speech(
        self,
        band_index: int,
        levels: np.ndarray,
        spans: Sequence[tuple[float, float]],
        pad_sec: float,
    ) -> tuple[np.ndarray, np.ndarray, float | None, float | None]:
        """Return cached ``(in_words, not_padded, level_speech, sound_speech)``."""
        spans_key = spans if isinstance(spans, tuple) else tuple(spans)
        in_words, not_padded = self._span_word_masks(spans_key, levels.size, pad_sec)
        stat_key = (band_index, spans_key, pad_sec)
        with self._lock:
            cached = self._speech_stats.get(stat_key)
            if cached is not None and cached[0] is levels:
                return in_words, not_padded, cached[1], cached[2]
        level_speech = speech_level_db(levels[in_words])
        if level_speech is not None:
            sound_speech: float | None = level_speech
        else:
            with self._lock:
                whole = self._whole_speech.get(band_index)
                hit = whole is not None and whole[0] is levels
            if hit:
                assert whole is not None
                sound_speech = whole[1]
            else:
                sound_speech = speech_level_db(levels)
                with self._lock:
                    self._whole_speech[band_index] = (levels, sound_speech)
        with self._lock:
            existing = self._speech_stats.get(stat_key)
            if existing is not None and existing[0] is levels:
                return in_words, not_padded, existing[1], existing[2]
            if len(self._speech_stats) >= _MAX_SPAN_MASK_CACHE * len(self._bands):
                self._speech_stats.clear()
            self._speech_stats[stat_key] = (levels, level_speech, sound_speech)
            return in_words, not_padded, level_speech, sound_speech

    def find_sounds_cached(
        self,
        band_index: int,
        levels: np.ndarray,
        smooth: np.ndarray,
        floor: np.ndarray | None,
        room: Room,
        sound_speech: float | None,
        least: float,
        *,
        gate_on_speech: bool,
        spread: float | None,
    ) -> list[Sound]:
        """Return ``find_sounds(...)`` cached by exact array identities and room scalars."""
        key = (band_index, room, sound_speech, least, gate_on_speech, spread)
        with self._lock:
            cached = self._sounds.get(key)
            if (
                cached is not None
                and cached[0] is levels
                and cached[1] is smooth
                and cached[2] is floor
            ):
                return list(cached[3])
        live_speaks = self.speaks(band_index, smooth, sound_speech) if gate_on_speech else None
        found = tuple(
            find_sounds(
                levels,
                room,
                sound_speech,
                least,
                gate_on_speech=gate_on_speech,
                smooth=smooth,
                floor=floor,
                spread=spread,
                live_speaks=live_speaks,
            )
        )
        with self._lock:
            existing = self._sounds.get(key)
            if (
                existing is not None
                and existing[0] is levels
                and existing[1] is smooth
                and existing[2] is floor
            ):
                return list(existing[3])
            if len(self._sounds) >= _MAX_SOUNDS_CACHE:
                self._sounds.clear()
            self._sounds[key] = (levels, smooth, floor, found)
            return list(found)

    def mode_spread(
        self, band_index: int, smooth: np.ndarray, ceiling_db: float, least: float
    ) -> float | None:
        """Return cached ``room_model.mode_spread(smooth, ceiling_db, least)``."""
        key = (band_index, ceiling_db, least)
        with self._lock:
            cached = self._mode_spreads.get(key)
            if cached is not None and cached[0] is smooth:
                return cached[1]
        spread = mode_spread(smooth, ceiling_db, least)
        with self._lock:
            existing = self._mode_spreads.get(key)
            if existing is not None and existing[0] is smooth:
                return existing[1]
            if len(self._mode_spreads) >= _MAX_SOUNDS_CACHE:
                self._mode_spreads.clear()
            self._mode_spreads[key] = (smooth, spread)
            return spread

    def speaks(self, band_index: int, smooth: np.ndarray, speech_db: float | None) -> bool:
        """Return cached ``room_model.speaks(smooth[smooth > DIGITAL_SILENCE_DB], speech_db)``."""
        if speech_db is None:
            return False
        with self._lock:
            cached = self._live_p5.get(band_index)
            p5 = cached[1] if cached is not None and cached[0] is smooth else None
            hit = cached is not None and cached[0] is smooth
        if not hit:
            live = smooth[smooth > DIGITAL_SILENCE_DB]
            p5 = float(np.percentile(live, ANCHOR_PERCENTILE)) if live.size > 0 else None
            with self._lock:
                existing = self._live_p5.get(band_index)
                if existing is not None and existing[0] is smooth:
                    p5 = existing[1]
                else:
                    self._live_p5[band_index] = (smooth, p5)
        return p5 is not None and speech_db - p5 >= BREATH_BELOW_SPEECH_DB[0]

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

    def local_spread(
        self,
        smooth: np.ndarray,
        floor: np.ndarray | None,
        least: float,
        *,
        active: bool = True,
    ) -> float | None:
        """Return cached ``local_spread`` when ``active`` and ``levels``/``smooth`` match."""
        if not active:
            return None
        return self._store.local_spread(self._band_index, smooth, floor, least)

    def word_masks_and_speech(
        self,
        levels: np.ndarray,
        spans: Sequence[tuple[float, float]],
        pad_sec: float,
    ) -> tuple[np.ndarray, np.ndarray, float | None, float | None]:
        """Return cached ``(in_words, not_padded, level_speech, sound_speech)``."""
        return self._store.word_masks_and_speech(self._band_index, levels, spans, pad_sec)

    def mode_spread(self, smooth: np.ndarray, ceiling_db: float, least: float) -> float | None:
        """Return cached ``mode_spread(smooth, ceiling_db, least)`` when ``smooth`` matches."""
        return self._store.mode_spread(self._band_index, smooth, ceiling_db, least)

    def speaks(self, smooth: np.ndarray, speech_db: float | None) -> bool:
        """Return cached ``speaks`` check on live frames of ``smooth``."""
        return self._store.speaks(self._band_index, smooth, speech_db)

    def band_stats(
        self,
        levels: np.ndarray,
        spans: Sequence[tuple[float, float]],
        *,
        word_pad_sec: float,
        silent_frames: Callable[[int], np.ndarray],
        gate_on_speech: bool,
    ) -> BandStats | PauseAirSkip:
        """Build ``BandStats`` for ``levels`` using the shared band cache."""
        least = least_spread(self._store._rate, self.band)
        smooth, floor = self.smoothed_and_floor(levels)
        _in_words, not_padded, level_speech, sound_speech = self.word_masks_and_speech(
            levels, spans, word_pad_sec
        )
        if level_speech is not None:
            ceiling_db = level_speech - BREATH_BELOW_SPEECH_DB[1]
            read = read_recording_room(
                smooth,
                silent_frames(levels.size),
                not_padded,
                least,
                ceiling_db,
                mode_spread_fn=lambda: self.mode_spread(smooth, ceiling_db, least),
            )
        else:
            read = read_unwatched_room(smooth, least, sound_speech)
        if read is None:
            return PauseAirSkip.NO_ROOM
        room, _basis = read
        whole = is_one_sound(
            smooth,
            room,
            sound_speech,
            BREATH_BELOW_SPEECH_DB,
            gate_on_speech,
            live_speaks=self.speaks(smooth, sound_speech),
        )
        spread = self.local_spread(smooth, floor, least, active=room.level_db > DIGITAL_SILENCE_DB)
        return BandStats(self.band, room, level_speech, sound_speech, least, levels, spread, whole)

    def find_sounds_cached(
        self,
        stats: BandStats,
        gate_on_speech: bool,
    ) -> list[Sound]:
        """Return cached ``find_sounds(...)`` for ``stats``."""
        smooth, floor = self.smoothed_and_floor(stats.levels)
        return self._store.find_sounds_cached(
            self._band_index,
            stats.levels,
            smooth,
            floor,
            stats.room,
            stats.sound_speech,
            stats.least,
            gate_on_speech=gate_on_speech,
            spread=stats.spread,
        )
