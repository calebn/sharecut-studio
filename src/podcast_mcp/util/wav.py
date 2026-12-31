"""Canonical 16-bit PCM WAV header (RIFF) and the one tolerant WAV reader shared project-wide.

``open_wav`` is where source code opens a WAV with stdlib ``wave``. Python 3.11's ``wave``
rejects WAVE_FORMAT_EXTENSIBLE (``unknown format: 65534``), the header ffmpeg and most
recorders write for more than two channels or more than 16 bits. Python 3.12 accepts it
only when the full 16-byte sub-format GUID is the PCM GUID. ``open_wav`` applies that same
rule on every supported Python: an EXTENSIBLE header whose sub-format GUID is PCM is read,
and any other EXTENSIBLE sub-format (float, Ambisonic, ...) raises ``wave.Error``, as 3.12
does. ``open_wav`` also reads RF64, the form a WAV of more than 4 GB has.
"""

from __future__ import annotations

import struct
import wave
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple, cast

from typing_extensions import TypedDict

PCM_SAMPLE_WIDTH_BYTES = 2
WAV_HEADER_BYTES = 44
# RIFF sizes are unsigned 32-bit; the RIFF chunk size is ``36 + data_size``.
MAX_PCM_WAV_DATA_BYTES = 0xFFFFFFFF - (WAV_HEADER_BYTES - 8)


def long_wav_args(output: Path) -> tuple[str, ...]:
    """What makes FFmpeg write a WAV of over 4 GB as RF64, not with a length that is wrong.

    Three hours of 96 kHz stereo are that long. A shorter one stays an ordinary WAV.
    """
    return ("-rf64", "auto") if output.suffix.lower() == ".wav" else ()


def pcm_wav_header(data_size: int, sample_rate: int = 48_000, channels: int = 1) -> bytes:
    """Return the 44-byte header for ``data_size`` bytes of 16-bit PCM."""
    if data_size < 0 or data_size > MAX_PCM_WAV_DATA_BYTES:
        raise ValueError(f"PCM payload of {data_size} bytes does not fit a RIFF WAV header")
    block_align = channels * PCM_SAMPLE_WIDTH_BYTES
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_size,
        b"WAVE",
        b"fmt ",
        16,
        1,
        channels,
        sample_rate,
        sample_rate * block_align,
        block_align,
        PCM_SAMPLE_WIDTH_BYTES * 8,
        b"data",
        data_size,
    )


_FORMAT_PCM = 1
_FORMAT_EXTENSIBLE = 0xFFFE
# KSDATAFORMAT_SUBTYPE_PCM: the WAVE_FORMAT_EXTENSIBLE sub-format GUID of integer PCM.
PCM_SUBFORMAT_GUID = bytes.fromhex("0100000000001000800000aa00389b71")
_FMT_EXTENSIBLE_BYTES = 40  # format tag .. sub-format GUID
_SUBFORMAT_OFFSET = 24  # the sub-format GUID within the ``fmt `` body
_SPEAKERS_OFFSET = 20  # one bit for each speaker that has a channel


