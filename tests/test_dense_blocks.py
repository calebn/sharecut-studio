"""The dense level blocks: a byte budget that evicts the least recently read, and a window that
widens until the sound that touches its edge is whole."""

from __future__ import annotations

import gc
import math
import threading

import numpy as np
import pytest

from podcast_mcp.edits import sound_window
from podcast_mcp.edits.room_model import (
    BREATH_BELOW_SPEECH_DB,
    Room,
    find_sounds,
    least_spread,
    local_spread,
    read_unwatched_room,
    smoothed,
)
from podcast_mcp.edits.sound_window import BandStats, DenseLevels, _BlockStore, sounds_near
from podcast_mcp.engines.level_profile import LEVEL_FRAME_SEC, speech_level_db
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, SPEECH_BAND, frame_band_filtered_db

RATE = 16000


def _block(kilobytes: int) -> np.ndarray:
    return np.zeros(kilobytes * 256, dtype=np.float32)


def test_the_store_drops_the_least_recently_read_block_over_its_budget() -> None:
    store = _BlockStore(3 * 1024)
    for index in range(3):
        store.put((0, SPEECH_BAND, index), _block(1))
    assert store.get((0, SPEECH_BAND, 0)) is not None
    store.put((0, SPEECH_BAND, 3), _block(1))
    assert store.get((0, SPEECH_BAND, 1)) is None
    assert all(store.get((0, SPEECH_BAND, index)) is not None for index in (0, 2, 3))
    assert store.bytes == 3 * 1024


def test_the_store_keeps_one_block_larger_than_its_budget_and_forgets_a_recording() -> None:
    store = _BlockStore(1024)
    store.put((0, SPEECH_BAND, 0), _block(4))
    assert store.get((0, SPEECH_BAND, 0)) is not None
    store.put((1, SPEECH_BAND, 0), _block(1))
    assert store.get((0, SPEECH_BAND, 0)) is None
    store.drop(1)
    assert store.bytes == 0


def test_a_block_made_again_after_eviction_reads_the_same(monkeypatch: pytest.MonkeyPatch) -> None:
    small = _BlockStore(2 * 4 * RATE * 4)
    monkeypatch.setattr(sound_window, "BLOCKS", small)
    samples = np.random.default_rng(2).normal(0.0, 0.05, RATE * 30).astype(np.float32)
    dense = DenseLevels(samples, RATE)
    first = dense.read(SPEECH_BAND, 3 * RATE, 4000)
    for block in range(8):
        dense.read(SPEECH_BAND, block * 4 * RATE + 5, 10)
    assert small.bytes <= small.budget
    assert np.array_equal(dense.read(SPEECH_BAND, 3 * RATE, 4000), first)


