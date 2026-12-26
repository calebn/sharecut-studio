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


#: FFmpeg is looked at many times a second, so a step this long is time asleep.
_ASLEEP_SEC = 5.0


class SleptDuringRunError(process.CalledProcessError):
    """FFmpeg failed in a run during which the computer slept, which can break an encoder."""


class LateAfterSleepError(process.TimeoutExpired):
    """FFmpeg took too long in a run during which the computer slept."""


class _AwakeClock:
    """The seconds this computer was awake. ``time.monotonic`` counts on during sleep on Windows
    and stands still elsewhere, where only the wall clock shows it."""

    def __init__(self) -> None:
        self.awake_sec = 0.0
        self.slept = False
        self._last = time.monotonic(), time.time()

    def tick(self) -> None:
        now = time.monotonic(), time.time()
        step, wall_step = (new - old for new, old in zip(now, self._last, strict=True))
        self._last = now
        self.slept = self.slept or max(step, wall_step) > _ASLEEP_SEC
        self.awake_sec += min(step, _ASLEEP_SEC)


def run_video_ffmpeg(argv: Sequence[str], timeout_sec: float) -> None:
    """Run ffmpeg for up to *timeout_sec* of time awake; inside a ``render_cancel_scope`` a
    cancel stops the run itself."""
    cancel_check = current_cancel_check()
    clock = _AwakeClock()

    def stop_requested() -> bool:
        clock.tick()
        if clock.awake_sec >= timeout_sec:
            late = LateAfterSleepError if clock.slept else process.TimeoutExpired
            raise late(list(argv), timeout_sec)
        return cancel_check is not None and cancel_check()

    try:
        ffmpeg_runtime._run_cancellable(list(argv), stop_requested)
    except process.CalledProcessError as exc:
        clock.tick()
        if not clock.slept or is_disk_full(exc):
            raise
        raise SleptDuringRunError(exc.returncode, exc.cmd, exc.output, exc.stderr) from exc