def _extensible_tag_offset(fh: BinaryIO) -> int | None:
    """Offset of the ``fmt `` format tag when it is an integer-PCM EXTENSIBLE header.

    None when the file is not EXTENSIBLE (or the header cannot be walked), which leaves
    every other case to stdlib ``wave``. Raises ``wave.Error`` for an EXTENSIBLE
    sub-format whose GUID is not the PCM GUID.
    """
    start = fh.tell()
    try:
        file_size = fh.seek(0, 2)
        fh.seek(0)
        head = fh.read(12)
        if len(head) < 12 or head[:4] not in (b"RIFF", b"RF64") or head[8:12] != b"WAVE":
            return None
        offset = 12
        # Every chunk advances the offset by at least its 8-byte header, so the walk ends
        # at EOF; it stops early at ``data`` (stdlib rejects a ``data`` before ``fmt ``).
        while offset + 8 <= file_size:
            fh.seek(offset)
            chunk_id, size = struct.unpack("<4sI", fh.read(8))
            if chunk_id == b"data":
                return None
            if chunk_id != b"fmt ":
                offset += 8 + size + (size & 1)
                continue
            body = fh.read(min(size, _FMT_EXTENSIBLE_BYTES))
            if len(body) < 2 or struct.unpack_from("<H", body)[0] != _FORMAT_EXTENSIBLE:
                return None
            if len(body) < _FMT_EXTENSIBLE_BYTES:
                raise wave.Error("truncated WAVE_FORMAT_EXTENSIBLE header")
            if body[_SUBFORMAT_OFFSET:_FMT_EXTENSIBLE_BYTES] != PCM_SUBFORMAT_GUID:
                raise wave.Error("unsupported WAVE_FORMAT_EXTENSIBLE sub-format")
            return offset + 8
        return None
    finally:
        fh.seek(start)


class _HeaderPatch:
    """File proxy that reads other bytes at some offsets of the header."""

    def __init__(self, fh: BinaryIO, patches: Mapping[int, bytes]) -> None:
        self._fh = fh
        self._patches = {at + i: v for at, new in patches.items() for i, v in enumerate(new)}

    def read(self, size: int = -1) -> bytes:
        position = self._fh.tell()
        data = self._fh.read(size)
        if position > max(self._patches):
            return data
        patched = bytearray(data)
        for offset, value in self._patches.items():
            if 0 <= offset - position < len(patched):
                patched[offset - position] = value
        return bytes(patched)

    def tell(self) -> int:
        return self._fh.tell()

    def seek(self, offset: int, whence: int = 0) -> int:
        return self._fh.seek(offset, whence)

    def close(self) -> None:
        """The wrapped file belongs to the caller."""


def _rf64_sizes(fh: BinaryIO) -> tuple[int, int] | None:
    """The 64-bit sizes of the file and its audio, or None for a file that isn't RF64."""
    start = fh.tell()
    try:
        fh.seek(0)
        head = fh.read(36)
        if head[:4] != b"RF64":
            return None
        if len(head) < 36 or head[8:16] != b"WAVEds64":
            raise wave.Error("RF64 file without its sizes")
        riff_size, data_size = struct.unpack_from("<QQ", head, 20)
        return riff_size, data_size
    finally:
        fh.seek(start)


def _read_rf64(
    fh: BinaryIO, patches: Mapping[int, bytes], sizes: tuple[int, int]
) -> wave.Wave_read:
    """``wave`` knows only RIFF and its 32-bit sizes, so it gets the real ones afterwards."""
    reader = wave.Wave_read(cast(BinaryIO, _HeaderPatch(fh, {**patches, 0: b"RIFF"})))
    inner = cast(Any, reader)
    inner._file.chunksize, inner._data_chunk.chunksize = sizes
    inner._nframes = sizes[1] // inner._framesize
    return reader


@contextmanager
def open_wav(source: str | Path | BinaryIO) -> Iterator[wave.Wave_read]:
    """Open a WAV for reading, accepting an integer-PCM WAVE_FORMAT_EXTENSIBLE header and RF64.

    ``source`` is a path (opened and closed here) or an open binary file (left open for the
    caller). Raises ``wave.Error`` / ``EOFError`` / ``OSError`` like ``wave.open``.
    """
    if isinstance(source, str | Path):
        with open(source, "rb") as fh, open_wav(fh) as reader:
            yield reader
        return
    tag_offset = _extensible_tag_offset(source)
    patches = {} if tag_offset is None else {tag_offset: struct.pack("<H", _FORMAT_PCM)}
    if (sizes := _rf64_sizes(source)) is not None:
        reader = _read_rf64(source, patches, sizes)
    else:
        stream = _HeaderPatch(source, patches) if patches else source
        reader = wave.Wave_read(cast(BinaryIO, stream))
    try:
        yield reader
    finally:
        reader.close()


