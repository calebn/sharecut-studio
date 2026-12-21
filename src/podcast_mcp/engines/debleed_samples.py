"""Random-access mono sample sources for de-bleed, so long episodes need not live in RAM (#6501).

De-bleed kernels read audio through :class:`Samples`: anything with a ``size`` and a slice read
that returns a NumPy array. A NumPy array already is one, so a 2 s test, a 24 s block and a
multi-hour episode share one code path and only the storage behind ``Allocate`` differs.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import pairwise
from typing import Any, NoReturn, Protocol

import numpy as np

COPY_CHUNK = 1 << 20
FRAME_CHUNK = 6000


class Samples(Protocol):
    """Read-only mono audio addressed by sample index."""

    @property
    def size(self) -> int: ...

    def __getitem__(self, key: slice) -> np.ndarray: ...


class MutableSamples(Samples, Protocol):
    """:class:`Samples` that also accepts slice writes."""

    def __setitem__(self, key: slice, value: np.ndarray) -> None: ...


Allocate = Callable[[int, np.dtype[Any] | type], MutableSamples]


def in_memory(size: int, dtype: np.dtype[Any] | type) -> np.ndarray:
    """Allocate zeroed samples in RAM."""
    return np.zeros(size, dtype=dtype)


def refuse_array_conversion(owner: object) -> NoReturn:
    """Raise for ``np.asarray(owner)``, which would otherwise return a 0-d object array.

    ``np.asarray(x).size`` is how kernels used to read a length, so a silent conversion would
    report 1 and hide the mistake.
    """
    raise TypeError(f"{type(owner).__name__} is read by slice; np.asarray would load all of it")


@dataclass(frozen=True)
class SampleView:
    """``base[offset : offset + size]``, zero where that range leaves ``base``."""

    base: Samples
    offset: int
    size: int

    def __getitem__(self, key: slice) -> np.ndarray:
        start, stop, _ = key.indices(self.size)
        stop = max(start, stop)
        lo = max(start + self.offset, 0)
        hi = min(stop + self.offset, self.base.size)
        if hi <= lo:
            return np.zeros(stop - start, dtype=np.float32)
        read = self.base[lo:hi]
        out = np.zeros(stop - start, dtype=read.dtype)
        out[lo - start - self.offset : hi - start - self.offset] = read
        return out

    def __array__(self, *_: object, **__: object) -> np.ndarray:
        refuse_array_conversion(self)


@dataclass(frozen=True)
class FrameRepeat:
    """``np.repeat(frames, hop)`` as float64, cut or zero-padded to ``size`` samples, read lazily."""

    frames: np.ndarray
    hop: int
    size: int

    def __getitem__(self, key: slice) -> np.ndarray:
        start, stop, _ = key.indices(self.size)
        stop = max(start, stop)
        first = start // self.hop
        last = min(self.frames.size, -(-stop // self.hop))
        rep = np.repeat(self.frames[first:last].astype(np.float64), self.hop)
        out = np.zeros(stop - start, dtype=np.float64)
        part = rep[start - first * self.hop : stop - first * self.hop]
        out[: part.size] = part
        return out

    def __array__(self, *_: object, **__: object) -> np.ndarray:
        refuse_array_conversion(self)


def read_edge_padded(samples: Samples, lo: int, hi: int) -> np.ndarray:
    """Read ``[lo, hi)`` as float64, repeating the first and last sample outside ``[0, size)``.

    ``[lo, hi)`` must overlap the samples, which every centered analysis window does.
    """
    a = max(lo, 0)
    b = min(hi, samples.size)
    chunk = np.asarray(samples[a:b], dtype=np.float64)
    if a == lo and b == hi:
        return chunk
    return np.pad(chunk, (a - lo, hi - b), mode="edge")


def copy_float32(samples: Samples, allocate: Allocate) -> MutableSamples:
    """Copy ``samples`` into float32 storage from ``allocate``, one chunk at a time."""
    out = allocate(samples.size, np.float32)
    for lo, hi in iter_spans(samples.size, COPY_CHUNK):
        out[lo:hi] = np.asarray(samples[lo:hi], dtype=np.float32)
    return out


def iter_spans(size: int, step: int) -> Iterator[tuple[int, int]]:
    """Yield ``(start, stop)`` pairs of at most ``step`` samples that tile ``[0, size)``."""
    for start in range(0, size, step):
        yield start, min(size, start + step)


def merged_spans(size: int, step: int) -> list[tuple[int, int]]:
    """Like :func:`iter_spans`, but the last span absorbs the remainder.

    Every span has at least ``step`` samples unless ``size`` is smaller, so a chunked row
    reduction never sees a runt, and a single row reduces differently from the same row among many.
    """
    if size <= 0:
        return []
    edges = [i * step for i in range(max(1, size // step))] + [size]
    return list(pairwise(edges))


def head(samples: Samples, n: int) -> Samples:
    """The first ``n`` samples of ``samples``, without a copy when that is all of them."""
    return samples if samples.size == n else SampleView(samples, 0, n)
