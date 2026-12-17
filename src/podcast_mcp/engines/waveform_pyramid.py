"""``.wfpk`` v1 min/max/RMS peak pyramids for media files (see ``docs/waveform.md``).

A pyramid belongs to one media file. Its key (``media_key``) hashes the
workspace-relative path, size and mtime, so a file on disk is never stale:
changed media gets a new key and a new file. Files live under
``artifacts/peaks/{ref_slug}.{key}.wfpk``.

Layout (little-endian): a 64-byte header, ``level_count`` level entries of
``{u32 spp, u32 bins, u64 data_offset}``, then each level's bins as
``i16 min, i16 max, i16 rms``. Level ``l`` has ``spp = base_spp * factor**l``;
bin ``i`` covers frames ``[i*spp, min((i+1)*spp, total))``. Levels are added
while the coarsest one has more than ``bins_per_tile`` bins.

Build (``build_levels``) is pure numpy over float32 ``(frames, channels)``
chunks; decode (``decode_media``) uses a stdlib WAV fast path and falls back to
``FFmpegEngine.stream_pcm_f32``. Background builds run on a job pool (sized by cores)
keyed by pyramid key (``schedule_pyramid_build``).
"""

from __future__ import annotations

import atexit
import contextlib
import functools
import hashlib
import logging
import os
import re
import shutil
import struct
import threading
import time
import wave
from collections import OrderedDict
from collections.abc import Callable, Generator, Iterable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

import numpy as np

from podcast_mcp.engines.ffmpeg import PCM_STREAM_CHUNK_FRAMES, FFmpegEngine
from podcast_mcp.engines.track_ids import SAFE_TRACK_ID
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.file_locks import hold_shared_file_lock
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.parallel import spare_core_workers
from podcast_mcp.util.process import current_niceness, low_priority
from podcast_mcp.util.progress import progress_task
from podcast_mcp.util.project_state import waveform_lock_path
from podcast_mcp.util.timeline_zoom import (
    base_samples_per_bin,
    bins_per_data_tile,
    level_factor,
    pcm_block_frames,
    waveform_format_version,
)
from podcast_mcp.util.wav import open_wav
from podcast_mcp.util.wav_pcm import decode_integer_pcm
from podcast_mcp.util.workspace_admission import WorkspaceRef, reserve_worker
from podcast_mcp.util.workspace_paths import resolve_within

log = logging.getLogger(__name__)

MAGIC = b"WFPK"
HEADER_BYTES = 64
LEVEL_ENTRY_BYTES = 16
BIN_BYTES = 6
INT16_FULL_SCALE = 32767
TMP_MAX_AGE_SEC = 86_400.0
PYRAMID_LOCK_TIMEOUT_SEC = 30.0
_BUILD_REVISION = 2
# read_pcm_minmax windows are capped at this many contract PCM blocks.
PCM_WINDOW_MAX_BLOCKS = 4

# magic, version, header_bytes, sample_rate, channels, total_frames, base_spp,
# level_factor, level_count, bins_per_tile, bin_bytes, flags, 24 reserved bytes.
HEADER_STRUCT = struct.Struct("<4sHHIIQIHHIHH24x")
LEVEL_STRUCT = struct.Struct("<IIQ")
_BIN_DTYPE = np.dtype("<i2")

_KEY_RE = re.compile(r"^[0-9a-f]{20}$")


@dataclass(frozen=True)
class PyramidLevel:
    spp: int
    bins: int
    data_offset: int


@dataclass(frozen=True)
class PyramidMeta:
    version: int
    header_bytes: int
    sample_rate: int
    channels: int
    total_frames: int
    base_spp: int
    level_factor: int
    bins_per_tile: int
    levels: tuple[PyramidLevel, ...]


# --- Build -------------------------------------------------------------------


