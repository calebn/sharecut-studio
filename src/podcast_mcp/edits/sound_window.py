"""A recording's sounds read around one query, on the recording's own sample grid (#1449).

``room_model.find_sounds`` reads a whole recording on its 10 ms frame grid, so where a
sound's edge falls, whether a 10 ms dip bridges and which frames a local room line is
drawn through all move with where the file happens to start. Here the same rules run on
levels read every millisecond of a window laid on a grid counted from one sample of the
recording (:attr:`DenseLevels.anchor`), so the same audio queried from a different file offset
gives the same sounds. The
room, the speech level and the line a recording's sounds are told apart by stay whole-recording
numbers; only where they cross the levels is read finely. The levels themselves are made once
per recording at every millisecond of the grid they are read on, in blocks kept under one
process-wide byte budget.
"""

from __future__ import annotations

import itertools
import math
import threading
import weakref
from collections import OrderedDict, deque
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property

import numpy as np

from podcast_mcp.edits.room_model import (
    ANCHOR_PERCENTILE,
    BREATH_BELOW_SPEECH_DB,
    LOCAL_ROOM_SEC,
    SMOOTH_SEC,
    SOUND_DIP_SEC,
    SOUND_GUARD_FRAMES,
    SUSTAIN_CORRELATED_FRAMES,
    SUSTAIN_FLOOR_SPREADS,
    SUSTAIN_MIN_SEC,
    SUSTAIN_SPREADS,
    Lines,
    Room,
    Sound,
    lines_over,
    merge_sounds,
)
from podcast_mcp.engines.level_profile import LEVEL_FRAME_SEC
from podcast_mcp.util.batch_scope import scoped, scoped_get
from podcast_mcp.util.dsp import (
    DIGITAL_SILENCE_DB,
    DIGITAL_SILENCE_RMS,
    BandShape,
    band_filters,
    bool_runs,
    bridge_short_dips,
)

FILTER_MARGIN_SEC = 0.3
WINDOW_PAD_SEC = 0.5
FLOOR_HOP_FRAMES = 5
ANCHOR_PEAK_FRACTION = 0.1
LEVEL_UNITS_PER_DB = 100.0
BLOCK_BUDGET_BYTES = 96 * 2**20


@dataclass(frozen=True)
class WindowLines:
    """Levels, their average and the room's lines at every ``step``-th sample of a window.

    ``origin`` is the recording sample of element 0, ``frame`` the samples in a level frame and
    ``step`` the samples between elements.
    """

    origin: int
    frame: int
    step: int
    levels: np.ndarray
    smooth: np.ndarray
    line: np.ndarray
    reach: np.ndarray
    level: np.ndarray
    spread: np.ndarray

    def sample(self, index: int) -> int:
        return self.origin + index * self.step


def _window_power(
    samples: np.ndarray, frame: int, picks: np.ndarray, buf: np.ndarray
) -> np.ndarray:
    np.square(samples, out=buf[1:])
    np.cumsum(buf[1:], out=buf[1:])
    return np.maximum(buf[picks + frame] - buf[picks], 0.0)


def _step_window_power(
    samples: np.ndarray, frame: int, first: int, points: int, step: int
) -> np.ndarray:
    """:func:`_window_power` at ``points`` positions ``first``, ``first + step``, ... of a frame
    that is a whole number of ``step`` samples: each ``step`` block is summed once and a frame
    is the sum of the blocks it holds, so only the samples the frames hold are read."""
    per_frame = frame // step
    n_blocks = points + per_frame - 1
    seg = samples[first : first + n_blocks * step].reshape(n_blocks, step)
    running = np.zeros(n_blocks + 1)
    np.cumsum(np.einsum("ij,ij->i", seg, seg), out=running[1:])
    return np.maximum(running[per_frame:] - running[:-per_frame], 0.0)


