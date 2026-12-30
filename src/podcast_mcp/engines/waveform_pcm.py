"""Pure RIFF/WAV probing, PCM decoding, and bounded PCM minmax window reads.

Used by :mod:`podcast_mcp.engines.waveform_pyramid` for ``decode_media``,
``probe_pcm_source``, and ``read_pcm_minmax`` without coupling to ``.wfpk``
cache/pyramid file management.
"""

from __future__ import annotations

import os
import wave
from collections.abc import Callable, Generator
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from podcast_mcp.engines.ffmpeg import PCM_STREAM_CHUNK_FRAMES, FFmpegEngine
from podcast_mcp.engines.waveform_levels import INT16_FULL_SCALE, sanitize_pcm
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.timeline_zoom import pcm_block_frames
from podcast_mcp.util.wav import open_wav
from podcast_mcp.util.wav_pcm import decode_integer_pcm

# read_pcm_minmax windows are capped at this many contract PCM blocks.
PCM_WINDOW_MAX_BLOCKS = 4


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
    path: Path,
    *,
    engine: FFmpegEngine | None = None,
    timeout_sec: float | None = None,
    wav_info_fn: Callable[[Path], _WavInfo | None] = _wav_info,
) -> tuple[int, int, Generator[np.ndarray, None, None]]:
    """``(sample_rate, channels, chunks)`` of float32 ``(frames, channels)`` arrays.

    Integer-PCM WAVs (widths 1-4, uncompressed, including integer-PCM
    WAVE_FORMAT_EXTENSIBLE on every supported Python via ``open_wav``) decode with the
    stdlib; anything ``wave`` rejects (float WAVs, other EXTENSIBLE sub-formats,
    compressed media) streams through ``FFmpegEngine.stream_pcm_f32``, which alone honors
    ``timeout_sec``.
    """
    info = wav_info_fn(path)
    if info is not None:
        return info.sample_rate, info.channels, _iter_wav(path, info, PCM_STREAM_CHUNK_FRAMES)
    eng = engine or FFmpegEngine()
    return eng.stream_pcm_f32(path, timeout_sec=timeout_sec)


def _minmax_int16(data: np.ndarray) -> np.ndarray:
    """Per-frame ``(min, max)`` across channels as int16, floored/ceiled outward.

    NaN counts as 0 and ±inf as ±1 (``sanitize_pcm``, shared with ``spool_levels``).
    """
    full = float(INT16_FULL_SCALE)
    out = np.empty((len(data), 2), dtype=np.int16)
    if len(data):
        # A NaN would win min/max and cast to an undefined int16, hiding the
        # other channels' peaks.
        data = sanitize_pcm(data)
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


def probe_pcm_source(
    path: Path,
    *,
    wav_info_fn: Callable[[Path], _WavInfo | None] = _wav_info,
) -> PcmSource:
    """Probe *path* once for ``read_pcm_minmax``. ``OSError`` when it cannot be opened."""
    return PcmSource(path, wav_info_fn(path))


def read_pcm_minmax(
    path: Path,
    start_frame: int,
    frames: int,
    *,
    sample_rate: int | None = None,
    channels: int | None = None,
    engine: FFmpegEngine | None = None,
    source: PcmSource | None = None,
    probe_fn: Callable[[Path], PcmSource] = probe_pcm_source,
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
        source = probe_fn(path)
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
