"""The progress bar and the Cancel of reading a camera file in full, which can take minutes."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines.video_identity import StreamHashProgress
from podcast_mcp.util.progress import ProgressTask, resolve_progress_task
from podcast_mcp.util.progress.task import raise_if_cancel_requested
from podcast_mcp.util.text import size_of_text

_CANCELLED = "Camera file check cancelled"


@dataclass
class WholeRead:
    _task: ProgressTask
    _cancel_check: Callable[[], bool] | None
    _path: Path | None = None
    #: For several files in a row: whose turn it is, and the bytes before it and in all.
    _turn: str = ""
    _before: int = 0
    _total: int | None = None

    def stopped(self) -> bool:
        """False, or raise ``CancelledProgress``: what a hash asks between two pieces."""
        raise_if_cancel_requested(self._cancel_check, _CANCELLED)
        return False

    def file_of_many(self, turn: str, before: int, total: int) -> None:
        """The next file starts, as in "3 of 24", with one bar for the *total* bytes of them all."""
        self._turn, self._before, self._total, self._path = f"{turn}: ", before, total, None

    def on_read(self, path: Path, now: StreamHashProgress) -> None:
        total = self._total or now.total_bytes or 1
        if path != self._path:  # the bar starts again for another copy
            self._path, self._task.current = path, int(100 * self._before / total)
        self._task.advance_to(
            int(100 * (self._before + now.bytes_read) / total),
            total=100,
            message=f"{self._turn}Reading {path.name}, "
            f"{size_of_text(now.bytes_read, now.total_bytes)}",
        )


@contextmanager
def whole_read(first: str, cancel_check: Callable[[], bool] | None) -> Iterator[WholeRead]:
    """*first* says what goes on until the reading starts."""
    with resolve_progress_task("video_relink", "Check camera file") as task:
        read = WholeRead(task, cancel_check)
        read.stopped()
        task.message(first)
        yield read
