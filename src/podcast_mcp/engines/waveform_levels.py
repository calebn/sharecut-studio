"""Level reduction for ``.wfpk`` pyramids: PCM chunks to spooled int16 bins (``docs/waveform.md``).

Every level is folded while the media decodes, and each level's bins go to its own
spool file, so build memory does not grow with the media length.
"""

from __future__ import annotations

import contextlib
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

import numpy as np

from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.timeline_zoom import (
    base_samples_per_bin,
    bins_per_data_tile,
    level_factor,
)

INT16_FULL_SCALE = 32767
BIN_DTYPE = np.dtype("<i2")
FOLD_BINS = 65_536  # level-0 bins collected before the levels are folded
SPOOL_RAM_BYTES = 1 << 20  # a level stays in memory up to this size

# Per-bin (float32 min, float32 max, float64 sum of squares).
Stats = tuple[np.ndarray, np.ndarray, np.ndarray]


def _no_stats() -> Stats:
    return np.zeros(0, np.float32), np.zeros(0, np.float32), np.zeros(0, np.float64)


def ceil_div(a: int, b: int) -> int:
    return -(-a // b)


def bin_counts(n_bins: int, spp: int, total_frames: int, channels: int) -> np.ndarray:
    """Samples per bin (frames x channels); only the tail bin can be short."""
    counts = np.full(n_bins, float(spp * channels), dtype=np.float64)
    if n_bins:
        counts[-1] = float((total_frames - (n_bins - 1) * spp) * channels)
    return counts


def quantize(mn: np.ndarray, mx: np.ndarray, sumsq: np.ndarray, counts: np.ndarray) -> np.ndarray:
    """int16 ``(bins, 3)``; min floors and max ceils so the envelope never under-reports."""
    out = np.empty((len(mn), 3), dtype=np.int16)
    full = float(INT16_FULL_SCALE)
    out[:, 0] = np.clip(np.floor(mn.astype(np.float64) * full), -full, full)
    out[:, 1] = np.clip(np.ceil(mx.astype(np.float64) * full), -full, full)
    with np.errstate(invalid="ignore", divide="ignore"):
        rms = np.sqrt(sumsq / counts)
    out[:, 2] = np.clip(np.round(np.nan_to_num(rms) * full), 0.0, full)
    return out


def reduce_bins(
    mn: np.ndarray, mx: np.ndarray, sumsq: np.ndarray, factor: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """One coarser level: pad with neutral values (+inf, -inf, 0) and fold by *factor*."""
    pad = (-len(mn)) % factor
    if pad:
        mn = np.concatenate([mn, np.full(pad, np.inf, dtype=mn.dtype)])
        mx = np.concatenate([mx, np.full(pad, -np.inf, dtype=mx.dtype)])
        sumsq = np.concatenate([sumsq, np.zeros(pad, dtype=sumsq.dtype)])
    return (
        mn.reshape(-1, factor).min(axis=1),
        mx.reshape(-1, factor).max(axis=1),
        sumsq.reshape(-1, factor).sum(axis=1),
    )


def knobs(
    base_spp: int | None, factor: int | None, bins_per_tile: int | None
) -> tuple[int, int, int]:
    spp = base_samples_per_bin() if base_spp is None else base_spp
    fac = level_factor() if factor is None else factor
    bpt = bins_per_data_tile() if bins_per_tile is None else bins_per_tile
    if spp < 1 or fac < 2 or bpt < 1:
        raise CodedValueError("invalid pyramid knobs", code="invalid_arguments")
    return spp, fac, bpt


def sanitize_pcm(arr: np.ndarray) -> np.ndarray:
    """NaN -> 0 and +/-inf -> +/-1 (full scale), shared by the envelope and deep-zoom min/max."""
    return np.nan_to_num(arr, nan=0.0, posinf=1.0, neginf=-1.0)


def _spool_file(spool_dir: Path) -> IO[bytes]:
    # Never the system temp directory: it is often RAM.
    return tempfile.SpooledTemporaryFile(
        max_size=SPOOL_RAM_BYTES, dir=str(spool_dir), prefix=".", suffix=".tmp"
    )


@dataclass
class _Level:
    spp: int
    data: IO[bytes]  # quantized <i2 (min, max, rms)
    pending: Stats  # not folded into the next level yet
    bins: int = 0


class LevelSpool:
    """Every level of one pyramid, fed level-0 statistics in order.

    Closing frees the spool files. A level is created once the one below holds
    more than ``bins_per_tile`` bins.
    """

    def __init__(
        self,
        channels: int,
        *,
        spool_dir: Path,
        base_spp: int | None = None,
        factor: int | None = None,
        bins_per_tile: int | None = None,
    ) -> None:
        self.base_spp, self.factor, self.bins_per_tile = knobs(base_spp, factor, bins_per_tile)
        self.channels = channels
        self.total_frames = 0
        self._spool_dir = spool_dir
        self._files = contextlib.ExitStack()
        self.levels: list[_Level] = []
        self._add_level(self.base_spp)

    def __enter__(self) -> LevelSpool:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        self._files.close()

    def _add_level(self, spp: int) -> None:
        data = self._files.enter_context(_spool_file(self._spool_dir))
        self.levels.append(_Level(spp, data, _no_stats()))

    def add(self, stats: Stats, frames: int) -> None:
        """Append level-0 bins covering *frames*. A short tail bin must be in the last call."""
        self.total_frames += frames
        self._walk(stats, last=False)

    def finish(self) -> None:
        """Fold each level's short last group and rewind the spools."""
        self._walk(_no_stats(), last=True)
        for level in self.levels:
            level.data.seek(0)

    def _walk(self, stats: Stats, *, last: bool) -> None:
        """Append *stats* to level 0 and carry whole groups up the levels."""
        index = 0
        while True:
            level = self.levels[index]
            n_bins = len(stats[0])
            if n_bins:
                frames = min(self.total_frames - level.bins * level.spp, n_bins * level.spp)
                counts = bin_counts(n_bins, level.spp, frames, self.channels)
                level.data.write(quantize(*stats, counts).astype(BIN_DTYPE, copy=False).tobytes())
                level.bins += n_bins
                if len(level.pending[0]):
                    mn, mx, sumsq = (
                        np.concatenate(pair) for pair in zip(level.pending, stats, strict=True)
                    )
                    level.pending = mn, mx, sumsq
                else:
                    level.pending = stats
            # ``pending`` still holds every bin here, so folding starts at bin 0.
            if level.bins <= self.bins_per_tile:
                return
            held = len(level.pending[0])
            whole = held if last else held - held % self.factor
            if not whole and not last:
                return
            mn, mx, sumsq = level.pending
            stats = reduce_bins(mn[:whole], mx[:whole], sumsq[:whole], self.factor)
            # Copies: a slice would keep the whole block alive on every level.
            level.pending = mn[whole:].copy(), mx[whole:].copy(), sumsq[whole:].copy()
            if index + 1 == len(self.levels):
                self._add_level(level.spp * self.factor)
            index += 1


def _level0(chunks: Iterable[np.ndarray], spool: LevelSpool) -> None:
    """Cut *chunks* into ``base_spp``-frame bins (the remainder carries) and feed *spool*."""
    channels, spp = spool.channels, spool.base_spp
    carry = np.zeros((0, channels), dtype=np.float32)
    batch: list[Stats] = []
    held = 0

    def flush() -> None:
        nonlocal held
        if held:
            mn, mx, sumsq = (np.concatenate(parts) for parts in zip(*batch, strict=True))
            spool.add((mn, mx, sumsq), held * spp)
            batch.clear()
            held = 0

    for chunk in chunks:
        arr = np.asarray(chunk, dtype=np.float32)
        if arr.ndim == 1 and channels == 1:
            arr = arr.reshape(-1, 1)
        if arr.ndim != 2 or arr.shape[1] != channels:
            raise CodedValueError(
                f"chunk shape {arr.shape} does not match {channels} channel(s)",
                code="invalid_arguments",
            )
        if not len(arr):
            continue
        arr = sanitize_pcm(arr)
        buf = np.concatenate([carry, arr]) if len(carry) else arr
        n_full = len(buf) // spp
        if n_full:
            body = buf[: n_full * spp].reshape(n_full, spp * channels)
            wide = body.astype(np.float64)
            batch.append((body.min(axis=1), body.max(axis=1), np.einsum("ij,ij->i", wide, wide)))
            held += n_full
            if held >= FOLD_BINS:
                flush()
        carry = buf[n_full * spp :].copy()
    flush()
    if len(carry):
        tail = carry.reshape(-1)
        wide_tail = tail.astype(np.float64)
        stats = (
            np.array([tail.min()], dtype=np.float32),
            np.array([tail.max()], dtype=np.float32),
            np.array([float(np.dot(wide_tail, wide_tail))]),
        )
        spool.add(stats, len(carry))


def spool_levels(
    chunks: Iterable[np.ndarray],
    *,
    sample_rate: int,
    channels: int,
    spool_dir: Path,
    base_spp: int | None = None,
    factor: int | None = None,
    bins_per_tile: int | None = None,
) -> LevelSpool:
    """Reduce float32 ``(frames, channels)`` chunks to a finished ``LevelSpool``.

    min/max run over frames x channels and RMS over every sample. Empty input
    gives one level with 0 bins. *spool_dir* must exist. The caller closes the
    result; on an error the spools are closed here.
    """
    if sample_rate < 1 or channels < 1:
        raise CodedValueError("sample_rate and channels must be >= 1", code="invalid_arguments")
    spool = LevelSpool(
        channels,
        spool_dir=spool_dir,
        base_spp=base_spp,
        factor=factor,
        bins_per_tile=bins_per_tile,
    )
    try:
        _level0(chunks, spool)
        spool.finish()
    except BaseException:
        spool.close()
        raise
    return spool
