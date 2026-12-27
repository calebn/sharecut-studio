"""The whole fragments of the host's camera video and their times (#6042).

A fragmented MP4 plays up to its last whole fragment (a ``moof`` box and its ``mdat``), however
the file ended. The page records the camera alone, so the first track is the only one.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from podcast_mcp.services.record.video_upload_caps import VIDEO_DURATION_MAX_SEC

#: What the page records into one fragment. It stands in for a time that can't be read.
FRAGMENT_SEC = 2.0
_MAX_INDEX_BYTES = 1024**2


@dataclass(frozen=True)
class Fragment:
    """Bytes ``offset`` to ``end`` of the file, which play from ``start_sec`` to ``end_sec``."""

    offset: int
    end: int
    start_sec: float
    end_sec: float


@dataclass(frozen=True)
class _Track:
    ticks_per_sec: int = 0
    sample_ticks: int = 0


def _uint(data: bytes, at: int, size: int = 4) -> int:
    return int.from_bytes(data[at : at + size], "big")


def _boxes(data: bytes, kind: bytes) -> Iterator[bytes]:
    """What stands in each *kind* box right inside *data*."""
    at = 0
    while at + 8 <= len(data):
        length, head = _uint(data, at), 8
        if length == 1:
            length, head = _uint(data, at + 8, 8), 16
        if length < head:
            return
        if data[at + 4 : at + 8] == kind:
            yield data[at + head : at + length]
        at += length


def _inside(data: bytes, *path: bytes) -> bytes:
    """What stands in the first box down *path*; empty when there is none."""
    for kind in path:
        data = next(_boxes(data, kind), b"")
    return data


def _track(moov: bytes) -> _Track:
    mdhd = _inside(moov, b"trak", b"mdia", b"mdhd")
    return _Track(
        ticks_per_sec=_uint(mdhd, 20 if mdhd[:1] == b"\1" else 12),
        sample_ticks=_uint(_inside(moov, b"mvex", b"trex"), 12),
    )


def _run_ticks(trun: bytes, sample_ticks: int) -> int:
    flags, samples = _uint(trun, 1, 3), _uint(trun, 4)
    if not flags & 0x100:
        return samples * sample_ticks
    first = 8 + (4 if flags & 0x1 else 0) + (4 if flags & 0x4 else 0)
    step = 4 * sum(bool(flags & field) for field in (0x100, 0x200, 0x400, 0x800))
    return sum(_uint(trun, at) for at in range(first, len(trun), step)[:samples])


def _times(moof: bytes, track: _Track, after_sec: float) -> tuple[float, float]:
    """When a fragment starts and ends; right after *after_sec* when it doesn't say."""
    traf = _inside(moof, b"traf")
    tfhd, tfdt = _inside(traf, b"tfhd"), _inside(traf, b"tfdt")
    if not tfdt or not track.ticks_per_sec:
        return after_sec, after_sec + FRAGMENT_SEC
    flags = _uint(tfhd, 1, 3)
    at = 8 + (8 if flags & 0x1 else 0) + (4 if flags & 0x2 else 0)
    sample_ticks = _uint(tfhd, at) if flags & 0x8 else track.sample_ticks
    ticks = sum(_run_ticks(trun, sample_ticks) for trun in _boxes(traf, b"trun"))
    start = _uint(tfdt, 4, 8 if tfdt[:1] == b"\1" else 4) / track.ticks_per_sec
    return start, start + (ticks / track.ticks_per_sec or FRAGMENT_SEC)


def _top_boxes(handle: BinaryIO, size: int) -> Iterator[tuple[bytes, int, bytes]]:
    """The kind and the end of each whole box of the file, and what an index box says."""
    at = 0
    while at + 8 <= size:
        handle.seek(at)
        head = handle.read(16)
        length, body = _uint(head, 0), 8
        if length == 1:
            length, body = _uint(head, 8, 8), 16
        if length < body or at + length > size:
            return
        kind = head[4:8]
        said = b""
        if kind in {b"moov", b"moof"}:
            handle.seek(at + body)
            said = handle.read(min(length - body, _MAX_INDEX_BYTES))
        at += length
        yield kind, at, said


def whole_fragments(path: Path) -> list[Fragment]:
    """The whole fragments of a file, in order; bytes between two of them go with the second."""
    found: list[Fragment] = []
    track = _Track()
    offset = 0
    moof: bytes | None = None
    with path.open("rb") as handle:
        for kind, end, said in _top_boxes(handle, path.stat().st_size):
            if kind == b"mdat" and moof is not None:
                start, stop = _times(moof, track, found[-1].end_sec if found else 0.0)
                found.append(Fragment(offset, end, start, stop))
                offset = end
            elif kind == b"moov":
                track = _track(said)
            if kind != b"moof" and not found:
                offset = end
            moof = said if kind == b"moof" else None
    return found


def length_sec(fragments: list[Fragment]) -> float:
    """From the first to the last picture, for the ledger.

    One fragment alone can be longer than the ledger takes, when the computer slept in it: it
    counts for what is recorded into one.
    """
    if not fragments:
        return FRAGMENT_SEC
    length = max(fragment.end_sec for fragment in fragments) - fragments[0].start_sec
    return length if 0 < length <= VIDEO_DURATION_MAX_SEC else FRAGMENT_SEC


def fitting(fragments: list[Fragment]) -> int:
    """How many of them, from the first on, fit into one segment of the ledger; at least one."""
    until = fragments[0].start_sec + VIDEO_DURATION_MAX_SEC
    later = (at for at, item in enumerate(fragments) if at and item.end_sec > until)
    return next(later, len(fragments))


__all__ = ["FRAGMENT_SEC", "Fragment", "fitting", "length_sec", "whole_fragments"]
