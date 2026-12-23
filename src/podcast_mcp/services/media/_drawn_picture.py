"""Run ffmpeg for one picture that the app shows over the video."""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path

from podcast_mcp.util import process
from podcast_mcp.util.binaries import FFmpegPairResolutionError, resolve_ffmpeg
from podcast_mcp.util.coded_error import CodedValueError

_TIMEOUT_SEC = 15.0


def draw_picture(
    build: Callable[[str, Path, Path], tuple[str, ...]], *, ffmpeg_bin: str | None = None
) -> bytes:
    """The picture that the command of *build* writes.

    *build* gets the ffmpeg to run, a folder for its own files, which is gone afterwards, and
    the file to write.
    """
    try:
        bin_path = ffmpeg_bin if ffmpeg_bin is not None else resolve_ffmpeg()
    except FFmpegPairResolutionError:
        raise CodedValueError("ffmpeg is unavailable.", code="ffmpeg_unavailable") from None
    with tempfile.TemporaryDirectory(prefix="sharecut-picture-") as name:
        folder = Path(name)
        picture = folder / "picture"
        argv = build(bin_path, folder, picture)
        try:
            process.run(argv, capture_output=True, check=True, timeout=_TIMEOUT_SEC)
            drawn = picture.read_bytes()
        except (process.CalledProcessError, process.TimeoutExpired, OSError) as exc:
            raise _failed() from exc
    if not drawn:
        raise _failed()
    return drawn


def _failed() -> CodedValueError:
    return CodedValueError("The picture could not be drawn.", code="picture_failed")
