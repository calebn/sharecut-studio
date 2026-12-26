from __future__ import annotations

import json
import math
from collections.abc import Iterable
from pathlib import Path

import numpy as np

from podcast_mcp.engines.waveform_levels import BIN_DTYPE, ceil_div
from podcast_mcp.engines.waveform_pyramid import PyramidMeta
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.hashing import short_digest

_MASK_REVISION = "shared-waveform-v1"
_TOLERANCE_SEC = 0.001
_KEPT_MASKS = 8

Bins = list[tuple[int, int]]


def kept_bins(
    spans: Iterable[tuple[float, float]], *, sample_rate: int, total_frames: int, spp: int
) -> Bins:
    out: Bins = []
    for start, end in spans:
        first = math.ceil(start * sample_rate - 1e-6)
        last = math.floor(min(end * sample_rate, total_frames) + 1e-6)
        if end * sample_rate >= total_frames - sample_rate * _TOLERANCE_SEC:
            last = total_frames
        low = ceil_div(max(0, first), spp)
        high = ceil_div(total_frames, spp) if last >= total_frames else last // spp
        if high > low:
            out.append((low, high))
    return out


def masked_key(key: str, bins: Bins, *, total_frames: int, spp: int) -> str:
    if total_frames <= 0 or bins == [(0, ceil_div(total_frames, spp))]:
        return key
    return short_digest(json.dumps([_MASK_REVISION, key, bins]), 20)


def _masked_level(
    level0: np.ndarray, base: np.ndarray, kept: np.ndarray, factor: int
) -> np.ndarray:
    starts = np.arange(0, len(level0), factor)
    counts = np.diff(np.append(starts, len(level0)))
    whole = np.logical_and.reduceat(kept, starts)
    out = np.empty_like(base)
    out[:, 0] = np.minimum.reduceat(level0[:, 0], starts)
    out[:, 1] = np.maximum.reduceat(level0[:, 1], starts)
    squares = np.add.reduceat(level0[:, 2].astype(np.float64) ** 2, starts)
    out[:, 2] = np.round(np.sqrt(squares / counts))
    out[whole] = base[whole]
    return out


def write_masked_pyramid(source: Path, meta: PyramidMeta, bins: Bins, out: Path) -> Path:
    data = bytearray(source.read_bytes())

    def level(index: int) -> np.ndarray:
        found = meta.levels[index]
        return np.frombuffer(
            data, BIN_DTYPE, count=found.bins * 3, offset=found.data_offset
        ).reshape(-1, 3)

    kept = np.zeros(meta.levels[0].bins, dtype=bool)
    for low, high in bins:
        kept[low:high] = True
    level0 = level(0)
    level0[~kept] = 0
    for index in range(1, len(meta.levels)):
        base = level(index)
        base[:] = _masked_level(level0, base.copy(), kept, meta.levels[index].spp // meta.base_spp)
    out.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(out, lambda handle: handle.write(data))
    older = sorted(
        (path for path in out.parent.glob(f"{out.name.split('.')[0]}.*.wfpk") if path != out),
        key=lambda path: file_stamp(path).mtime_ns,
        reverse=True,
    )
    for path in older[_KEPT_MASKS - 1 :]:
        path.unlink(missing_ok=True)
    return out
