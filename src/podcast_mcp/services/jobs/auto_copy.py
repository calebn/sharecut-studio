"""Studio copies new originals to the project's bucket by itself.

It looks at the project Studio serves. A run is due when an original starts waiting for the
project's bucket: the project is opened, gains a file (a landed take, an import), is switched to a
bucket, or gets its bucket connected. One flag says another run is due, so nothing queues. A
person's action that needs the copy stopped takes over through ``yielding``. It can still be
refused: a copy that has not stopped ``YIELD_WAIT_SEC`` after it was asked to keeps its slot, so
starting or approving a copy, or Free up space, gets ``JobSlotBusyError``. So does a caller that
holds the project lock (approving a held copy) and gets no turn within
``LOCKED_CALLER_WAIT_SEC``. Only a person's Stop (``person_stop``) drops a due run.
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
from podcast_mcp.services.jobs.job import JobSlotBusyError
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
# How long a caller that holds the project lock waits for its turn in ``yielding``. It must not
# wait for good: a storage route holds the copy off first and takes that lock second. The wait for
# a running copy to stop comes after this one and is bounded by ``YIELD_WAIT_SEC``.
LOCKED_CALLER_WAIT_SEC = 2.0


class AutoCopy:
    def __init__(self, jobs: JobManager, served: Callable[[], str | None]) -> None:
        self._jobs = jobs
        self._served = served
        # Held by a look and by a person's action, so no copy starts while the action runs.
        self._lock = threading.RLock()
        self._project: str | None = None
        self._stamp: object = None
        self._seen: frozenset[tuple[str | None, str, int]] = frozenset()
        self._due = False
        self.job: Job | None = None

    def look_now(self) -> None:
        """Look without waiting, after a person changed where originals are kept."""
        with self._lock:
            self._stamp = None  # a saved bucket key leaves the project file as it was
            self.tick()

    def tick(self) -> None:
        """One look at the served project, starting a copy when one is due."""
        with self._lock:
            served = self._catch_up()
            if served is None:
                return
            self._look(Path(served))
            if self._due and self.job is None:
                self._start(Path(served))

    def _catch_up(self) -> str | None:
        """Take in an ended copy and a change of served project, and return that project."""
        self._settle()
        served = self._served()
        if served != self._project:
            self._project, self._stamp = served, None
            self._seen, self._due = frozenset(), False
        return served

    def _settle(self) -> None:
        job = self.job
        if job is None or job.status in LIVE_JOB_STATUSES:
            return
        if (
            (job.result or {}).get("stopped_for_recording")
            and not job.stopped_by_person
            and job.project_path == self._project
        ):
            self._due = True
        self.job = None

    def _waiting(self, project_path: Path) -> frozenset[tuple[str | None, str, int]]:
        """The originals a copy would take now: none while the project cannot use a bucket."""
        project = ProjectWorkspace.open(project_path, adopt=False).project
        usable, waiting = originals_to_copy(project)
        if not usable or project.storage is None:
            return frozenset()
        bucket = project.storage.byo_profile
        return frozenset((bucket, path, size) for path, size in waiting)

    def _look(self, project_path: Path) -> None:
        try:
            stamp = file_stamp(project_path).content
        except OSError:
            return
        if stamp == self._stamp:
            return
        self._stamp = stamp
        try:
            waiting = self._waiting(project_path)
        except Exception as exc:
            log.warning("automatic copy could not read the project: %s", type(exc).__name__)
            return
        if waiting - self._seen:
            self._due = True
        self._seen = waiting

    def _start(self, project_path: Path) -> None:
        try:
            if self._waiting(project_path):
                self.job = self._jobs.start_copy(project_path, automatic=True)
        except CodedError:
            return  # a room, a release, a fetch or another copy holds it: look again
        except Exception as exc:
            log.warning("automatic copy could not start: %s", type(exc).__name__)
        self._due = False

    def person_stop(self, job: Job) -> Job | None:
        """A person's Stop of a copy. What already waits is stopped too; only something new
        starts another."""
        with self._lock:
            job.stopped_by_person = True
            stopped = self._jobs.interrupt(job.id)
            if job.project_path == self._catch_up():
                self._look(Path(job.project_path))
                self._due = False
            return stopped

    @contextmanager
    def yielding(
        self, project_path: Path | None = None, *, holds_project_lock: bool = False
    ) -> Iterator[None]:
        """Stop the automatic copy (of ``project_path``, or any) for as long as the caller acts.

        A caller that holds the project lock waits ``LOCKED_CALLER_WAIT_SEC`` at most for its turn
        and is then refused with ``JobSlotBusyError``. A caller with its turn then waits up to
        ``YIELD_WAIT_SEC`` for a running copy to stop.
        """
        if not self._lock.acquire(timeout=LOCKED_CALLER_WAIT_SEC if holds_project_lock else -1):
            raise JobSlotBusyError("The automatic copy is busy. Try again in a moment.")
        try:
            job = self.job
            scope = None if project_path is None else str(project_path.resolve())
            if (
                job is not None
                and job.status in LIVE_JOB_STATUSES
                and scope in (None, job.project_path)
            ):
                self._jobs.interrupt(job.id)
                with contextlib.suppress(TimeoutError):
                    self._jobs.wait(job, timeout=YIELD_WAIT_SEC)
                if job.project_path == self._project and not job.stopped_by_person:
                    self._due = True
            yield
        finally:
            self._lock.release()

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
