"""Run one video FFmpeg command so that a cancelled job stops it at once."""

from __future__ import annotations

import time
from collections.abc import Sequence

from podcast_mcp.engines.ffmpeg import runtime as ffmpeg_runtime
from podcast_mcp.util import process
from podcast_mcp.util.project_state import current_cancel_check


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
