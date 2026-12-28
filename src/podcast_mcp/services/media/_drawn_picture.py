"""Run ffmpeg for one picture that the app shows over the video."""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path

from podcast_mcp.engines.ffmpeg.video_picture_args import build_ass_picture_args
from podcast_mcp.util import process
from podcast_mcp.util.binaries import FFmpegPairResolutionError, resolve_ffmpeg
from podcast_mcp.util.coded_error import CodedValueError

_TIMEOUT_SEC = 15.0


def draw_picture(
    build: Callable[[str, Path], tuple[str, ...]], *, ffmpeg_bin: str | None = None
) -> bytes:
    """The picture that the command of *build* writes.

    *build* gets the ffmpeg to run and the file to write.
    """
    try:
        bin_path = ffmpeg_bin if ffmpeg_bin is not None else resolve_ffmpeg()
    except FFmpegPairResolutionError:
        raise CodedValueError("ffmpeg is unavailable.", code="ffmpeg_unavailable") from None
    with tempfile.TemporaryDirectory(prefix="sharecut-picture-") as name:
        picture = Path(name) / "picture"
        argv = build(bin_path, picture)
        try:
            process.run(argv, capture_output=True, check=True, timeout=_TIMEOUT_SEC)
            drawn = picture.read_bytes()
        except (process.CalledProcessError, process.TimeoutExpired, OSError) as exc:
            raise _failed() from exc
    if not drawn:
        raise _failed()
    return drawn


def draw_script(ass_text: str, *, width: int, height: int, ffmpeg_bin: str | None = None) -> bytes:
    """What the first second of *ass_text* draws on a see-through frame."""
    with tempfile.TemporaryDirectory(prefix="sharecut-script-") as name:
        script = Path(name) / "script.ass"
        script.write_text(ass_text, encoding="utf-8")
        return draw_picture(
            lambda ffmpeg, picture: build_ass_picture_args(
                script, picture, width=width, height=height, ffmpeg_bin=ffmpeg
            ),
            ffmpeg_bin=ffmpeg_bin,
        )


def _failed() -> CodedValueError:
    return CodedValueError("The picture could not be drawn.", code="picture_failed")
