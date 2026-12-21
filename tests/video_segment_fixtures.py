from __future__ import annotations

import struct
import subprocess
from pathlib import Path

FIXTURE_FFMPEG = "/usr/bin/ffmpeg"
_CONTAINERS = {b"moov", b"trak", b"mdia", b"moof", b"traf"}


def make_mp4(
    path: Path,
    *,
    seconds: float = 2.0,
    fps: int = 15,
    size: str = "320x240",
    fragmented: bool = False,
    audio: bool = False,
    video: bool = True,
    ts_offset: float = 0.0,
    faststart: bool = False,
) -> Path:
    cmd = [FIXTURE_FFMPEG, "-y", "-hide_banner", "-loglevel", "error"]
    inputs: list[str] = []
    if video:
        inputs += ["-f", "lavfi", "-i", f"color=c=navy:s={size}:r={fps}:d={seconds}"]
    if audio or not video:
        inputs += ["-f", "lavfi", "-i", f"sine=frequency=440:d={seconds}"]
    cmd += inputs
    if video:
        cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-bf", "2", "-g", str(fps)]
    if audio or not video:
        cmd += ["-c:a", "aac"]
    if ts_offset:
        cmd += ["-output_ts_offset", str(ts_offset)]
    flags = (
        "frag_keyframe+empty_moov+default_base_moof"
        if fragmented
        else "+faststart"
        if faststart
        else "+use_metadata_tags"
    )
    cmd += ["-movflags", flags, str(path)]
    subprocess.run(cmd, check=True, capture_output=True)
    return path


def _walk(data: bytearray, start: int, end: int, visit: object) -> None:
    pos = start
    while pos + 8 <= end:
        size, kind = struct.unpack_from(">I4s", data, pos)
        header = 8
        if size == 1:
            size = struct.unpack_from(">Q", data, pos + 8)[0]
            header = 16
        if size == 0:
            size = end - pos
        if size < header:
            return
        body = pos + header
        if kind in _CONTAINERS:
            _walk(data, body, pos + size, visit)
        else:
            visit(kind, data, body, pos + size)
        pos += size


def shift_fragment_clock(path: Path, seconds: float) -> None:
    data = bytearray(path.read_bytes())
    timescale: list[int] = []

    def read_scale(kind: bytes, buf: bytearray, body: int, end: int) -> None:
        if kind == b"mdhd" and not timescale:
            version = buf[body]
            offset = body + (20 if version == 1 else 12)
            timescale.append(struct.unpack_from(">I", buf, offset)[0])

    _walk(data, 0, len(data), read_scale)
    ticks = round(seconds * timescale[0])

    def shift(kind: bytes, buf: bytearray, body: int, end: int) -> None:
        if kind != b"tfdt":
            return
        if buf[body] == 1:
            value = struct.unpack_from(">Q", buf, body + 4)[0]
            struct.pack_into(">Q", buf, body + 4, value + ticks)
        else:
            value = struct.unpack_from(">I", buf, body + 4)[0]
            struct.pack_into(">I", buf, body + 4, value + ticks)

    _walk(data, 0, len(data), shift)
    path.write_bytes(bytes(data))