def wav_speakers(path: Path) -> tuple[int, bool] | None:
    """How many channels a WAV has, and whether it says which speaker each one is for.

    None for a file that is no WAV, or can't be read.
    """
    try:
        with path.open("rb") as fh:
            head = fh.read(12)
            if head[:4] not in (b"RIFF", b"RF64") or head[8:12] != b"WAVE":
                return None
            while len(chunk := fh.read(8)) == 8:
                name, size = struct.unpack("<4sI", chunk)
                if name == b"fmt ":
                    body = fh.read(min(size, _FMT_EXTENSIBLE_BYTES))
                    tag, channels = struct.unpack_from("<HH", body)
                    full = tag == _FORMAT_EXTENSIBLE and len(body) == _FMT_EXTENSIBLE_BYTES
                    speakers = int.from_bytes(body[_SPEAKERS_OFFSET:_SUBFORMAT_OFFSET], "little")
                    # FFmpeg ignores a mask that doesn't fit the channels, and so do we.
                    return channels, full and speakers.bit_count() == channels
                if name == b"data":
                    return None
                fh.seek(size + (size & 1), 1)
    except (OSError, struct.error):
        pass
    return None


_BYTE_RATE_OFFSET = 8  # nAvgBytesPerSec
_BLOCK_ALIGN_OFFSET = 12  # nBlockAlign within the ``fmt `` body
# PCM, IEEE float, A-law, mu-law, EXTENSIBLE: nBlockAlign is one frame of samples.
_SAMPLE_FORMAT_TAGS = {struct.pack("<H", tag) for tag in (1, 3, 6, 7, _FORMAT_EXTENSIBLE)}


# A recorder that streams writes no length, or about the largest there is, and says nothing by it.
_LARGEST_SIZE, _NEAR = 1 << 31, 4096

_ZERO_SKIP_CHUNK = 1 << 20  # 1 MiB (divisible by 8 to keep 8-byte RIFF alignment)


class _WavAudio(NamedTuple):
    """The ``data`` chunk of a WAV: the bytes the file holds and says it has, and those of one
    frame and of one second."""

    held: int
    said: int
    frame: int
    rate: int = 0


class CutOff(TypedDict):
    """How much a half-copied recording has, and how long it says it is."""

    sec: float
    whole_sec: float


def cut_off_audio(path: Path) -> bool:
    """Whether ``path`` holds no whole audio frame: under 12 bytes (nothing decodes that), or a
    RIFF/RF64 WAVE whose chunks run out before ``data``, or whose ``data`` chunk holds less than
    one frame. ffmpeg finds no audio in any of these (a wrong chunk size before ``data`` reads
    the same as a cut), so callers treat the file as silent rather than decode it."""
    audio = _wav_audio(path)
    return audio is not None and audio.held < audio.frame


def cut_off_wav(path: Path) -> CutOff | None:
    """What a WAV with over a second missing has: ffmpeg gives some of them their whole length."""
    audio = _wav_audio(path)
    if audio is None or not audio.rate or -audio.said % _LARGEST_SIZE <= _NEAR:
        return None
    sec, whole_sec = audio.held / audio.rate, audio.said / audio.rate
    return CutOff(sec=sec, whole_sec=whole_sec) if whole_sec - sec > 1.0 else None


