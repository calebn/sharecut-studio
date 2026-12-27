"""Random-access mono sample sources for de-bleed, so long episodes need not live in RAM (#6501).

De-bleed kernels read audio through :class:`Samples`: anything with a ``size`` and a slice read
that returns a NumPy array. A NumPy array already is one, so a 2 s test, a 24 s block and a
multi-hour episode share one code path and only the storage behind ``Allocate`` differs.
"""

from __future__ import annotations

import contextlib
import errno
import io
import tempfile
import threading
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from types import TracebackType
from typing import Any, NoReturn, Protocol, cast

import numpy as np

from podcast_mcp.engines.ungated_audio import mono_chunks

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


def _refuse_array_conversion(owner: object) -> NoReturn:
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
        _refuse_array_conversion(self)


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
        _refuse_array_conversion(self)


class _ScratchArray:
    """One mono array in an unbuffered scratch file, read and written by slice.

    Reads and writes are ``seek`` plus ``readinto``/``write`` loops. A memory map would
    count every touched page as resident, and a full disk would end the process with a
    signal instead of raising ``OSError``.
    """

    def __init__(self, file: io.RawIOBase, size: int, dtype: np.dtype[Any] | type) -> None:
        self._file = file
        self._size = size
        self._dtype = np.dtype(dtype)
        self._lock = threading.Lock()  # one file position, read from pool threads

    @property
    def size(self) -> int:
        return self._size

    def _span(self, key: slice) -> tuple[int, int]:
        if not isinstance(key, slice) or key.step not in (None, 1):
            raise TypeError("scratch samples are read and written by unit-step slice")
        start, stop, _ = key.indices(self._size)
        return start, max(start, stop)

    def __getitem__(self, key: slice) -> np.ndarray:
        start, stop = self._span(key)
        out = np.empty(stop - start, dtype=self._dtype)
        view = memoryview(out).cast("B")
        with self._lock:
            self._file.seek(start * self._dtype.itemsize)
            done = 0
            while done < len(view):
                got = self._file.readinto(view[done:])
                if not got:
                    raise OSError(errno.EIO, "The temporary audio file ended early")
                done += got
        return out

    def __setitem__(self, key: slice, value: np.ndarray) -> None:
        start, stop = self._span(key)
        data = np.broadcast_to(np.asarray(value, dtype=self._dtype), (stop - start,))
        view = memoryview(np.ascontiguousarray(data)).cast("B")
        with self._lock:
            self._file.seek(start * self._dtype.itemsize)
            done = 0
            while done < len(view):
                done += self._file.write(view[done:]) or 0

    def close(self) -> None:
        self._file.close()

    def __array__(self, *_: object, **__: object) -> np.ndarray:
        _refuse_array_conversion(self)


class SampleScratch:
    """Owner of the temporary files that hold full-length audio while de-bleed runs.

    The files live in ``directory`` (the project's own volume, where the outputs go), have no
    name on disk and vanish when closed or when the process dies.
    """

    def __init__(self, directory: Path) -> None:
        self._directory = directory
        self._arrays: list[_ScratchArray] = []

    def __enter__(self) -> SampleScratch:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        for array in self._arrays:
            array.close()
        self._arrays.clear()

    def release(self, samples: object) -> None:
        """Close ``samples`` early when backed by this scratch, returning its disk blocks."""
        if not isinstance(samples, _ScratchArray):
            return
        with contextlib.suppress(ValueError):
            self._arrays.remove(samples)
        samples.close()

    def _open(self) -> io.RawIOBase:
        return cast(io.RawIOBase, tempfile.TemporaryFile(dir=self._directory, buffering=0))

    def adopt(self, file: io.RawIOBase, size: int, dtype: np.dtype[Any] | type) -> _ScratchArray:
        """Read ``size`` samples from the start of ``file``; the scratch closes it on exit."""
        array = _ScratchArray(file, size, dtype)
        self._arrays.append(array)
        return array

    def keep_only(self, arrays: Iterable[Samples]) -> None:
        """Close, and so free, every owned array that none of ``arrays`` is or views."""
        ids = set()
        for kept in arrays:
            while isinstance(kept, SampleView):
                kept = kept.base
            ids.add(id(kept))
        for array in self._arrays:
            if id(array) not in ids:
                array.close()
        self._arrays = [a for a in self._arrays if id(a) in ids]

    def allocate(self, size: int, dtype: np.dtype[Any] | type) -> MutableSamples:
        """Zeroed samples on disk: the file is sparse until written."""
        file = self._open()
        try:
            file.truncate(size * np.dtype(dtype).itemsize)
        except BaseException:
            file.close()
            raise
        return self.adopt(file, size, dtype)

    def decode(self, path: Path, sample_rate: int) -> MutableSamples:
        """:func:`mono_chunks` of ``path``, written straight into scratch as float32."""
        file = self._open()
        try:
            total = 0
            with contextlib.closing(mono_chunks(path, sample_rate=sample_rate)) as chunks:
                for chunk in chunks:
                    data = memoryview(np.ascontiguousarray(chunk, dtype=np.float32)).cast("B")
                    written = 0
                    while written < len(data):
                        written += file.write(data[written:]) or 0
                    total += chunk.size
        except BaseException:
            file.close()
            raise
        return self.adopt(file, total, np.float32)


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
