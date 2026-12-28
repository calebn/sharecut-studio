"""FFmpeg argv that reads the keyframes of a stretch of video, and when each one shows."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines.ffmpeg._video_args_common import _flt, _int, validate_cli_path
from podcast_mcp.engines.media_seek import MediaSeek

_SHOWN_AT = re.compile(rb"\bpts_time:\s*(-?\d+(?:\.\d+)?)")


@dataclass(frozen=True)
class KeyframeRead:
    """Raw BGR pictures on stdout, and on stderr a line for each that :meth:`times` reads."""

    argv: tuple[str, ...]
    seek_sec: float

    def times(self, stderr: bytes) -> list[float]:
        """When each picture shows, in seconds from the start of the file."""
        return [self.seek_sec + float(at) for at in _SHOWN_AT.findall(stderr)]


def build_keyframe_read(
    source_path: str | Path,
    start_sec: float,
    end_sec: float,
    size: tuple[int, int],
    *,
    most: int,
    ffmpeg_bin: str = "ffmpeg",
) -> KeyframeRead:
    """Read at *size* the keyframes from *start_sec* to *end_sec*, and at the *most* so many.

    FFmpeg leaves the packets of all other frames in the file, so a minute takes about as long as
    one exact frame. A little from before the start can come along.
    """
    seek = MediaSeek.at(_flt(start_sec, "start_sec"), lead_sec=0.0)
    width, height = (_int(side, "size", minimum=2) for side in size)
    argv = (
        validate_cli_path(ffmpeg_bin, "ffmpeg_bin", allow_in_process_bin=True),
        *("-hide_banner", "-nostats", "-nostdin", "-loglevel", "info"),
        *("-skip_frame", "nokey", "-discard:v", "nokey"),
        *seek.input_args(end_sec=_flt(end_sec, "end_sec")),
        *("-i", validate_cli_path(source_path, "source_path"), "-an", "-sn", "-dn"),
        *("-vf", f"scale={width}:{height},setsar=1,showinfo=checksum=0"),
        *("-fps_mode", "passthrough", "-frames:v", str(_int(most, "most", minimum=1))),
        *("-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"),
    )
    return KeyframeRead(argv, seek.seek_us / 1_000_000)