def _wav_audio(path: Path) -> _WavAudio | None:
    """None for a file that is no WAV, or can't be read. All zero when its chunks run out."""
    try:
        with path.open("rb") as fh:
            end = fh.seek(0, 2)
            fh.seek(0)
            head = fh.read(12)
            if len(head) < 12:
                return _WavAudio(0, 0, 1)
            if head[:4] not in (b"RIFF", b"RF64") or head[8:12] != b"WAVE":
                return None
            frame, rate = 1, 0
            while len(chunk := fh.read(8)) == 8:
                if chunk == b"\x00\x00\x00\x00\x00\x00\x00\x00":
                    # An uninitialized zero run reads as 8-byte size=0 chunks; skip aligned 1 MiB
                    # blocks instead of looping 8 bytes at a time across multi-MiB zero files.
                    while buf := fh.read(_ZERO_SKIP_CHUNK):
                        stripped = buf.lstrip(b"\x00")
                        if stripped:
                            aligned = ((len(buf) - len(stripped)) // 8) * 8
                            fh.seek(aligned - len(buf), 1)
                            break
                    continue
                name, size = struct.unpack("<4sI", chunk)
                if name == b"data":
                    return _WavAudio(end - fh.tell(), size, frame, rate)
                body = fh.read(min(size, _BLOCK_ALIGN_OFFSET + 2)) if name == b"fmt " else b""
                if len(body) == _BLOCK_ALIGN_OFFSET + 2:
                    rate = struct.unpack_from("<I", body, _BYTE_RATE_OFFSET)[0]
                # Sample formats only: an ADPCM block is many frames, and ffmpeg decodes part of one.
                if len(body) == _BLOCK_ALIGN_OFFSET + 2 and body[:2] in _SAMPLE_FORMAT_TAGS:
                    frame = max(1, struct.unpack_from("<H", body, _BLOCK_ALIGN_OFFSET)[0])
                fh.seek(size + (size & 1) - len(body), 1)
            return _WavAudio(0, 0, 1)
    except OSError:
        return None


def rendered_wav_is_complete(path: Path) -> bool:
    """Whether an uncompressed RIFF/RF64 WAV has its complete, nonempty declared payload.

    Checks container structure and frame alignment without decoding or reading the
    audio payload. This does not detect changed samples or a consistently rewritten
    shorter WAV. Unsupported encodings are not admitted for render-cache reuse.
    """
    try:
        with path.open("rb") as stream:
            return _rendered_wav_is_complete(stream)
    except (OSError, ValueError, struct.error):
        return False


def _rendered_wav_alignment(fmt: bytes) -> int:
    tag, channels, rate, byte_rate, align, bits = struct.unpack_from("<HHIIHH", fmt)
    if tag == _FORMAT_EXTENSIBLE:
        if len(fmt) < 40 or not 22 <= struct.unpack_from("<H", fmt, 16)[0] <= len(fmt) - 18:
            return 0
        valid_bits = struct.unpack_from("<H", fmt, 18)[0]
        if valid_bits > bits or fmt[26:40] != PCM_SUBFORMAT_GUID[2:]:
            return 0
        tag = struct.unpack_from("<H", fmt, 24)[0]
    widths = (8, 16, 24, 32, 64) if tag == 1 else (32, 64) if tag == 3 else ()
    if (
        not channels
        or not rate
        or bits not in widths
        or align != channels * (bits // 8)
        or byte_rate != rate * align
    ):
        return 0
    return align


def _rendered_wav_is_complete(stream: BinaryIO) -> bool:
    physical_end = stream.seek(0, 2)
    stream.seek(0)
    header = stream.read(12)
    if len(header) != 12 or header[8:] != b"WAVE" or header[:4] not in (b"RIFF", b"RF64"):
        return False
    size = struct.unpack_from("<I", header, 4)[0]
    data_size: int | None = None
    table: dict[bytes, list[int]] = {}
    if header[:4] == b"RF64":
        chunk = stream.read(8)
        if size != 0xFFFFFFFF or len(chunk) != 8 or chunk[:4] != b"ds64":
            return False
        size = struct.unpack_from("<I", chunk, 4)[0]
        if not 28 <= size <= 28 + 12 * 64:
            return False
        ds64 = stream.read(size)
        riff_size, data_size, _, entries = struct.unpack_from("<QQQI", ds64)
        if len(ds64) != size or entries > 64 or size != 28 + 12 * entries:
            return False
        for offset in range(28, size, 12):
            name, length = struct.unpack_from("<4sQ", ds64, offset)
            table.setdefault(name, []).append(length)
        stream.seek(size & 1, 1)
        container_end = riff_size + 8
    else:
        container_end = size + 8
    if not stream.tell() <= container_end <= physical_end:
        return False
    align = 0
    found_data = False
    for _ in range(64):
        if stream.tell() == container_end:
            return found_data
        if stream.tell() + 8 > container_end:
            return False
        name, length = struct.unpack("<4sI", stream.read(8))
        if length == 0xFFFFFFFF:
            if name == b"data" and data_size is not None:
                length = data_size
            elif table.get(name):
                length = table[name].pop(0)
            else:
                return False
        end = stream.tell() + length + (length & 1)
        if end > container_end:
            return False
        if name == b"fmt ":
            if align or found_data or not 16 <= length <= 256:
                return False
            align = _rendered_wav_alignment(stream.read(length))
            if not align:
                return False
        elif name == b"data":
            if found_data or not align or not length or length % align:
                return False
            found_data = True
        elif name == b"ds64":
            return False
        stream.seek(end)
    return False


_PCM_SAMPLE_FMT = {8: "u8", 16: "s16", 24: "s32", 32: "s32"}


def _plain_pcm_fmt_info(body: bytes) -> tuple[int, int, int, str] | None:
    """Return ``(sample_rate, channels, block_align, sample_fmt)`` for plain PCM ``fmt `` bodies."""
    if len(body) not in (16, 18):
        return None
    if len(body) == 18 and body[16:18] != b"\x00\x00":
        return None
    tag, channels, rate, byte_rate, align, bits = struct.unpack_from("<HHIIHH", body)
    sample_fmt = _PCM_SAMPLE_FMT.get(bits)
    if (
        tag != _FORMAT_PCM
        or channels not in (1, 2)
        or rate <= 0
        or sample_fmt is None
        or align != channels * (bits // 8)
        or byte_rate != rate * align
    ):
        return None
    return rate, channels, align, sample_fmt


def pcm_wav_probe_info(path: Path) -> tuple[float, int, int, str] | None:
    """Fast local probe tuple ``(duration_sec, sample_rate, channels, sample_fmt)`` for canonical PCM RIFF WAVs.

    Returns ``None`` for RF64, non-RIFF, extensible, compressed, >2ch, malformed, or truncated files
    so the caller falls back to ``ffprobe``.
    """
    try:
        with path.open("rb") as stream:
            physical_end = stream.seek(0, 2)
            stream.seek(0)
            header = stream.read(12)
            if len(header) != 12 or header[:4] != b"RIFF" or header[8:12] != b"WAVE":
                return None
            container_end = struct.unpack_from("<I", header, 4)[0] + 8
            if container_end < 12 or container_end != physical_end:
                return None
            fmt_info: tuple[int, int, int, str] | None = None
            data_bytes: int | None = None
            for _ in range(64):
                pos = stream.tell()
                if pos == container_end:
                    if fmt_info is None or data_bytes is None:
                        return None
                    rate, channels, align, sample_fmt = fmt_info
                    return (data_bytes // align) / rate, rate, channels, sample_fmt
                if pos + 8 > container_end:
                    return None
                name, length = struct.unpack("<4sI", stream.read(8))
                end = stream.tell() + length + (length & 1)
                if end > container_end:
                    return None
                if name == b"fmt ":
                    if fmt_info is not None or data_bytes is not None or length not in (16, 18):
                        return None
                    fmt_info = _plain_pcm_fmt_info(stream.read(length))
                    if fmt_info is None:
                        return None
                elif name == b"data":
                    if data_bytes is not None or fmt_info is None:
                        return None
                    if length <= 0 or length % fmt_info[2] != 0:
                        return None
                    data_bytes = length
                elif name == b"ds64":
                    return None
                stream.seek(end)
    except (OSError, struct.error):
        return None
    return None
