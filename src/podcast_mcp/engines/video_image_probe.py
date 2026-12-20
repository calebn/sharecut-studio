"""Pure bounded-read raster image header dimension & codec prober (PNG, JPEG, WebP, GIF, BMP)."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

MAX_IMAGE_HEADER_BYTES = 262_144

_JPEG_SOF_MARKERS = frozenset(
    {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
)


@dataclass(frozen=True)
class ImageHeaderInfo:
    """Coded pixel dimensions and format codec parsed from a raster image header."""

    width: int
    height: int
    codec: str


def _probe_jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    if not data.startswith(b"\xff\xd8"):
        return None
    idx = 2
    n = len(data)
    while idx + 2 <= n:
        if data[idx] != 0xFF:
            break
        while idx < n and data[idx] == 0xFF:
            idx += 1
        if idx >= n:
            break
        marker = data[idx]
        idx += 1
        if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
            continue
        if marker == 0xDA:
            break
        if idx + 2 > n:
            break
        seg_len = struct.unpack(">H", data[idx : idx + 2])[0]
        if seg_len < 2 or idx + seg_len > n:
            break
        if marker in _JPEG_SOF_MARKERS:
            if seg_len >= 7:
                h, w = struct.unpack(">HH", data[idx + 3 : idx + 7])
                return (w, h) if w > 0 and h > 0 else None
            break
        idx += seg_len
    return None


def _probe_webp_dimensions(data: bytes) -> tuple[int, int] | None:
    """Extract canvas width/height from a RIFF WebP header (VP8 / VP8L / VP8X)."""
    if len(data) < 20 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    riff_size = struct.unpack_from("<I", data, 4)[0]
    if riff_size < 12:
        return None
    chunk_id = data[12:16]
    chunk_size = struct.unpack_from("<I", data, 16)[0]
    if chunk_size + 12 > riff_size:
        return None
    if chunk_id == b"VP8 ":
        if chunk_size < 10 or len(data) < 30:
            return None
        if (data[20] & 0x01) != 0 or data[23:26] != b"\x9d\x01\x2a":
            return None
        w = struct.unpack_from("<H", data, 26)[0] & 0x3FFF
        h = struct.unpack_from("<H", data, 28)[0] & 0x3FFF
        return (w, h) if w > 0 and h > 0 else None
    if chunk_id == b"VP8L":
        if chunk_size < 5 or len(data) < 25 or data[20] != 0x2F:
            return None
        bits = struct.unpack_from("<I", data, 21)[0]
        w = (bits & 0x3FFF) + 1
        h = ((bits >> 14) & 0x3FFF) + 1
        return (w, h) if w > 0 and h > 0 else None
    if chunk_id == b"VP8X":
        if chunk_size < 10 or len(data) < 30:
            return None
        w = int.from_bytes(data[24:27], "little") + 1
        h = int.from_bytes(data[27:30], "little") + 1
        return (w, h) if w > 0 and h > 0 else None
    return None


def probe_image_bytes(data: bytes) -> ImageHeaderInfo | None:
    """Parse width, height, and codec from an in-memory bounded raster header prefix."""
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        w, h = struct.unpack(">II", data[16:24])
        return ImageHeaderInfo(w, h, "png") if w > 0 and h > 0 else None
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        w, h = struct.unpack("<HH", data[6:10])
        return ImageHeaderInfo(w, h, "gif") if w > 0 and h > 0 else None
    if data.startswith(b"BM") and len(data) >= 26:
        w, h_raw = struct.unpack("<ii", data[18:26])
        h = abs(h_raw)
        return ImageHeaderInfo(w, h, "bmp") if w > 0 and h > 0 else None
    if data.startswith(b"\xff\xd8"):
        dims = _probe_jpeg_dimensions(data)
        return ImageHeaderInfo(dims[0], dims[1], "jpeg") if dims is not None else None
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        dims = _probe_webp_dimensions(data)
        return ImageHeaderInfo(dims[0], dims[1], "webp") if dims is not None else None
    return None


def probe_image_file(path: Path) -> ImageHeaderInfo | None:
    """Inspect a raster image file's bounded header without loading the whole file."""
    try:
        if not path.is_file():
            return None
        with path.open("rb") as handle:
            head = handle.read(MAX_IMAGE_HEADER_BYTES)
    except OSError:
        return None
    return probe_image_bytes(head)