def _ceil_div(a: int, b: int) -> int:
    return -(-a // b)


def _bin_counts(n_bins: int, spp: int, total_frames: int, channels: int) -> np.ndarray:
    """Samples per bin (frames x channels); only the tail bin can be short."""
    counts = np.full(n_bins, float(spp * channels), dtype=np.float64)
    if n_bins:
        counts[-1] = float((total_frames - (n_bins - 1) * spp) * channels)
    return counts


def _quantize(mn: np.ndarray, mx: np.ndarray, sumsq: np.ndarray, counts: np.ndarray) -> np.ndarray:
    """int16 ``(bins, 3)``; min floors and max ceils so the envelope never under-reports."""
    out = np.empty((len(mn), 3), dtype=np.int16)
    full = float(INT16_FULL_SCALE)
    out[:, 0] = np.clip(np.floor(mn.astype(np.float64) * full), -full, full)
    out[:, 1] = np.clip(np.ceil(mx.astype(np.float64) * full), -full, full)
    with np.errstate(invalid="ignore", divide="ignore"):
        rms = np.sqrt(sumsq / counts)
    out[:, 2] = np.clip(np.round(np.nan_to_num(rms) * full), 0.0, full)
    return out


def _reduce(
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


def _pyramid_from_level0(
    mn: np.ndarray,
    mx: np.ndarray,
    sumsq: np.ndarray,
    *,
    total_frames: int,
    channels: int,
    base_spp: int,
    factor: int,
    bins_per_tile: int,
) -> list[np.ndarray]:
    spp = base_spp
    levels = [_quantize(mn, mx, sumsq, _bin_counts(len(mn), spp, total_frames, channels))]
    while len(mn) > bins_per_tile:
        mn, mx, sumsq = _reduce(mn, mx, sumsq, factor)
        spp *= factor
        levels.append(_quantize(mn, mx, sumsq, _bin_counts(len(mn), spp, total_frames, channels)))
    return levels


def _knobs(
    base_spp: int | None, factor: int | None, bins_per_tile: int | None
) -> tuple[int, int, int]:
    spp = base_samples_per_bin() if base_spp is None else base_spp
    fac = level_factor() if factor is None else factor
    bpt = bins_per_data_tile() if bins_per_tile is None else bins_per_tile
    if spp < 1 or fac < 2 or bpt < 1:
        raise CodedValueError("invalid pyramid knobs", code="invalid_arguments")
    return spp, fac, bpt


def _sanitize_pcm(arr: np.ndarray) -> np.ndarray:
    """NaN -> 0 and +/-inf -> +/-1 (full scale), shared by the envelope and deep-zoom min/max."""
    return np.nan_to_num(arr, nan=0.0, posinf=1.0, neginf=-1.0)


def build_levels(
    chunks: Iterable[np.ndarray],
    *,
    sample_rate: int,
    channels: int,
    base_spp: int | None = None,
    factor: int | None = None,
    bins_per_tile: int | None = None,
) -> tuple[int, list[np.ndarray]]:
    """Reduce float32 ``(frames, channels)`` chunks to ``(total_frames, levels)``.

    Each level is an int16 ``(bins, 3)`` array of ``(min, max, rms)``. Level 0
    folds ``base_spp``-frame slices (the remainder carries into the next chunk);
    min/max run over frames x channels and RMS over every sample. Empty input
    gives one level with 0 bins.
    """
    if sample_rate < 1 or channels < 1:
        raise CodedValueError("sample_rate and channels must be >= 1", code="invalid_arguments")
    spp, fac, bpt = _knobs(base_spp, factor, bins_per_tile)
    carry = np.zeros((0, channels), dtype=np.float32)
    mins: list[np.ndarray] = []
    maxs: list[np.ndarray] = []
    sums: list[np.ndarray] = []
    total = 0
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
        arr = _sanitize_pcm(arr)
        total += len(arr)
        buf = np.concatenate([carry, arr]) if len(carry) else arr
        n_full = len(buf) // spp
        if n_full:
            body = buf[: n_full * spp].reshape(n_full, spp * channels)
            mins.append(body.min(axis=1))
            maxs.append(body.max(axis=1))
            wide = body.astype(np.float64)
            sums.append(np.einsum("ij,ij->i", wide, wide))
        carry = buf[n_full * spp :].copy()
    if len(carry):
        tail = carry.reshape(-1)
        mins.append(np.array([tail.min()], dtype=np.float32))
        maxs.append(np.array([tail.max()], dtype=np.float32))
        wide_tail = tail.astype(np.float64)
        sums.append(np.array([float(np.dot(wide_tail, wide_tail))]))
    if not mins:
        return 0, [np.zeros((0, 3), dtype=np.int16)]
    levels = _pyramid_from_level0(
        np.concatenate(mins),
        np.concatenate(maxs),
        np.concatenate(sums),
        total_frames=total,
        channels=channels,
        base_spp=spp,
        factor=fac,
        bins_per_tile=bpt,
    )
    return total, levels


def write_pyramid(
    out: Path,
    *,
    sample_rate: int,
    channels: int,
    total_frames: int,
    levels: list[np.ndarray],
    base_spp: int | None = None,
    factor: int | None = None,
    bins_per_tile: int | None = None,
) -> Path:
    """Serialize *levels* (from ``build_levels``) to a ``.wfpk`` file atomically."""
    spp, fac, bpt = _knobs(base_spp, factor, bins_per_tile)
    if not levels:
        raise CodedValueError("a pyramid needs at least one level", code="invalid_arguments")
    header_bytes = HEADER_BYTES + LEVEL_ENTRY_BYTES * len(levels)
    header = HEADER_STRUCT.pack(
        MAGIC,
        waveform_format_version(),
        header_bytes,
        sample_rate,
        channels,
        total_frames,
        spp,
        fac,
        len(levels),
        bpt,
        BIN_BYTES,
        0,
    )
    table = bytearray()
    offset = header_bytes
    level_spp = spp
    for level in levels:
        if level.ndim != 2 or level.shape[1] != 3:
            raise CodedValueError("each level must be a (bins, 3) array", code="invalid_arguments")
        if len(level) != _ceil_div(total_frames, level_spp):
            raise CodedValueError(
                "level bin count does not match total_frames", code="invalid_arguments"
            )
        table += LEVEL_STRUCT.pack(level_spp, len(level), offset)
        offset += len(level) * BIN_BYTES
        level_spp *= fac

    def _write(fh: IO[bytes]) -> None:
        fh.write(header)
        fh.write(bytes(table))
        for level in levels:
            fh.write(np.ascontiguousarray(level, dtype=_BIN_DTYPE).tobytes())

    return atomic_write(out, _write)


def read_meta(path: Path) -> PyramidMeta:
    """Parse and validate a ``.wfpk`` header; ``ValueError`` on any inconsistency."""
    size = path.stat().st_size
    with path.open("rb") as fh:
        head = fh.read(HEADER_BYTES)
        if len(head) < HEADER_BYTES:
            raise CodedValueError(
                "truncated pyramid header. Rebuild the waveform.", code="waveform_pyramid_corrupt"
            )
        (
            magic,
            version,
            header_bytes,
            sample_rate,
            channels,
            total_frames,
            base_spp,
            factor,
            level_count,
            bins_per_tile,
            bin_bytes,
            _flags,
        ) = HEADER_STRUCT.unpack(head)
        if magic != MAGIC:
            raise CodedValueError(
                "not a .wfpk file. Rebuild the waveform.", code="waveform_pyramid_corrupt"
            )
        if version != waveform_format_version():
            raise CodedValueError(
                f"unsupported .wfpk version {version}. Rebuild the waveform.",
                code="waveform_pyramid_corrupt",
            )
        if bin_bytes != BIN_BYTES:
            raise CodedValueError(
                f"unsupported bin size {bin_bytes}. Rebuild the waveform.",
                code="waveform_pyramid_corrupt",
            )
        if level_count < 1 or header_bytes != HEADER_BYTES + LEVEL_ENTRY_BYTES * level_count:
            raise CodedValueError(
                "bad pyramid level table size. Rebuild the waveform.",
                code="waveform_pyramid_corrupt",
            )
        if sample_rate < 1 or channels < 1 or base_spp < 1 or factor < 2 or bins_per_tile < 1:
            raise CodedValueError(
                "bad pyramid header fields. Rebuild the waveform.", code="waveform_pyramid_corrupt"
            )
        table = fh.read(LEVEL_ENTRY_BYTES * level_count)
    if len(table) < LEVEL_ENTRY_BYTES * level_count:
        raise CodedValueError(
            "truncated pyramid level table. Rebuild the waveform.", code="waveform_pyramid_corrupt"
        )
    levels: list[PyramidLevel] = []
    prev_spp = 0
    for idx in range(level_count):
        spp, bins, data_offset = LEVEL_STRUCT.unpack_from(table, idx * LEVEL_ENTRY_BYTES)
        if spp <= prev_spp:
            raise CodedValueError(
                "pyramid spp must increase per level. Rebuild the waveform.",
                code="waveform_pyramid_corrupt",
            )
        if bins != _ceil_div(total_frames, spp):
            raise CodedValueError(
                "pyramid bin count does not match total_frames. Rebuild the waveform.",
                code="waveform_pyramid_corrupt",
            )
        if data_offset < header_bytes or data_offset + bins * BIN_BYTES > size:
            raise CodedValueError(
                "pyramid level data out of bounds. Rebuild the waveform.",
                code="waveform_pyramid_corrupt",
            )
        levels.append(PyramidLevel(spp=spp, bins=bins, data_offset=data_offset))
        prev_spp = spp
    if levels[0].spp != base_spp:
        raise CodedValueError(
            "level 0 spp must equal base_spp. Rebuild the waveform.",
            code="waveform_pyramid_corrupt",
        )
    return PyramidMeta(
        version=version,
        header_bytes=header_bytes,
        sample_rate=sample_rate,
        channels=channels,
        total_frames=total_frames,
        base_spp=base_spp,
        level_factor=factor,
        bins_per_tile=bins_per_tile,
        levels=tuple(levels),
    )


def read_bins(path: Path, meta: PyramidMeta, level: int, start_bin: int, count: int) -> bytes:
    """Raw ``(min, max, rms)`` int16 bins ``[start_bin, start_bin+count)``, clipped at level end."""
    if not 0 <= level < len(meta.levels):
        raise CodedValueError(
            f"level {level} out of range. Pick an existing level.", code="invalid_waveform_request"
        )
    if start_bin < 0 or count < 0:
        raise CodedValueError(
            "start_bin and count must be >= 0. Pass 0 or more.", code="invalid_waveform_request"
        )
    lv = meta.levels[level]
    end = min(start_bin + count, lv.bins)
    if start_bin >= end:
        return b""
    with path.open("rb") as fh:
        fh.seek(lv.data_offset + start_bin * BIN_BYTES)
        return fh.read((end - start_bin) * BIN_BYTES)


def pyramid_peak(
    path: Path, meta: PyramidMeta, start_sec: float, end_sec: float, *, max_spp: int
) -> float | None:
    """Peak ``max(|min|, |max|) / 32767`` over ``[start_sec, end_sec)``; ``None`` if empty.

    Reads the coarsest level whose ``spp <= max_spp`` (level 0 when none is
    that fine), so callers trade precision for a smaller read.
    """
    level = 0
    for idx, lv in enumerate(meta.levels):
        if lv.spp <= max_spp:
            level = idx
    spp = meta.levels[level].spp
    first = max(0, int(start_sec * meta.sample_rate) // spp)
    last = max(first + 1, -(-int(end_sec * meta.sample_rate) // spp))
    raw = read_bins(path, meta, level, first, last - first)
    if not raw:
        return None
    bins = np.frombuffer(raw, dtype=_BIN_DTYPE).reshape(-1, 3).astype(np.int32)
    return float(np.abs(bins[:, :2]).max()) / INT16_FULL_SCALE


# --- Decode --------------------------------------------------------------------


@dataclass(frozen=True)
class _WavInfo:
    sample_rate: int
    channels: int
    width: int
    frames: int


_RIFF_METADATA_IDS = {
    b"LIST",
    b"id3 ",
    b"ID3 ",
    b"JUNK",
    b"bext",
    b"iXML",
    b"cue ",
    b"smpl",
    b"PAD ",
}
_MAX_TRAILING_CHUNKS = 16


def _only_riff_chunks(path: Path, offset: int, size: int) -> bool:
    """True when bytes ``[offset, size)`` of *path* are whole RIFF chunks (e.g. ``LIST``).

    Tells an empty ``data`` chunk followed by metadata apart from a 0-size
    header in front of real samples. A missing final pad byte is tolerated.
    """
    pos = offset
    with path.open("rb") as fh:
        for _ in range(_MAX_TRAILING_CHUNKS):
            if size - pos < 8:
                break
            fh.seek(pos)
            head = fh.read(8)
            if head[:4] not in _RIFF_METADATA_IDS:
                return False
            chunk_size = int.from_bytes(head[4:8], "little")
            pos += 8 + chunk_size + (chunk_size & 1)
    return pos in (size, size + 1)


def _wav_info(path: Path) -> _WavInfo | None:
    """Integer-PCM WAV params for the stdlib fast path, else ``None`` (use ffmpeg).

    The header's ``data`` size must fit the file: a streamed or truncated WAV
    that declares 0, ``0xFFFFFFFF`` or more bytes than it holds goes to ffmpeg,
    which decodes what is actually there. An empty ``data`` chunk followed only by
    whole RIFF chunks (``LIST``, ``id3 ``) stays on the fast path.
    """
    try:
        with path.open("rb") as fh, open_wav(fh) as wf:
            data_offset = fh.tell()  # ``wave`` stops right after the data chunk header
            info = _WavInfo(
                wf.getframerate(), wf.getnchannels(), wf.getsampwidth(), wf.getnframes()
            )
            comptype = wf.getcomptype()
            size = os.fstat(fh.fileno()).st_size
    except (wave.Error, EOFError):
        return None
    if comptype != "NONE" or info.width not in (1, 2, 3, 4) or info.sample_rate < 1:
        return None
    frame_bytes = info.width * info.channels
    available = size - data_offset
    if info.frames * frame_bytes > available:
        return None  # overstated or 0xFFFFFFFF data size
    if (
        info.frames == 0
        and available >= frame_bytes
        and not _only_riff_chunks(path, data_offset, size)
    ):
        return None  # 0-size header in front of real samples
    return info


def _iter_wav(path: Path, info: _WavInfo, chunk_frames: int) -> Generator[np.ndarray, None, None]:
    frame_bytes = info.width * info.channels
    with open_wav(path) as wf:
        while True:
            want = chunk_frames * frame_bytes
            buf = bytearray()
            while len(buf) < want:
                part = wf.readframes((want - len(buf)) // frame_bytes)
                if not part:
                    break
                buf += part
            if len(buf) >= frame_bytes:
                yield decode_integer_pcm(
                    buf, width=info.width, channels=info.channels, dtype="float32"
                )
            if len(buf) < want:
                return


def decode_media(
    path: Path, *, engine: FFmpegEngine | None = None, timeout_sec: float | None = None
) -> tuple[int, int, Generator[np.ndarray, None, None]]:
    """``(sample_rate, channels, chunks)`` of float32 ``(frames, channels)`` arrays.

    Integer-PCM WAVs (widths 1-4, uncompressed, including integer-PCM
    WAVE_FORMAT_EXTENSIBLE on every supported Python via ``open_wav``) decode with the
    stdlib; anything ``wave`` rejects (float WAVs, other EXTENSIBLE sub-formats,
    compressed media) streams through ``FFmpegEngine.stream_pcm_f32``, which alone honors
    ``timeout_sec``.
    """
    info = _wav_info(path)
    if info is not None:
        return info.sample_rate, info.channels, _iter_wav(path, info, PCM_STREAM_CHUNK_FRAMES)
    eng = engine or FFmpegEngine()
    return eng.stream_pcm_f32(path, timeout_sec=timeout_sec)


def _minmax_int16(data: np.ndarray) -> np.ndarray:
    """Per-frame ``(min, max)`` across channels as int16, floored/ceiled outward.

    NaN counts as 0 and ±inf as ±1 (``_sanitize_pcm``, shared with ``build_levels``).
    """
    full = float(INT16_FULL_SCALE)
    out = np.empty((len(data), 2), dtype=np.int16)
    if len(data):
        # A NaN would win min/max and cast to an undefined int16, hiding the
        # other channels' peaks.
        data = _sanitize_pcm(data)
        # Reduce across channels in float32 (exact), then widen only (n,) arrays.
        lo = data.min(axis=1).astype(np.float64)
        hi = data.max(axis=1).astype(np.float64)
        out[:, 0] = np.clip(np.floor(lo * full), -full, full)
        out[:, 1] = np.clip(np.ceil(hi * full), -full, full)
    return out


@dataclass(frozen=True)
class PcmSource:
    """Which path ``read_pcm_minmax`` takes for *path*: the WAV fast path or ffmpeg.

    Built by ``probe_pcm_source``; pass it back as ``read_pcm_minmax(..., source=)``
    so the header is parsed once per request.
    """

    path: Path
    wav: _WavInfo | None

    @property
    def needs_decode(self) -> bool:
        """True when ``read_pcm_minmax`` decodes *path* through ffmpeg."""
        return self.wav is None


def probe_pcm_source(path: Path) -> PcmSource:
    """Probe *path* once for ``read_pcm_minmax``. ``OSError`` when it cannot be opened."""
    return PcmSource(path, _wav_info(path))


def read_pcm_minmax(
    path: Path,
    start_frame: int,
    frames: int,
    *,
    sample_rate: int | None = None,
    channels: int | None = None,
    engine: FFmpegEngine | None = None,
    source: PcmSource | None = None,
) -> np.ndarray:
    """int16 ``(n, 2)`` per-frame min/max across channels for ``[start, start+frames)``.

    ``n`` is clipped at end of media. WAVs read a bounded ``setpos``/``readframes``
    window; other media decode through ``FFmpegEngine.decode_window_f32``
    (``sample_rate``/``channels`` default to a probe).
    *frames* is capped at ``PCM_WINDOW_MAX_BLOCKS * pcm_block_frames()``; larger
    windows raise ``ValueError``. *source* (from ``probe_pcm_source(path)``) skips
    parsing the WAV header again; it must be for *path* (``ValueError`` otherwise).
    """
    if start_frame < 0 or frames < 0:
        raise CodedValueError(
            "start_frame and frames must be >= 0. Pass 0 or more.", code="invalid_waveform_request"
        )
    max_frames = PCM_WINDOW_MAX_BLOCKS * pcm_block_frames()
    if frames > max_frames:
        raise CodedValueError(
            f"PCM window of {frames} frames exceeds {max_frames}. Ask for a smaller window.",
            code="invalid_waveform_request",
        )
    if source is None:
        source = probe_pcm_source(path)
    elif source.path != path:
        raise CodedValueError(
            "source was probed for a different path. Probe the source again.",
            code="invalid_waveform_request",
        )
    info = source.wav
    if info is not None:
        start = min(start_frame, info.frames)
        count = min(frames, info.frames - start)
        with open_wav(path) as wf:
            wf.setpos(start)
            raw = wf.readframes(count)
        return _minmax_int16(
            decode_integer_pcm(raw, width=info.width, channels=info.channels, dtype="float32")
        )
    eng = engine or FFmpegEngine()
    if sample_rate is None or channels is None:
        probe = eng.probe(path, untrusted=True)
        sample_rate, channels = probe.sample_rate, max(1, probe.channels)
    return _minmax_int16(eng.decode_window_f32(path, start_frame, frames, sample_rate, channels))


# --- Keys and files -------------------------------------------------------------


def media_key(rel_posix: str, size: int, mtime_ns: int, *, first_stream: bool = False) -> str:
    """20-hex pyramid key for a media file (workspace-relative POSIX path, size, mtime).

    Deliberately not ``util.project_state.file_revision``: that includes device
    and inode, which change when a workspace is copied or restored, while this
    key is persisted in ``.wfpk`` file names and must survive both. The format
    version and build revision are hashed in. A decode-policy change can
    invalidate old results without changing the reader's file format. ``first_stream`` marks
    media with several audio streams, whose pyramid is decoded from the first one.
    """
    raw = f"{waveform_format_version()}|{_BUILD_REVISION}|{rel_posix}|{size}|{mtime_ns}"
    if first_stream:
        raw += "|a0"
    return short_digest(raw, 20)


def ref_slug(kind: str, ref_id: str) -> str:
    """Filename-safe slug for a media ref: ``{kind}-{id}`` or ``{kind}-h{sha1[:12]}``.

    Ids that are not ``SAFE_TRACK_ID`` are hashed rather than slugified
    (``edits.track_ids.slug_track_id`` is lossy, so two refs could share a
    slug and prune each other's pyramids). sha1 here is a name, not security.
    """
    if SAFE_TRACK_ID.fullmatch(ref_id):
        return f"{kind}-{ref_id}"
    digest = hashlib.sha1(ref_id.encode("utf-8"), usedforsecurity=False).hexdigest()
    return f"{kind}-h{digest[:12]}"


def pyramid_path(peaks_dir: Path, slug: str, key: str) -> Path:
    """``peaks_dir/{slug}.{key}.wfpk``; ``ValueError`` if it would escape *peaks_dir*."""
    if not SAFE_TRACK_ID.fullmatch(slug) or not _KEY_RE.fullmatch(key):
        raise CodedValueError("invalid pyramid slug or key", code="invalid_waveform_request")
    return resolve_within(peaks_dir, f"{slug}.{key}.wfpk")


def _valid_pyramid(path: Path) -> bool:
    """True when *path* parses with ``read_meta``."""
    try:
        read_meta(path)
    except (OSError, ValueError):
        return False
    return True


def prune_ref_pyramids(peaks_dir: Path, slug: str, live_key: str) -> None:
    """Keep *live_key* plus the newest other key for *slug*; drop day-old temp files."""
    pattern = re.compile(rf"^{re.escape(slug)}\.([0-9a-f]{{20}})\.wfpk$")
    others: list[tuple[int, Path]] = []
    for path in peaks_dir.glob(f"{slug}.*.wfpk"):
        match = pattern.fullmatch(path.name)
        if match is None or match.group(1) == live_key:
            continue
        with contextlib.suppress(OSError):
            others.append((path.stat().st_mtime_ns, path))
    others.sort(key=lambda item: item[0], reverse=True)
    for _, stale in others[1:]:
        with contextlib.suppress(OSError):
            stale.unlink()
    cutoff = time.time() - TMP_MAX_AGE_SEC
    for tmp in peaks_dir.glob(".*.tmp"):
        with contextlib.suppress(OSError):
            if tmp.stat().st_mtime < cutoff:
                tmp.unlink()


def reuse_existing_pyramid(peaks_dir: Path, key: str, out: Path) -> bool:
    """Link (or copy) a valid ``*.{key}.wfpk`` to *out*; ``True`` when *out* now exists.

    Files that fail ``read_meta`` are never trusted: a bad candidate is
    skipped, and a bad *out* is replaced atomically (a copy here, or the
    caller's rebuild through ``write_pyramid``) rather than unlinked, so a
    valid file another build publishes meanwhile is never removed.
    """
    replace = out.exists()
    if replace and _valid_pyramid(out):
        return True
    for candidate in sorted(peaks_dir.glob(f"*.{key}.wfpk")):
        if candidate == out or not _valid_pyramid(candidate):
            continue
        if not replace:
            try:
                os.link(candidate, out)
            except FileExistsError:
                return True
            except OSError:
                pass
            else:
                return True
        try:
            atomic_write(out, functools.partial(_copy_into, candidate))
        except OSError:
            continue
        return True
    return False


def _copy_into(src: Path, fh: IO[bytes]) -> None:
    """Stream *src* into an open temp file (link fallback for ``reuse_existing_pyramid``)."""
    with src.open("rb") as rd:
        shutil.copyfileobj(rd, fh)


def write_synthetic_pyramid(
    out: Path,
    *,
    sample_rate: int,
    total_frames: int,
    seed: int,
    silent: bool = False,
) -> Path:
    """Write a deterministic mono speech-like pyramid for *total_frames* without decoding.

    Phrases (0.3-3 s, syllable-modulated) alternate with pauses (0.1-1.2 s);
    ``silent=True`` writes all-zero bins. Used for large-project fixtures.
    """
    if sample_rate < 1 or total_frames < 0:
        raise CodedValueError("invalid synthetic pyramid size", code="invalid_arguments")
    spp, fac, bpt = _knobs(None, None, None)
    n_bins = _ceil_div(total_frames, spp)
    amp = np.zeros(n_bins, dtype=np.float64)
    if not silent and n_bins:
        rng = np.random.default_rng(seed)
        bins_per_sec = sample_rate / spp
        t_bin = np.arange(n_bins, dtype=np.float64) / bins_per_sec
        pos = 0
        talking = bool(rng.integers(0, 2))
        while pos < n_bins:
            if talking:
                length = max(1, int(rng.uniform(0.3, 3.0) * bins_per_sec))
                seg = slice(pos, min(pos + length, n_bins))
                level = rng.uniform(0.15, 0.7)
                rate = rng.uniform(3.0, 6.0)
                syll = 0.35 + 0.65 * np.abs(np.sin(np.pi * rate * t_bin[seg]))
                amp[seg] = level * syll
            else:
                length = max(1, int(rng.uniform(0.1, 1.2) * bins_per_sec))
            pos += length
            talking = not talking
        amp *= rng.uniform(0.85, 1.0, size=n_bins)
        amp += rng.uniform(0.0, 0.004, size=n_bins)
    amp = np.minimum(amp, 1.0)
    mn = (-amp).astype(np.float32)
    mx = amp.astype(np.float32)
    counts = _bin_counts(n_bins, spp, total_frames, 1)
    sumsq = (amp * 0.35) ** 2 * counts
    levels = _pyramid_from_level0(
        mn,
        mx,
        sumsq,
        total_frames=total_frames,
        channels=1,
        base_spp=spp,
        factor=fac,
        bins_per_tile=bpt,
    )
    return write_pyramid(
        out,
        sample_rate=sample_rate,
        channels=1,
        total_frames=total_frames,
        levels=levels,
    )


def _prune_if_current(
    peaks_dir: Path, slug: str, key: str, current_key: Callable[[], str | None] | None
) -> None:
    if current_key is None:
        return
    with contextlib.suppress(OSError, ValueError):
        if current_key() == key:
            prune_ref_pyramids(peaks_dir, slug, key)


def build_pyramid(
    ref: str,
    key: str,
    audio: Path,
    out: Path,
    *,
    current_key: Callable[[], str | None] | None = None,
) -> Path:
    """Synchronously build (or reuse) the pyramid for *audio* at *out*, then prune.

    *out* must be ``pyramid_path(peaks_dir, slug, key)``. Reports progress as
    ``waveform.build``.
    """
    slug = _slug_from_out(out, key)
    peaks_dir = out.parent
    lock_path = waveform_lock_path(peaks_dir)
    with progress_task("waveform.build", f"Waveform {ref}", total=1) as prog:
        with hold_shared_file_lock(lock_path, timeout=PYRAMID_LOCK_TIMEOUT_SEC):
            reused = reuse_existing_pyramid(peaks_dir, key, out)
            if reused:
                _prune_if_current(peaks_dir, slug, key, current_key)
        if not reused:
            sample_rate, channels, chunks = decode_media(audio)
            with contextlib.closing(chunks):
                total, levels = build_levels(chunks, sample_rate=sample_rate, channels=channels)
            with hold_shared_file_lock(lock_path, timeout=PYRAMID_LOCK_TIMEOUT_SEC):
                if not reuse_existing_pyramid(peaks_dir, key, out):
                    write_pyramid(
                        out,
                        sample_rate=sample_rate,
                        channels=channels,
                        total_frames=total,
                        levels=levels,
                    )
                _prune_if_current(peaks_dir, slug, key, current_key)
        prog.advance(1)
    with _JOBS_LOCK:
        _FAILED.pop(key, None)
    return out


def _slug_from_out(out: Path, key: str) -> str:
    suffix = f".{key}.wfpk"
    if not _KEY_RE.fullmatch(key) or not out.name.endswith(suffix):
        raise CodedValueError(
            f"pyramid path {out.name!r} does not match key {key!r}", code="invalid_arguments"
        )
    return out.name[: -len(suffix)]


# --- Background job pool ----------------------------------------------------------

PYRAMID_FLOOR_WORKERS = 2  # builds at once on the 4-core floor; decodes stream (#4461)
_POOL: ThreadPoolExecutor | None = None
_POOL_LOCK = threading.Lock()
_JOBS: list[Future[None]] = []
_JOBS_LOCK = threading.Lock()
# Pending (slug, key) jobs, and the keys whose build failed mapped to
# (time.monotonic() retry deadline, consecutive failures) (bounded LRU).
# A failure can be transient (ffmpeg missing until bootstrap, ENOSPC, a
# watchdog kill, media still being copied), so it is retried, but the window
# doubles per failure up to FAILED_RETRY_MAX_SEC so a file that never decodes
# stops costing a decode every few minutes. A changed file has a new key and
# is retried at once; a successful build forgets the key. Guarded by _JOBS_LOCK.
_PENDING: set[tuple[str, str]] = set()
_FAILED: OrderedDict[str, tuple[float, int]] = OrderedDict()
_FAILED_MAX = 4096
FAILED_RETRY_SEC = 300.0
FAILED_RETRY_MAX_SEC = 3600.0


def _pyramid_pool() -> ThreadPoolExecutor:
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            workers = spare_core_workers(PYRAMID_FLOOR_WORKERS)
            _POOL = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="waveform")
        return _POOL


def _run_at_niceness(niceness: int, *job_args: Any) -> Any:
    with low_priority(niceness) if niceness else contextlib.nullcontext():
        return _run_pyramid_job(*job_args)


def wait_pyramid_jobs(*, timeout: float | None = None) -> None:
    """Block until scheduled pyramid builds finish (or up to ``timeout`` seconds)."""
    with _JOBS_LOCK:
        jobs = list(_JOBS)
        _JOBS.clear()
    done, not_done = wait(jobs, timeout=timeout)
    for fut in not_done:
        fut.cancel()
    with _JOBS_LOCK:
        _JOBS.extend(fut for fut in not_done if not fut.done())
    for fut in done:
        fut.result()


def _forget_job(fut: Future[None]) -> None:
    with _JOBS_LOCK, contextlib.suppress(ValueError):
        _JOBS.remove(fut)


def _shutdown_pyramid_pool() -> None:
    wait_pyramid_jobs(timeout=10.0)
    global _POOL
    with _POOL_LOCK:
        pool, _POOL = _POOL, None
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)


# Register via threading._register_atexit after concurrent.futures import so LIFO
# cancels queued builds before ThreadPoolExecutor._python_exit drains & joins.
getattr(threading, "_register_atexit", atexit.register)(_shutdown_pyramid_pool)


def _retry_window(failures: int) -> float:
    return min(FAILED_RETRY_SEC * 2 ** min(failures - 1, 16), FAILED_RETRY_MAX_SEC)


def _remember_failed(key: str) -> tuple[int, float]:
    """Record a failed build of *key*; returns ``(consecutive failures, retry window s)``.

    The window is ``FAILED_RETRY_SEC`` doubled per earlier failure, capped at
    ``FAILED_RETRY_MAX_SEC``.
    """
    with _JOBS_LOCK:
        previous = _FAILED.get(key)
        now = time.monotonic()
        prior_window = _retry_window(previous[1]) if previous is not None else 0.0
        failures = 1 if previous is None or now - previous[0] > prior_window else previous[1] + 1
        window = _retry_window(failures)
        _FAILED[key] = (now + window, failures)
        _FAILED.move_to_end(key)
        while len(_FAILED) > _FAILED_MAX:
            _FAILED.popitem(last=False)
        return failures, window


def _failed_locked(key: str) -> bool:
    """True while *key* is inside its retry window. Hold ``_JOBS_LOCK``."""
    entry = _FAILED.get(key)
    return entry is not None and time.monotonic() < entry[0]


def pyramid_build_pending(slug: str, key: str) -> bool:
    """True while a build for ``(slug, key)`` is queued or running."""
    with _JOBS_LOCK:
        return (slug, key) in _PENDING


def pyramid_build_failed(key: str) -> bool:
    """True when a build for *key* failed in this process and its retry window has not ended."""
    with _JOBS_LOCK:
        return _failed_locked(key)


def _run_pyramid_job(
    ref: str,
    slug: str,
    key: str,
    audio: Path,
    out: Path,
    current_key: Callable[[], str | None] | None,
) -> None:
    try:
        build_pyramid(ref, key, audio, out, current_key=current_key)
    except Exception as exc:
        failures, window = _remember_failed(key)
        # Only a key's first failure is a WARNING; repeats back off quietly.
        log.log(
            logging.WARNING if failures == 1 else logging.DEBUG,
            "waveform pyramid build failed for %s (failure %d, retry after %.0f s): %s",
            *(ref, failures, window, exc),
        )
    finally:
        # Cleared only after os.replace, so "not pending" implies the file exists (#421).
        with _JOBS_LOCK:
            _PENDING.discard((slug, key))


def schedule_pyramid_build(
    ref: str,
    key: str,
    audio: Path,
    out: Path,
    *,
    workspace: WorkspaceRef | None = None,
    current_key: Callable[[], str | None] | None = None,
) -> bool:
    """Queue a background build of *audio* into *out* (``PYRAMID_FLOOR_WORKERS``, scaled by cores).

    Returns ``True`` when a build is pending or was just queued, and ``False``
    while *key* is inside the retry window of a failed build (``FAILED_RETRY_SEC``,
    doubling per repeat failure up to ``FAILED_RETRY_MAX_SEC``).
    """
    slug = _slug_from_out(out, key)
    job = (slug, key)
    with _JOBS_LOCK:
        if job in _PENDING:
            return True
        if _failed_locked(key):
            return False
        _PENDING.add(job)
    lease = None
    try:
        if workspace is not None:
            lease = reserve_worker(workspace, _run_at_niceness)
        # A background warm's lower priority reaches its decodes; other caller
        # context stays with the caller except the workspace operation lease.
        target = lease.run if lease is not None else _run_at_niceness
        args = (current_niceness(), ref, slug, key, audio, out, current_key)
        fut = _pyramid_pool().submit(target, *args)
    except BaseException:
        if lease is not None:
            lease.cancel()
        with _JOBS_LOCK:
            _PENDING.discard(job)
        raise
    if lease is not None:

        def release_if_cancelled(done: Future[None]) -> None:
            if done.cancelled():
                lease.cancel()
                with _JOBS_LOCK:
                    _PENDING.discard(job)

        fut.add_done_callback(release_if_cancelled)
    with _JOBS_LOCK:
        _JOBS.append(fut)
    fut.add_done_callback(_forget_job)
    return True
