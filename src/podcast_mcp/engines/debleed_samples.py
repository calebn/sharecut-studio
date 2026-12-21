"""Random-access mono sample sources for de-bleed, so long episodes need not live in RAM (#6501).

De-bleed kernels read audio through :class:`Samples`: anything with a ``size`` and a slice read
that returns a NumPy array. A NumPy array already is one, so a 2 s test, a 24 s block and a
multi-hour episode share one code path and only the storage behind ``Allocate`` differs.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, NoReturn, Protocol

import numpy as np

COPY_CHUNK = 1 << 20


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
    """``base[offset : offset + size]`` as float32, zero where that range leaves ``base``."""

    base: Samples
    offset: int
    size: int

    def __getitem__(self, key: slice) -> np.ndarray:
        start, stop, _ = key.indices(self.size)
        stop = max(start, stop)
        out = np.zeros(stop - start, dtype=np.float32)
        lo = max(start + self.offset, 0)
        hi = min(stop + self.offset, self.base.size)
        if hi > lo:
            out[lo - start - self.offset : hi - start - self.offset] = self.base[lo:hi]
        return out

    def __array__(self, *_: object, **__: object) -> np.ndarray:
        refuse_array_conversion(self)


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
