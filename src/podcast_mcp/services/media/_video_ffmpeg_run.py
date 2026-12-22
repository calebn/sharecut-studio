"""Run one video FFmpeg command so that a cancelled job stops it at once."""

from __future__ import annotations

import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager

from podcast_mcp.engines.ffmpeg import runtime as ffmpeg_runtime
from podcast_mcp.util import process
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import current_cancel_check
from podcast_mcp.util.write_failure import is_disk_full


@contextmanager
def disk_full_said_plainly() -> Iterator[None]:
    """Turn a disk that filled up anywhere in an export into words the user can act on."""
    try:
        yield
    except (process.CalledProcessError, OSError) as exc:
        if not is_disk_full(exc):
            raise
        raise CodedValueError(
            "The disk is full, so the video export stopped. Free some space, then export again.",
            code="disk_full",
        ) from exc


def run_video_ffmpeg(argv: Sequence[str], timeout_sec: float) -> None:
    """Run ffmpeg; inside a ``render_cancel_scope`` a cancel stops the run itself."""
    cancel_check = current_cancel_check()
    if cancel_check is None:
        process.run(argv, check=True, capture_output=True, timeout=timeout_sec)
        return
    deadline = time.monotonic() + timeout_sec

    def stop_requested() -> bool:
        if time.monotonic() >= deadline:
            raise process.TimeoutExpired(list(argv), timeout_sec)
        return cancel_check()

    ffmpeg_runtime._run_cancellable(list(argv), stop_requested)
