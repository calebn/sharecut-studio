"""Tests for bounded raster image header prober (PNG/JPEG/WebP/GIF/BMP)."""

from __future__ import annotations

import struct
from pathlib import Path

from podcast_mcp.engines.video_image_probe import (
    MAX_IMAGE_HEADER_BYTES,
    ImageHeaderInfo,
    probe_image_bytes,
    probe_image_file,
)


def _png_bytes(w: int, h: int) -> bytes:
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", len(ihdr)) + b"IHDR" + ihdr + b"\x00" * 4


def _jpeg_bytes(w: int, h: int, *, marker: int = 0xC0, extra_app: int = 16) -> bytes:
    app0 = b"\xff\xe0" + struct.pack(">H", 2 + extra_app) + b"\x00" * extra_app
    sof = b"\xff" + bytes([marker]) + struct.pack(">HBHHB", 11, 8, h, w, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + app0 + b"\xff\xff" + sof + b"\xff\xd9"


def _webp_vp8(
    w: int, h: int, *, keyframe: bool = True, start_code: bytes = b"\x9d\x01\x2a"
) -> bytes:
    frame_tag = bytes([0x00 if keyframe else 0x01, 0x00, 0x00])
    payload = frame_tag + start_code + struct.pack("<HH", w, h)
    return (
        b"RIFF"
        + struct.pack("<I", 12 + len(payload))
        + b"WEBP"
        + b"VP8 "
        + struct.pack("<I", len(payload))
        + payload
    )


def _webp_vp8l(w: int, h: int, *, sig: int = 0x2F) -> bytes:
    bits = ((w - 1) & 0x3FFF) | (((h - 1) & 0x3FFF) << 14)
    payload = bytes([sig]) + struct.pack("<I", bits)
    return (
        b"RIFF"
        + struct.pack("<I", 12 + len(payload))
        + b"WEBP"
        + b"VP8L"
        + struct.pack("<I", len(payload))
        + payload
    )


def _webp_vp8x(w: int, h: int) -> bytes:
    payload = b"\x10\x00\x00\x00" + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little")
    return (
        b"RIFF"
        + struct.pack("<I", 12 + len(payload))
        + b"WEBP"
        + b"VP8X"
        + struct.pack("<I", len(payload))
        + payload
    )


def test_probe_image_bytes_valid_formats() -> None:
    assert probe_image_bytes(_png_bytes(400, 800)) == ImageHeaderInfo(400, 800, "png")
    assert probe_image_bytes(_jpeg_bytes(600, 900)) == ImageHeaderInfo(600, 900, "jpeg")
    assert probe_image_bytes(_jpeg_bytes(1280, 720, marker=0xC2)) == ImageHeaderInfo(
        1280, 720, "jpeg"
    )
    assert probe_image_bytes(_webp_vp8(1920, 1080)) == ImageHeaderInfo(1920, 1080, "webp")
    assert probe_image_bytes(_webp_vp8l(500, 500)) == ImageHeaderInfo(500, 500, "webp")
    assert probe_image_bytes(_webp_vp8x(3840, 2160)) == ImageHeaderInfo(3840, 2160, "webp")
    assert probe_image_bytes(
        b"GIF89a" + struct.pack("<HH", 320, 240) + b"\x00" * 4
    ) == ImageHeaderInfo(320, 240, "gif")
    assert probe_image_bytes(
        b"BM" + b"\x00" * 16 + struct.pack("<ii", 640, -480)
    ) == ImageHeaderInfo(640, 480, "bmp")


def test_probe_image_bytes_rejects_corrupt_and_zero_dimensions() -> None:
    bad_inputs = [
        b"",
        b"not-an-image",
        _png_bytes(0, 100),
        _png_bytes(100, 0),
        _png_bytes(400, 800)[:20],
        _jpeg_bytes(0, 900),
        _jpeg_bytes(600, 0),
        b"\xff\xd8\xff\xda\x00\x02",  # SOS before SOF
        b"\xff\xd8\xff\xc0\x00\x05\x08\x01\x00",  # truncated SOF seg_len
        _webp_vp8(0, 1080),
        _webp_vp8(1920, 1080, keyframe=False),
        _webp_vp8(1920, 1080, start_code=b"\x00\x01\x2a"),
        _webp_vp8l(1280, 720, sig=0x2E),
        b"RIFF"
        + struct.pack("<I", 8)
        + b"WEBP"
        + b"VP8L"
        + struct.pack("<I", 5)
        + b"\x2f\x00\x00\x00\x00",
        b"GIF87a" + struct.pack("<HH", 0, 100),
        b"BM" + b"\x00" * 16 + struct.pack("<ii", 640, 0),
    ]
    for blob in bad_inputs:
        assert probe_image_bytes(blob) is None


def test_probe_image_file_bounded_read_and_oserror_safety(tmp_path: Path) -> None:
    big_png = tmp_path / "large.png"
    big_png.write_bytes(_png_bytes(400, 800) + b"\x00" * (MAX_IMAGE_HEADER_BYTES + 10_000))
    assert probe_image_file(big_png) == ImageHeaderInfo(400, 800, "png")

    missing = tmp_path / "missing.png"
    assert probe_image_file(missing) is None
    directory = tmp_path / "dir"
    directory.mkdir()
    assert probe_image_file(directory) is None
