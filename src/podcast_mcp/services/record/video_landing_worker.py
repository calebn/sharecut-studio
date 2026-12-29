from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

from filelock import BaseFileLock as FileLock
from filelock import Timeout

from podcast_mcp.models import record_artifacts_dir
from podcast_mcp.project.io import resolve_project_path
from podcast_mcp.services.record.video_landing_cycle import VideoLandingCycle, WorkerMemory
from podcast_mcp.services.record.video_landing_land import land_staged_row
from podcast_mcp.services.record.video_segment_probe import VideoSegmentFacts, probe_staged_video
from podcast_mcp.services.record.video_segment_store import VideoSegmentRow, VideoSegmentState
from podcast_mcp.services.session_sync import session_dir_for_workspace
from podcast_mcp.util.file_locks import exclusive_file_lock
from podcast_mcp.util.object_store import ObjectStoreClient, resolve_object_store_client
from podcast_mcp.util.video_gate import video_enabled

log = logging.getLogger(__name__)

POLL_SECONDS = 15.0
JOIN_SECONDS = 30.0
LAND_NOW_WAIT_SECONDS = 10.0
LOCK_NAME = "video-landing.lock"


def _resolve_store_client() -> ObjectStoreClient | None:
    try:
        return resolve_object_store_client(None)
    except RuntimeError as exc:
        log.warning("object store client unavailable (%s)", type(exc).__name__)
        return None


def _never() -> bool:
    return False


def _lock(workspace: Path) -> FileLock:
    return exclusive_file_lock(record_artifacts_dir(workspace) / LOCK_NAME)


def land_staged_now(
    project_file: Path, rows: Sequence[VideoSegmentRow], *, done: Callable[[], None]
) -> None:
    """Land these ``staged`` rows in this process. A row that has to wait stays ``staged``.
    If a worker holds the lock, every row stays ``staged`` for that worker to land."""
    lock = _lock(project_file.parent)
    try:
        lock.acquire(timeout=LAND_NOW_WAIT_SECONDS)
    except Timeout:
        return
    try:
        cycle = VideoLandingCycle(
            project_file=project_file,
            memory=WorkerMemory(started_ns=time.time_ns()),
            client_factory=_resolve_store_client,
            clock=time.time_ns,
            probe=probe_staged_video,
            cancel=_never,
        )
        for row in rows:
            current = cycle.store().get(row.key)
            if current is not None and current.state is VideoSegmentState.STAGED:
                try:
                    land_staged_row(cycle, current)
                except Exception as exc:
                    log.warning("video landing deferred (%s)", type(exc).__name__)
            done()
    finally:
        lock.release()


class VideoLandingWorker:
    def __init__(
        self,
        project_path_provider: Callable[[], Path | None],
        *,
        client_factory: Callable[[], ObjectStoreClient | None] = _resolve_store_client,
        clock: Callable[[], int] = time.time_ns,
        probe: Callable[..., VideoSegmentFacts] = probe_staged_video,
        poll_seconds: float = POLL_SECONDS,
    ) -> None:
        self._provider = project_path_provider
        self._client_factory = client_factory
        self._clock = clock
        self._probe = probe
        self._poll_seconds = poll_seconds
        self._wake = threading.Event()
        self._memory = WorkerMemory(started_ns=clock())
        self._thread: threading.Thread | None = None

    def wake(self) -> None:
        self._wake.set()

    def thread_started(self) -> bool:
        return self._thread is not None

    def process_once(self, cancel: Callable[[], bool] | None = None) -> bool:
        if not video_enabled():
            return False
        project = self._provider()
        if project is None:
            return False
        entry = resolve_project_path(project)
        workspace = entry.parent
        if not (session_dir_for_workspace(workspace) / "sync.db").is_file():
            return False
        lock = _lock(workspace)
        try:
            lock.acquire(timeout=0)
        except Timeout:
            return False
        try:
            cycle = VideoLandingCycle(
                project_file=entry,
                memory=self._memory,
                client_factory=self._client_factory,
                clock=self._clock,
                probe=self._probe,
                cancel=cancel or _never,
            )
            return cycle.run()
        finally:
            lock.release()

    def _run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            self._wake.clear()
            try:
                while not stop.is_set() and self.process_once(stop.is_set):
                    pass
            except Exception as exc:
                log.warning("video landing cycle failed (%s)", type(exc).__name__)
            if stop.is_set():
                return
            self._wake.wait(self._poll_seconds)

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        if not video_enabled():
            yield
            return
        stop = threading.Event()
        self._wake.clear()
        thread = threading.Thread(
            target=self._run, args=(stop,), name="video-landing-worker", daemon=True
        )
        self._thread = thread
        thread.start()
        try:
            yield
        finally:
            stop.set()
            self._wake.set()
            await asyncio.to_thread(thread.join, JOIN_SECONDS)
            if thread.is_alive():
                log.warning("video landing worker still stopping after %.0f s", JOIN_SECONDS)
            self._thread = None


__all__ = ["VideoLandingWorker"]
