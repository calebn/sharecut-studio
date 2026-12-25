"""Studio copies new originals to the project's bucket by itself.

It looks at the project Studio serves: when the project is opened with originals waiting, and when
the project file gains one (a landed take, an import). One flag says another run is due, so nothing
queues. It is never a reason to refuse a person: a start that needs the episode waits, and a
person's action that needs the copy stopped takes over through ``yielding``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs.events import LIVE_JOB_STATUSES
from podcast_mcp.services.media import originals_to_copy
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.fingerprint import file_stamp

if TYPE_CHECKING:
    from podcast_mcp.services.jobs.job import Job
    from podcast_mcp.services.jobs.manager import JobManager

log = logging.getLogger(__name__)

TICK_SEC = 2.0
# A copy stops between chunks, so only a stalled bucket call takes this long.
YIELD_WAIT_SEC = 10.0


class AutoCopy:
    def __init__(self, jobs: JobManager, served: Callable[[], str | None]) -> None:
        self._jobs = jobs
        self._served = served
        # Held by a look and by a person's action, so no copy starts while the action runs.
        self._lock = threading.RLock()
        self._project: str | None = None
        self._stamp: object = None
        self._seen: frozenset[tuple[str, int]] | None = None
        self._due = False
        self.job: Job | None = None

    def tick(self) -> None:
        """One look at the served project, starting a copy when one is due."""
        with self._lock:
            self._settle()
            served = self._served()
            if served != self._project:
                self._project, self._stamp, self._seen, self._due = served, None, None, False
            if served is None:
                return
            self._look(Path(served))
            if self._due and self.job is None:
                self._start(Path(served))

    def _settle(self) -> None:
        job = self.job
        if job is None or job.status in LIVE_JOB_STATUSES:
            return
        if (job.result or {}).get("stopped_for_recording") and job.project_path == self._project:
            self._due = True
        self.job = None

    def _originals(self, project_path: Path) -> tuple[bool, frozenset[tuple[str, int]]]:
        project = ProjectWorkspace.open(project_path, adopt=False).project
        return originals_to_copy(project)

    def _look(self, project_path: Path) -> None:
        """Note what is waiting whenever the project file changed."""
        try:
            stamp = file_stamp(project_path).content
        except OSError:
            return  # moved or deleted under us: nothing to read
        if stamp == self._stamp:
            return
        self._stamp = stamp
        try:
            usable, waiting = self._originals(project_path)
        except Exception as exc:
            log.warning("automatic copy could not read the project: %s", type(exc).__name__)
            return
        # Choosing a bucket starts nothing: what waited already is copied at the next opening.
        if usable and (waiting if self._seen is None else waiting - self._seen):
            self._due = True
        self._seen = waiting

    def _start(self, project_path: Path) -> None:
        try:
            usable, waiting = self._originals(project_path)
            if usable and waiting:
                self.job = self._jobs.start_copy(project_path, automatic=True)
        except CodedError:
            return  # a room, a release, a fetch or another copy holds it: look again
        except Exception as exc:
            log.warning("automatic copy could not start: %s", type(exc).__name__)
        self._due = False

    @contextmanager
    def yielding(self, project_path: Path | None = None) -> Iterator[None]:
        """Stop the automatic copy (of ``project_path``, or any) for as long as the caller acts."""
        with self._lock:
            job = self.job
            scope = None if project_path is None else str(project_path.resolve())
            if (
                job is not None
                and job.status in LIVE_JOB_STATUSES
                and scope in (None, job.project_path)
            ):
                self._jobs.cancel(job.id)
                with contextlib.suppress(TimeoutError):
                    self._jobs.wait(job, timeout=YIELD_WAIT_SEC)
                self._due = self._due or job.project_path == self._project
            yield

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        stop = threading.Event()

        def run() -> None:
            while not stop.wait(TICK_SEC):
                try:
                    self.tick()
                except Exception as exc:
                    log.warning("automatic copy failed: %s", type(exc).__name__)

        thread = threading.Thread(target=run, name="storage-auto-copy", daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            await asyncio.to_thread(thread.join, TICK_SEC)


__all__ = ["TICK_SEC", "YIELD_WAIT_SEC", "AutoCopy"]