def test_a_block_keeps_only_the_levels_of_the_grid_that_was_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _BlockStore(10**9)
    monkeypatch.setattr(sound_window, "BLOCKS", store)
    samples = np.random.default_rng(5).normal(0.0, 0.05, RATE * 9).astype(np.float32)
    dense = DenseLevels(samples, RATE, (SPEECH_BAND,))
    assert dense.step == 16
    on_grid = dense.read(SPEECH_BAND, 3 * RATE + 5, 400)
    assert store.bytes == 2 * (dense._block // dense.step)
    assert np.array_equal(dense.read(SPEECH_BAND, 3 * RATE + 5 + 16 * 100, 300), on_grid[100:])
    other_grid = dense.read(SPEECH_BAND, 3 * RATE + 6, 400)
    assert store.bytes == 4 * (dense._block // dense.step)
    assert np.allclose(other_grid, on_grid, atol=1.0)


def test_a_recordings_blocks_go_when_it_does(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _BlockStore(10**9)
    monkeypatch.setattr(sound_window, "BLOCKS", store)
    dense = DenseLevels(np.full(RATE * 5, 0.01, dtype=np.float32), RATE)
    dense.read(SPEECH_BAND, 0, 100)
    assert store.bytes > 0
    del dense
    gc.collect()
    assert store.bytes == 0


def _tone(rate: int, start: float, end: float, db: float, out: np.ndarray) -> None:
    first, last = round(start * rate), round(end * rate)
    t = np.arange(first, last) / rate
    out[first:last] += (10 ** (db / 20) * math.sqrt(2) * np.sin(2 * math.pi * 500 * t)).astype(
        np.float32
    )


def _band_stats(
    samples: np.ndarray,
) -> tuple[np.ndarray, Room, float, float, BandStats]:
    frame = round(RATE * LEVEL_FRAME_SEC)
    levels = frame_band_filtered_db(samples, RATE, frame, SPEECH_BAND, floor_db=DIGITAL_SILENCE_DB)
    smooth = smoothed(levels)
    least = least_spread(RATE, SPEECH_BAND)
    speech = speech_level_db(levels)
    assert speech is not None and speech > -30.0
    read = read_unwatched_room(smooth, least, speech)
    assert read is not None
    room = read[0]
    stats = BandStats(
        SPEECH_BAND, room, None, speech, least, levels, local_spread(smooth, room, least), False
    )
    return levels, room, speech, least, stats


def test_a_window_widens_until_a_sound_that_touches_its_edge_is_whole() -> None:
    rng = np.random.default_rng(9)
    samples = rng.normal(0.0, 10 ** (-70 / 20), RATE * 20).astype(np.float32)
    _tone(RATE, 6.0, 9.0, -20.0, samples)
    _tone(RATE, 9.0, 11.0, -64.0, samples)
    levels, room, speech, least, stats = _band_stats(samples)
    grid = [
        s
        for s in find_sounds(
            levels, room, speech, least, breath_below_speech_db=BREATH_BELOW_SPEECH_DB
        )
        if s.lo * LEVEL_FRAME_SEC < 11.0 < s.hi * LEVEL_FRAME_SEC + 0.5
    ]
    assert len(grid) == 1 and not grid[0].removable
    dense = DenseLevels(samples, RATE)
    for lo, hi in ((10.0, 10.5), (9.8, 10.2), (9.2, 9.6)):
        (found,) = [s for s in sounds_near(dense, [stats], lo, hi) or [] if s[1] > lo and s[0] < hi]
        assert not found[2], (lo, hi)
        assert found[0] < lo and found[1] > hi


def test_a_quiet_sound_at_the_file_start_does_not_widen_the_window_to_the_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rng = np.random.default_rng(9)
    samples = rng.normal(0.0, 10 ** (-70 / 20), RATE * 60).astype(np.float32)
    for start in range(5, 55, 7):
        _tone(RATE, start, start + 2.0, -20.0, samples)
    _tone(RATE, 0.0, 0.3, -64.0, samples)
    stats = _band_stats(samples)[4]
    reads: list[float] = []
    read = sound_window.window_around

    def counted(
        source: DenseLevels, stats: BandStats, lo: float, hi: float, pad: float, anchor: int = 0
    ) -> object:
        reads.append(pad)
        return read(source, stats, lo, hi, pad, anchor)

    monkeypatch.setattr(sound_window, "window_around", counted)
    for lo, hi in ((0.05, 0.4), (0.0533, 0.4), (0.1, 0.25), (0.2037, 0.31)):
        reads.clear()
        found = sounds_near(DenseLevels(samples, RATE, (SPEECH_BAND,)), [stats], lo, hi)
        assert found and found[0][0] < 0.01 and found[0][2]
        assert max(reads) <= 2.0, (lo, hi, reads)


def test_a_recording_collected_while_the_store_is_locked_does_not_hang_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _BlockStore(1)
    monkeypatch.setattr(sound_window, "BLOCKS", store)
    done = threading.Event()

    def churn() -> None:
        old = gc.get_threshold()
        gc.set_threshold(2, 10, 10)
        try:
            for index in range(20000):
                holder: list[object] = []
                holder.append(holder)
                holder.append(DenseLevels(np.zeros(10, np.float32), RATE))
                del holder
                store.put((10**9 + index, SPEECH_BAND, 0), np.zeros(1, np.float32))
        finally:
            gc.set_threshold(*old)
        done.set()

    worker = threading.Thread(target=churn, daemon=True)
    worker.start()
    assert done.wait(60.0)


def test_a_released_recording_gives_its_blocks_back_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _BlockStore(10**9)
    monkeypatch.setattr(sound_window, "BLOCKS", store)
    dense = DenseLevels(np.full(RATE * 5, 0.01, dtype=np.float32), RATE)
    dense.read(SPEECH_BAND, 0, 100)
    assert store.bytes > 0
    dense.release()
    assert store.bytes == 0


def test_a_long_span_of_sliding_levels_reads_in_bounded_memory() -> None:
    import tracemalloc

    from podcast_mcp.util.dsp import frame_rms_db, sliding_rms_db

    samples = np.random.default_rng(4).normal(0.0, 0.05, RATE * 400).astype(np.float32)
    frame, hop = round(0.02 * RATE), round(0.001 * RATE)
    tracemalloc.start()
    levels = sliding_rms_db(samples, frame, hop)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert levels.size == (samples.size - frame) // hop + 1
    assert peak < 3 * levels.nbytes + 8 * 2**20, peak
    coarse = sliding_rms_db(samples[: RATE * 5], frame, frame // 2)
    assert np.allclose(coarse, frame_rms_db(samples[: RATE * 5], frame, frame // 2), atol=1e-6)


def test_the_anchor_is_the_first_sample_at_a_tenth_of_the_recordings_own_peak() -> None:
    samples = np.zeros(3 * RATE, dtype=np.float32)
    samples[300] = 0.05
    samples[400] = 0.5
    samples[900] = 1.0
    assert DenseLevels(samples, RATE).anchor == 400
    assert DenseLevels(np.concatenate([np.zeros(37, np.float32), samples]), RATE).anchor == 437
    assert DenseLevels(samples * np.float32(0.01), RATE).anchor == 400
    assert DenseLevels(np.zeros(RATE, dtype=np.float32), RATE).anchor == 0
    assert DenseLevels(samples + np.float32(0.5), RATE).anchor == 0


def test_the_anchor_is_found_past_the_first_chunk_of_a_long_recording() -> None:
    samples = np.zeros((1 << 20) + 5000, dtype=np.float32)
    samples[(1 << 20) + 3] = 0.8
    assert DenseLevels(samples, RATE).anchor == (1 << 20) + 3