def _uniform_step(picks: np.ndarray, frame: int) -> int:
    """The spacing of ``picks`` when they lie on a grid whose step divides ``frame``, else 0."""
    if picks.size < 2:
        return 0
    step = int(picks[1] - picks[0])
    if step <= 0 or frame % step or not np.all(picks[1:] - picks[:-1] == step):
        return 0
    return step


def _dense_levels(
    samples: np.ndarray, rate: int, frame: int, bands: tuple[BandShape, ...], picks: np.ndarray
) -> tuple[np.ndarray, ...]:
    if samples.size < frame:
        return tuple(np.empty(0) for _ in bands)
    exact = samples.astype(np.float64)
    step = _uniform_step(picks, frame)
    if step:
        first = int(picks[0])

        def power(each: np.ndarray) -> np.ndarray:
            return _step_window_power(each, frame, first, picks.size, step)

    else:
        buf = np.empty(exact.size + 1, dtype=np.float64)
        buf[0] = 0.0

        def power(each: np.ndarray) -> np.ndarray:
            return _window_power(each, frame, picks, buf)

    full = power(exact)
    out = []
    for heard in band_filters(exact, rate, bands):
        rms = np.sqrt(np.minimum(full, power(heard)) / frame)
        level = np.full(rms.shape, DIGITAL_SILENCE_DB)
        loud = rms >= DIGITAL_SILENCE_RMS
        level[loud] = 20.0 * np.log10(rms[loud])
        out.append(level)
    return tuple(out)


