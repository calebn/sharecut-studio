"""The de-bleed audio from just before room-tone replacement, kept in one file between two runs.

A run whose transcripts are not reconciled yet stores what Stages 1 and 2 left behind, so the
run that adds room tone starts from there. This module alone knows the file's name and layout:
each track's float32 samples in order, a JSON trailer, the trailer's length as 8 bytes, then a
digest of everything before it.
Storing is optional: a file that is missing, damaged or made from other inputs only costs a
full run.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import logging
import os
import shutil
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import IO, Any, cast, get_args

import numpy as np

from podcast_mcp.engines.debleed_disk import FILE_ROUNDING_BYTES
from podcast_mcp.engines.debleed_envelope import PairBleedCoupling
from podcast_mcp.engines.debleed_hybrid import HybridDebleedConfig, HybridRegime
from podcast_mcp.engines.debleed_samples import (
    COPY_CHUNK,
    Samples,
    SampleScratch,
    SampleView,
    iter_spans,
)
from podcast_mcp.engines.ungated_audio import ffmpeg_build_id
from podcast_mcp.util.atomic_file import atomic_write

log = logging.getLogger(__name__)

STAGE_NAME = "hybrid_stage.f32"
_FORMAT = 1
_DTYPE = np.dtype("<f4")
_LENGTH_BYTES = 8
_DIGEST_BYTES = 16
_FOOTER_BYTES = _LENGTH_BYTES + _DIGEST_BYTES
_MAX_TRAILER = 1 << 22
_STALE_TEMP_SEC = 600.0

Pair = tuple[str, str]


@dataclass(frozen=True)
class HybridStage:
    """Everything room tone and the writer take from Stages 1 and 2."""

    tracks: Mapping[str, Samples]
    couplings: Mapping[Pair, PairBleedCoupling]
    stage2_regime: HybridRegime


def stage_key(
    cfg: HybridDebleedConfig,
    sample_rate: int,
    tracks: Sequence[tuple[str, str, int]],
    *,
    engine_rev: int,
) -> str | None:
    """Digest of all that Stages 1 and 2 depend on, or ``None`` when FFmpeg cannot be named.

    ``tracks`` is ``(track id, recording sha256, timeline start sample)`` in run order. Words,
    room-tone beds and reconcile state are left out: they only reach room tone.
    """
    try:
        decoder = ffmpeg_build_id()
    except (OSError, RuntimeError):
        log.debug("de-bleed stage not used: FFmpeg has no build id", exc_info=True)
        return None
    payload = [_FORMAT, engine_rev, sample_rate, asdict(cfg), list(tracks), decoder, np.__version__]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def save_stage(
    folder: Path,
    key: str,
    stage: HybridStage,
    poll: Callable[[], None],
    next_run_bytes: int,
    keep_only: Callable[[Iterable[Samples]], None],
) -> None:
    """Replace the stored stage with ``stage``; keep nothing when the disk cannot take it.

    The stage is kept only when the disk also has ``next_run_bytes`` free for the run that
    reads it. ``keep_only`` frees each track's scratch once that track is written, so the
    caller must not read ``stage.tracks`` afterwards. A track held in RAM frees nothing, so
    its copy in the file counts on top of ``next_run_bytes``.
    """
    drop_stage(folder)
    ids = list(stage.tracks)
    if not ids:
        return
    total = stage.tracks[ids[0]].size
    if any(t.size != total or t[0:0].dtype != np.float32 for t in stage.tracks.values()):
        log.warning("de-bleed stage not kept: the tracks are not float32 of one length")
        return

    def write(handle: IO[bytes]) -> None:
        digest = hashlib.blake2b(digest_size=_DIGEST_BYTES)

        def put(data: bytes | memoryview) -> None:
            digest.update(data)
            handle.write(data)

        for tid in ids:
            for lo, hi in iter_spans(total, COPY_CHUNK):
                poll()
                put(np.ascontiguousarray(stage.tracks[tid][lo:hi], dtype=_DTYPE).data)
            handle.flush()
            keep_only(stage.tracks[later] for later in ids[ids.index(tid) + 1 :])
        trailer = json.dumps(
            {
                "format": _FORMAT,
                "key": key,
                "ids": ids,
                "total": total,
                "couplings": [
                    [list(pair), _plain(coupling)] for pair, coupling in stage.couplings.items()
                ],
                "regime": stage.stage2_regime,
            }
        ).encode()
        put(trailer)
        put(len(trailer).to_bytes(_LENGTH_BYTES, "little"))
        handle.write(digest.digest())

    try:
        in_ram = sum(t.size for t in stage.tracks.values() if isinstance(t, np.ndarray))
        left_over = in_ram * _DTYPE.itemsize + FILE_ROUNDING_BYTES  # and the trailer
        one_track = total * _DTYPE.itemsize + FILE_ROUNDING_BYTES
        if shutil.disk_usage(folder).free < max(next_run_bytes + left_over, one_track):
            log.info("de-bleed stage not kept: too little free space near %s", folder)
            return
        atomic_write(folder / STAGE_NAME, write)
    except OSError:
        log.warning("de-bleed stage not kept in %s", folder, exc_info=True)


def _plain(coupling: PairBleedCoupling) -> dict[str, Any]:
    """The coupling's fields with NumPy scalars turned into JSON's own types."""
    return {
        name: value.item() if isinstance(value, np.generic) else value
        for name, value in asdict(coupling).items()
    }


def open_stage(
    folder: Path,
    key: str,
    track_ids: Sequence[str],
    scratch: SampleScratch,
    poll: Callable[[], None],
) -> HybridStage | None:
    """The stored stage read from its file, or ``None`` when it is not whole and for ``key``.

    The tracks are read-only views of the one handle whose digest was checked, which
    ``scratch`` closes. Nothing is copied.
    """
    handle: io.RawIOBase | None = None
    try:
        handle = cast(io.RawIOBase, open(folder / STAGE_NAME, "rb", buffering=0))  # noqa: SIM115
        size = os.fstat(handle.fileno()).st_size
        trailer = _read_trailer(handle, size)
        if (
            trailer is None
            or trailer["format"] != _FORMAT
            or trailer["key"] != key
            or trailer["ids"] != list(track_ids)
            or trailer["regime"] not in get_args(HybridRegime)
        ):
            return None
        couplings = {
            (pair[0], pair[1]): PairBleedCoupling(**fields) for pair, fields in trailer["couplings"]
        }
        if not _intact(handle, size, poll):
            log.warning("de-bleed stage in %s is damaged; running in full", folder)
            return None
        total = trailer["total"]
        whole = scratch.adopt(handle, len(track_ids) * total, _DTYPE)
        handle = None
        tracks = {tid: SampleView(whole, i * total, total) for i, tid in enumerate(track_ids)}
        return HybridStage(tracks, couplings, trailer["regime"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError):
        log.warning("de-bleed stage in %s not read; running in full", folder, exc_info=True)
        return None
    finally:
        if handle is not None:
            handle.close()


def _read(handle: io.RawIOBase, count: int) -> bytes:
    """``count`` bytes from an unbuffered ``handle``, fewer only at the end of the file."""
    parts: list[bytes] = []
    while count > 0 and (part := handle.read(count)):
        parts.append(part)
        count -= len(part)
    return parts[0] if len(parts) == 1 else b"".join(parts)


def _intact(handle: io.RawIOBase, size: int, poll: Callable[[], None]) -> bool:
    """Whether the file still matches its digest, checked before any of it is used."""
    handle.seek(0)
    digest = hashlib.blake2b(digest_size=_DIGEST_BYTES)
    for lo, hi in iter_spans(size - _DIGEST_BYTES, COPY_CHUNK * _DTYPE.itemsize):
        poll()
        digest.update(_read(handle, hi - lo))
    return _read(handle, _DIGEST_BYTES) == digest.digest()


def _read_trailer(handle: io.RawIOBase, size: int) -> dict[str, Any] | None:
    """The trailer when the file is exactly the samples it describes plus itself."""
    if size < _FOOTER_BYTES:
        return None
    handle.seek(size - _FOOTER_BYTES)
    length = int.from_bytes(_read(handle, _LENGTH_BYTES), "little")
    samples = size - _FOOTER_BYTES - length
    if not 0 < length <= _MAX_TRAILER or samples < 0:
        return None
    handle.seek(samples)
    trailer = json.loads(_read(handle, length))
    if not isinstance(trailer, dict):
        return None
    if samples != len(trailer["ids"]) * trailer["total"] * _DTYPE.itemsize:
        return None
    return trailer


def drop_stage(folder: Path) -> None:
    """Remove the stored stage and any temporary file a killed save left.

    A file that cannot be removed now is tried again by the next call.
    """
    with contextlib.suppress(OSError):
        (folder / STAGE_NAME).unlink()
    sweep_stale_temps(folder)


def sweep_stale_temps(folder: Path) -> None:
    """Remove the temporary files of saves that were killed."""
    with contextlib.suppress(OSError):
        for temp in folder.glob(f".{STAGE_NAME}.*.tmp"):
            with contextlib.suppress(OSError):
                if time.time() - temp.stat().st_mtime > _STALE_TEMP_SEC:
                    temp.unlink()
