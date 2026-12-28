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
import json
import logging
import os
import shutil
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import IO, Any, get_args

import numpy as np

from podcast_mcp.engines.debleed_envelope import PairBleedCoupling
from podcast_mcp.engines.debleed_hybrid import HybridDebleedConfig, HybridRegime
from podcast_mcp.engines.debleed_samples import COPY_CHUNK, Allocate, MutableSamples, iter_spans
from podcast_mcp.engines.decoded_source import SPILL_HEADROOM_BYTES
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
_RELEASE_ON_SAVE: ContextVar[Callable[[MutableSamples], None] | None] = ContextVar(
    "debleed_stage_release_on_save", default=None
)


@contextmanager
def release_stage_tracks(release: Callable[[MutableSamples], None]) -> Iterator[None]:
    """Release each track's scratch backing as ``save_stage`` finishes copying it."""
    token = _RELEASE_ON_SAVE.set(release)
    try:
        yield
    finally:
        _RELEASE_ON_SAVE.reset(token)


Pair = tuple[str, str]


@dataclass(frozen=True)
class HybridStage:
    """Everything room tone and the writer take from Stages 1 and 2."""

    tracks: Mapping[str, MutableSamples]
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


def save_stage(folder: Path, key: str, stage: HybridStage, poll: Callable[[], None]) -> None:
    """Replace the stored stage with ``stage``; keep nothing when the disk cannot take it."""
    drop_stage(folder)
    ids = list(stage.tracks)
    if not ids:
        return
    total = stage.tracks[ids[0]].size
    size = len(ids) * total * _DTYPE.itemsize
    if any(t.size != total or t[0:0].dtype != np.float32 for t in stage.tracks.values()):
        log.warning("de-bleed stage not kept: the tracks are not float32 of one length")
        return
    release = _RELEASE_ON_SAVE.get()

    def write(handle: IO[bytes]) -> None:
        digest = hashlib.blake2b(digest_size=_DIGEST_BYTES)

        def put(data: bytes | memoryview) -> None:
            digest.update(data)
            handle.write(data)

        for tid in ids:
            track = stage.tracks[tid]
            for lo, hi in iter_spans(total, COPY_CHUNK):
                poll()
                put(np.ascontiguousarray(track[lo:hi], dtype=_DTYPE).data)
            if release is not None:
                release(track)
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

    extra_bytes = size // len(ids) if release is not None else size
    try:
        if shutil.disk_usage(folder).free < extra_bytes + SPILL_HEADROOM_BYTES:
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


def load_stage(
    folder: Path,
    key: str,
    track_ids: Sequence[str],
    total_samples: int,
    allocate: Allocate,
    poll: Callable[[], None],
) -> HybridStage | None:
    """The stored stage copied into ``allocate``, or ``None`` when it is not whole and for ``key``.

    The copy is private because room-tone replacement writes into the tracks.
    """
    try:
        with open(folder / STAGE_NAME, "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            trailer = _read_trailer(handle, size)
            if (
                trailer is None
                or trailer["format"] != _FORMAT
                or trailer["key"] != key
                or trailer["ids"] != list(track_ids)
                or trailer["total"] != total_samples
                or trailer["regime"] not in get_args(HybridRegime)
            ):
                return None
            couplings = {
                (pair[0], pair[1]): PairBleedCoupling(**fields)
                for pair, fields in trailer["couplings"]
            }
            if not _intact(handle, size, poll):
                log.warning("de-bleed stage in %s is damaged; running in full", folder)
                return None
            handle.seek(0)
            tracks: dict[str, MutableSamples] = {}
            for tid in track_ids:
                out = tracks[tid] = allocate(total_samples, np.float32)
                for lo, hi in iter_spans(total_samples, COPY_CHUNK):
                    poll()
                    data = handle.read((hi - lo) * _DTYPE.itemsize)
                    out[lo:hi] = np.frombuffer(data, dtype=_DTYPE)
            return HybridStage(tracks, couplings, trailer["regime"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError):
        log.warning("de-bleed stage in %s not read; running in full", folder, exc_info=True)
        return None


def _intact(handle: IO[bytes], size: int, poll: Callable[[], None]) -> bool:
    """Whether the file still matches its digest, checked before any of it is copied."""
    handle.seek(0)
    digest = hashlib.blake2b(digest_size=_DIGEST_BYTES)
    for lo, hi in iter_spans(size - _DIGEST_BYTES, COPY_CHUNK * _DTYPE.itemsize):
        poll()
        digest.update(handle.read(hi - lo))
    return handle.read(_DIGEST_BYTES) == digest.digest()


def _read_trailer(handle: IO[bytes], size: int) -> dict[str, Any] | None:
    """The trailer when the file is exactly the samples it describes plus itself."""
    if size < _FOOTER_BYTES:
        return None
    handle.seek(size - _FOOTER_BYTES)
    length = int.from_bytes(handle.read(_LENGTH_BYTES), "little")
    samples = size - _FOOTER_BYTES - length
    if not 0 < length <= _MAX_TRAILER or samples < 0:
        return None
    handle.seek(samples)
    trailer = json.loads(handle.read(length))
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
    with contextlib.suppress(OSError):
        for temp in folder.glob(f".{STAGE_NAME}.*.tmp"):
            with contextlib.suppress(OSError):
                if time.time() - temp.stat().st_mtime > _STALE_TEMP_SEC:
                    temp.unlink()
