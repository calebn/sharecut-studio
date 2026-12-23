"""Level reduction for ``.wfpk`` pyramids: per-bin statistics to int16 bins (``docs/waveform.md``)."""

from __future__ import annotations

import numpy as np

from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.timeline_zoom import (
    base_samples_per_bin,
    bins_per_data_tile,
    level_factor,
)

INT16_FULL_SCALE = 32767
BIN_DTYPE = np.dtype("<i2")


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