def _dense_smoothed(levels: np.ndarray, per_frame: int) -> np.ndarray:
    half = round(SMOOTH_SEC / LEVEL_FRAME_SEC) // 2
    size = levels.size
    reach = half * per_frame
    power = np.zeros(size + 2 * reach)
    inner = power[reach : reach + size]
    heard = levels > DIGITAL_SILENCE_DB
    inner[heard] = np.exp(levels[heard] * (math.log(10.0) / 10.0))
    total = power[:size].copy()
    for step in range(1, 2 * half + 1):
        total += power[step * per_frame : step * per_frame + size]
    count = np.full(size, 2.0 * half + 1.0)
    edge = min(reach, size)
    near = np.arange(edge)
    count[:edge] = np.minimum(2 * half + 1, half + 1 + near // per_frame)
    count[size - edge :] = np.minimum(count[size - edge :], (half + 1 + near // per_frame)[::-1])
    mean = total / count
    out = np.full(size, DIGITAL_SILENCE_DB)
    loud = mean > 0.0
    out[loud] = np.maximum(10.0 * np.log10(mean[loud]), DIGITAL_SILENCE_DB)
    return out


def _running_floor(smooth: np.ndarray, per_frame: int, offset: int) -> np.ndarray:
    half = round(LOCAL_ROOM_SEC / LEVEL_FRAME_SEC) * per_frame
    width = 2 * half + 1
    rank = round(ANCHOR_PERCENTILE / 100.0 * (width - 1))
    if smooth.size < width:
        return np.full(smooth.size, np.percentile(smooth, ANCHOR_PERCENTILE))
    hop = FLOOR_HOP_FRAMES * per_frame
    drawn = np.arange(-offset % hop, smooth.size, hop)
    centers = np.unique(np.concatenate(([0], drawn, [smooth.size - 1])))
    starts = np.clip(centers - half, 0, smooth.size - width)
    windows = np.lib.stride_tricks.sliding_window_view(smooth.astype(np.float32), width)[starts]
    windows.partition(rank, axis=1)
    floor = windows[:, rank].astype(np.float64)
    return np.interp(np.arange(smooth.size), centers, floor)


class _BlockStore:
    """Level blocks of every recording, least recently read first, under one byte budget."""

    def __init__(self, budget: int) -> None:
        self.budget = budget
        self.bytes = 0
        self._blocks: OrderedDict[tuple[int, BandShape, int], np.ndarray] = OrderedDict()
        self._lock = threading.Lock()
        self._dropped: deque[int] = deque()

    def _forget(self) -> None:
        while self._dropped:
            source = self._dropped.popleft()
            for key in [key for key in self._blocks if key[0] == source]:
                self.bytes -= self._blocks.pop(key).nbytes

    def get(self, key: tuple[int, BandShape, int]) -> np.ndarray | None:
        with self._lock:
            self._forget()
            block = self._blocks.get(key)
            if block is not None:
                self._blocks.move_to_end(key)
            return block

    def put(self, key: tuple[int, BandShape, int], block: np.ndarray) -> None:
        with self._lock:
            self._forget()
            if key in self._blocks:
                return
            self._blocks[key] = block
            self.bytes += block.nbytes
            while self.bytes > self.budget and len(self._blocks) > 1:
                _, old = self._blocks.popitem(last=False)
                self.bytes -= old.nbytes

    def drop(self, source: int) -> None:
        """Forget every block of one recording.

        Called when a recording is collected, which can happen on any allocation, including
        one made while this thread holds the lock: the id is queued and the blocks go as
        soon as the lock can be taken without waiting on this thread.
        """
        self._dropped.append(source)
        if self._lock.acquire(blocking=False):
            try:
                self._forget()
            finally:
                self._lock.release()


BLOCKS = _BlockStore(BLOCK_BUDGET_BYTES)
_SOURCE_IDS = itertools.count()
_SHARED: weakref.WeakValueDictionary[tuple[int, int], DenseLevels] = weakref.WeakValueDictionary()
_SHARED_LOCK = threading.Lock()


class DenseLevels:
    """A recording's level, per band, at every ``step``-th sample of the grid a read lays, made a
    block at a time.

    Position ``p`` holds the level of the 10 ms frame that starts at sample ``p``; a block keeps
    the positions of one grid (``p`` modulo ``step``), the one the read that made it asked for.
    A block is made from audio read ``FILTER_MARGIN_SEC`` either side so the band filter has
    settled at its edges. Blocks live in the process-wide :data:`BLOCKS` store, which drops the least
    recently read when over budget; a dropped block is made again when next read.
    """

    _BLOCK_SEC = 8.0
    _LINE_BLOCK_CACHE_LIMIT = 2048

    def __init__(self, samples: np.ndarray, rate: int, bands: tuple[BandShape, ...] = ()) -> None:
        self.samples = samples
        self.rate = rate
        self.bands = bands
        self.frame = round(rate * LEVEL_FRAME_SEC)
        self.count = max(0, samples.size - self.frame + 1)
        self.step = self._step()
        self._block = max(1, round(self._BLOCK_SEC * rate))
        self._id = next(_SOURCE_IDS)
        self._line_lock = threading.Lock()
        self._line_blocks: OrderedDict[
            tuple[BandShape, int, int, int], tuple[np.ndarray, np.ndarray, np.ndarray]
        ] = OrderedDict()
        weakref.finalize(self, BLOCKS.drop, self._id)

    @classmethod
    def shared(cls, samples: np.ndarray, rate: int, bands: tuple[BandShape, ...]) -> DenseLevels:
        """The levels of ``samples``, the one object every reader of that array shares, so its
        blocks are made once however many sessions read the recording."""
        key = (id(samples), rate)
        with _SHARED_LOCK:
            dense = _SHARED.get(key)
            if dense is None or dense.samples is not samples or dense.bands != bands:
                dense = cls(samples, rate, bands)
                _SHARED[key] = dense
        # Keep blocks warm across repeated SessionAir instances in one batch_scope.
        pin_state: tuple[threading.Lock, dict[object, DenseLevels]] = scoped(
            "dense_levels_pins", lambda: (threading.Lock(), {})
        )
        with pin_state[0]:
            pin_state[1][(id(samples), rate, bands)] = dense
        return dense

    @cached_property
    def anchor(self) -> int:
        """The sample every millisecond read of this recording is counted from: the first
        whose magnitude reaches ``ANCHOR_PEAK_FRACTION`` of the recording's own peak. It
        comes from the audio alone, so no query, cut, transcript edit or re-transcription
        moves it. A file that starts later by silence or room tone, nothing in the lead
        reaching a tenth of the peak, moves it by exactly that many samples; a lead with a
        click or a clap that does, a louder transient that raises the peak, or a DC offset above
        a tenth of the peak (which holds it at sample 0) leaves it elsewhere, and the edges
        move as they would under any other anchor."""
        chunk, size = 1 << 20, self.samples.size
        peak = max(
            (float(np.abs(self.samples[i : i + chunk]).max()) for i in range(0, size, chunk)),
            default=0.0,
        )
        for start in range(0, size if peak > 0.0 else 0, chunk):
            loud = np.flatnonzero(
                np.abs(self.samples[start : start + chunk]) >= ANCHOR_PEAK_FRACTION * peak
            )
            if loud.size:
                return start + int(loud[0])
        return 0

    def release(self) -> None:
        """Forget this recording's blocks now."""
        pin_state = scoped_get("dense_levels_pins")
        if pin_state is not None:
            with pin_state[0]:
                for k in [k for k, v in pin_state[1].items() if v is self]:
                    pin_state[1].pop(k, None)
        with self._line_lock:
            self._line_blocks.clear()
        BLOCKS.drop(self._id)

    def _step(self) -> int:
        """The samples between the levels a query reads: a whole tenth of a frame."""
        return max(1, self.frame // 10) if self.frame % 10 == 0 else 1

    def _make(self, band: BandShape, index: int, phase: int) -> np.ndarray:
        """Block ``index`` of ``band`` at the samples ``phase`` past a whole ``step``, made with
        the recording's other bands, which share its forward FFT, and kept beside it."""
        first = index * self._block
        last = min(first + self._block, self.count)
        margin = round(FILTER_MARGIN_SEC * self.rate)
        start = max(0, first - margin)
        span = self.samples[start : min(self.samples.size, last + self.frame - 1 + margin)]
        at = np.arange(first + (phase - first) % self.step, last, self.step)
        wanted = self.bands if band in self.bands else (band,)
        made = _dense_levels(span, self.rate, self.frame, wanted, at - start)
        blocks = {
            each: np.round(levels * LEVEL_UNITS_PER_DB).astype(np.int16)
            for each, levels in zip(wanted, made, strict=True)
        }
        for each, block in blocks.items():
            BLOCKS.put((self._id, each, index * self.step + phase), block)
        return blocks[band]

    def read(self, band: BandShape, start: int, points: int) -> np.ndarray:
        """The levels at ``points`` positions ``start``, ``start + step``, ...; positions
        outside the recording are left out."""
        if points <= 0 or self.count <= 0:
            return np.empty(0, dtype=np.float64)
        step = self.step
        k0 = 0 if start >= 0 else (-start + step - 1) // step
        k1 = min(points, (self.count - start + step - 1) // step)
        if k1 <= k0:
            return np.empty(0, dtype=np.float64)
        n_valid = k1 - k0
        out = np.empty(n_valid, dtype=np.float64)
        pos = start + k0 * step
        phase = start % step
        idx = pos // self._block
        write = 0
        while write < n_valid:
            block_end = min((idx + 1) * self._block, self.count)
            in_block = min(n_valid - write, (block_end - 1 - pos) // step + 1)
            key = (self._id, band, idx * self.step + phase)
            block = BLOCKS.get(key)
            if block is None:
                block = self._make(band, idx, phase)
            base = idx * self._block
            r0 = (pos - base - (phase - base) % step) // step
            out[write : write + in_block] = block[r0 : r0 + in_block] / LEVEL_UNITS_PER_DB
            write += in_block
            pos += in_block * step
            idx += 1
        return out

    def _interior_block_lines(
        self, band: BandShape, block_idx: int, phase: int, anchor: int
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        step = self.step
        per_frame = self.frame // step
        context = 2 * per_frame
        margin = round(LOCAL_ROOM_SEC / LEVEL_FRAME_SEC) * per_frame
        hop = FLOOR_HOP_FRAMES * per_frame
        pad = margin + hop
        b_origin = block_idx * self._block + phase
        anchor_hop = ((b_origin - anchor) // step) % hop
        key = (band, phase, anchor_hop, block_idx)
        with self._line_lock:
            cached = self._line_blocks.get(key)
            if cached is not None:
                self._line_blocks.move_to_end(key)
                return cached
        n_b = self._block // step
        levels_all = self.read(band, b_origin - (context + pad) * step, n_b + 2 * (context + pad))
        every = _dense_smoothed(levels_all, per_frame)
        levels_b = levels_all[context + pad : context + pad + n_b]
        smooth_b = every[context + pad : context + pad + n_b]
        floor_b = _running_floor(
            every[context : every.size - context],
            per_frame,
            (b_origin - anchor) // step - pad,
        )[pad : pad + n_b]
        entry = (levels_b, smooth_b, floor_b)
        with self._line_lock:
            existing = self._line_blocks.get(key)
            if existing is not None:
                self._line_blocks.move_to_end(key)
                return existing
            self._line_blocks[key] = entry
            while len(self._line_blocks) > self._LINE_BLOCK_CACHE_LIMIT:
                self._line_blocks.popitem(last=False)
        return entry


def _read_interior_cached_window(
    source: DenseLevels, origin: int, points: int, stats: BandStats, anchor: int
) -> WindowLines | None:
    frame, step = source.frame, source.step
    if stats.spread is None or frame < 1 or points <= 0 or source._block % step != 0:
        return None
    per_frame = frame // step
    context = 2 * per_frame
    margin = round(LOCAL_ROOM_SEC / LEVEL_FRAME_SEC) * per_frame
    hop = FLOOR_HOP_FRAMES * per_frame
    if margin < hop:
        return None
    pad_samples = (context + margin + hop) * step
    last_pos = origin + (points - 1) * step
    if origin < pad_samples or last_pos + pad_samples >= source.count:
        return None
    first_blk = origin // source._block
    last_blk = last_pos // source._block
    phase = origin % step
    if first_blk * source._block + phase < pad_samples:
        return None
    if (last_blk + 1) * source._block - step + phase + pad_samples >= source.count:
        return None
    n_b = source._block // step
    if first_blk == last_blk:
        lv_b, sm_b, fl_b = source._interior_block_lines(stats.band, first_blk, phase, anchor)
        off = (origin - first_blk * source._block - phase) // step
        levels = lv_b[off : off + points]
        smooth = sm_b[off : off + points]
        floor = fl_b[off : off + points]
    else:
        levels = np.empty(points, dtype=np.float64)
        smooth = np.empty(points, dtype=np.float64)
        floor = np.empty(points, dtype=np.float64)
        write = 0
        for blk in range(first_blk, last_blk + 1):
            lv_b, sm_b, fl_b = source._interior_block_lines(stats.band, blk, phase, anchor)
            lo_idx = (origin - blk * source._block - phase) // step if blk == first_blk else 0
            take = min(points - write, n_b - lo_idx)
            levels[write : write + take] = lv_b[lo_idx : lo_idx + take]
            smooth[write : write + take] = sm_b[lo_idx : lo_idx + take]
            floor[write : write + take] = fl_b[lo_idx : lo_idx + take]
            write += take
    flat = lines_over(floor, stats.spread, stats.room)
    return WindowLines(
        origin, frame, step, levels, smooth, flat.line, flat.reach, flat.level, flat.spread
    )


def read_window(
    source: DenseLevels, origin: int, count: int, stats: BandStats, anchor: int = 0
) -> WindowLines | None:
    """The levels and lines at every ``step``-th of the ``count`` samples from the recording's
    sample ``origin``.

    The room's lines are the recording's own spread over a running floor drawn at every point
    from the levels a quarter second either side of it, so no point's floor depends on where
    the window starts; ``None`` when the window holds no whole frame.
    """
    frame, step = source.frame, source.step
    points = -(-count // step)
    if (cached := _read_interior_cached_window(source, origin, points, stats, anchor)) is not None:
        return cached
    per_frame = frame // step
    context = 2 * per_frame
    margin = round(LOCAL_ROOM_SEC / LEVEL_FRAME_SEC) * per_frame
    lead = min(context + margin, origin // step)
    levels = source.read(stats.band, origin - lead * step, lead + points + context + margin)
    if frame < 1 or levels.size < lead + points:
        return None
    every = _dense_smoothed(levels, per_frame)
    levels = levels[lead : lead + points]
    smooth = every[lead : lead + points]
    room = stats.room
    if stats.spread is None:
        flat = Lines(
            np.full(points, room.line_db),
            np.full(points, room.reach_db),
            np.full(points, room.level_db),
            np.full(points, room.spread_db),
        )
    else:
        first = context if lead == context + margin else 0
        last = (
            every.size - context if every.size == lead + points + context + margin else every.size
        )
        floor = _running_floor(
            every[first:last], per_frame, (origin - anchor) // step - lead + first
        )[lead - first : lead - first + points]
        flat = lines_over(floor, stats.spread, room)
    return WindowLines(
        origin, frame, step, levels, smooth, flat.line, flat.reach, flat.level, flat.spread
    )


def _crossings(
    smooth: np.ndarray, line: np.ndarray, lo: int, hi: int
) -> tuple[float, float, int, int]:
    """Where the average crosses ``line`` into and out of ``smooth[lo:hi]``, between elements."""
    first = float(lo)
    if lo > 0:
        below, above = smooth[lo - 1] - line[lo - 1], smooth[lo] - line[lo]
        first = lo - 1 + (-below / (above - below) if above > below else 1.0)
    last = float(hi - 1)
    if hi < smooth.size:
        above, below = smooth[hi - 1] - line[hi - 1], smooth[hi] - line[hi]
        last = hi - 1 + (above / (above - below) if above > below else 0.0)
    return first, last, lo, hi


def window_sounds(window: WindowLines, rate: int, ceiling: float) -> list[Sound]:
    """The sounds of ``window`` as recording samples, a guard included.

    A sound the frame grid reads starts at the first frame over the reach and ends after the
    last, each rounded outward to a whole frame, which is half a frame wider than the crossing
    on average; read every millisecond the crossing is taken to the nearest millisecond of the
    grid, so the guard is half a frame.

    A sound is where the smoothed levels stand over the reach, bridged over dips of
    ``SOUND_DIP_SEC`` less what the average itself smooths away, if they cross the line
    for a whole frame in it; or a run that stays over the room long and high enough
    (:func:`room_model.find_sounds` reads the same rules on the frame grid).
    """
    frame, step = window.frame, window.step
    per_frame = frame // step
    dip = max(0, round(SOUND_DIP_SEC / LEVEL_FRAME_SEC) - (round(SMOOTH_SEC / LEVEL_FRAME_SEC) - 1))
    guard = SOUND_GUARD_FRAMES * frame // 2
    smooth = window.smooth
    crossed_mask = smooth > window.line
    runs: list[tuple[float, float, int, int]] = []
    if crossed_mask.any():
        reach = bridge_short_dips(smooth > window.reach, dip * per_frame)
        crossed = np.zeros(smooth.size, dtype=bool)
        for lo, hi in bool_runs(crossed_mask):
            if hi - lo >= per_frame:
                crossed[lo:hi] = True
        if crossed.any():
            runs = [
                _crossings(smooth, window.reach, lo, hi)
                for lo, hi in bool_runs(reach)
                if crossed[lo:hi].any()
            ]
    sustain = window.level + SUSTAIN_FLOOR_SPREADS * window.spread
    elevated_mask = smooth > sustain
    if elevated_mask.any():
        elevated = bridge_short_dips(elevated_mask, dip * per_frame)
        for lo, hi in bool_runs(elevated):
            if (hi - lo) * step < round(SUSTAIN_MIN_SEC * rate):
                continue
            frames = (hi - lo) / per_frame
            excess = float(np.mean(smooth[lo:hi] - window.level[lo:hi]))
            need = (
                SUSTAIN_SPREADS
                * float(np.mean(window.spread[lo:hi]))
                * math.sqrt(SUSTAIN_CORRELATED_FRAMES / frames)
            )
            if excess >= need:
                runs.append(_crossings(smooth, sustain, lo, hi))
    return merge_sounds(
        Sound(
            window.origin + round(first) * step - guard,
            window.origin + round(last) * step + frame + guard,
            bool(window.levels[lo:hi].max() < ceiling),
        )
        for first, last, lo, hi in runs
    )


@dataclass(frozen=True)
class BandStats:
    """What one band says about the whole recording: the numbers its sounds are told apart
    by, which are read on the recording's own 10 ms frames."""

    band: BandShape
    room: Room
    level_speech: float | None
    sound_speech: float | None
    least: float
    levels: np.ndarray
    spread: float | None
    whole: bool


def window_around(
    source: DenseLevels, stats: BandStats, lo: float, hi: float, pad: float, anchor: int = 0
) -> WindowLines | None:
    """The band's levels and lines every millisecond from ``pad`` before ``lo`` to ``pad``
    after ``hi``, at the samples that are whole milliseconds from ``anchor``."""
    frame, rate = source.frame, source.rate
    if frame < 1:
        return None
    origin = round((lo - pad) * rate)
    origin = anchor + (origin - anchor) // source.step * source.step
    if origin < 0:
        origin += math.ceil(-origin / frame) * frame
    end = min(round((hi + pad) * rate), source.samples.size)
    count = end - origin - frame + 1
    if count < 3 * frame:
        return None
    return read_window(source, origin, count, stats, anchor)


def _band_sounds(
    source: DenseLevels, stats: BandStats, lo: float, hi: float, anchor: int
) -> list[Sound] | None:
    rate, total = source.rate, source.samples.size
    ceiling = (
        -math.inf if stats.sound_speech is None else stats.sound_speech - BREATH_BELOW_SPEECH_DB[1]
    )
    guard = SOUND_GUARD_FRAMES * source.frame // 2
    pad = WINDOW_PAD_SEC
    while True:
        window = window_around(source, stats, lo, hi, pad, anchor)
        if window is None:
            return None
        sounds = window_sounds(window, rate, ceiling)
        first = window.origin - guard
        last = window.sample(window.levels.size - 1) + window.frame + guard
        open_ended = any(
            s.removable
            and s.hi / rate > lo
            and s.lo / rate < hi
            and (
                (s.lo <= first and round((lo - pad) * rate) > source.frame)
                or (s.hi >= last and last < total)
            )
            for s in sounds
        )
        if not open_ended or pad * rate > total:
            return sounds
        pad *= 2.0


def sounds_near(
    source: DenseLevels, bands: Sequence[BandStats], lo: float, hi: float, anchor: int = 0
) -> list[tuple[float, float, bool]] | None:
    """The sounds of every band touching ``[lo, hi)`` of the recording's seconds, read every
    millisecond from the anchor and merged across bands; ``None`` when a band cannot be."""
    rate, frame = source.rate, source.frame
    found: list[Sound] = []
    for stats in bands:
        if stats.whole:
            found.append(Sound(0, stats.levels.size * frame, False))
            continue
        part = _band_sounds(source, stats, lo, hi, anchor)
        if part is None:
            return None
        found += part
    last = source.samples.size // frame * frame
    return [
        (max(0, s.lo) / rate, min(s.hi, last) / rate, s.removable)
        for s in merge_sounds(found)
        if s.hi / rate > lo and max(0, s.lo) / rate < hi
    ]
