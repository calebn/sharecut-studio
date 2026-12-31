from __future__ import annotations

import logging
import threading
import time
import weakref
from collections.abc import Callable

from podcast_mcp.services.jobs.job import Job
from podcast_mcp.util.process import detached_children, kill_detached_children

logger = logging.getLogger(__name__)

SHUTDOWN_WAIT_S = 10.0
KILLED_WAIT_S = 2.0


class JobThreads:
    def __init__(self) -> None:
        self._threads: weakref.WeakSet[threading.Thread] = weakref.WeakSet()

    def start(self, run: Callable[[Job], None], job: Job) -> None:
        def detached() -> None:
            with detached_children():
                run(job)

        thread = threading.Thread(target=detached, daemon=True, name=f"pipeline-job-{job.id}")
        thread.start()
        self._threads.add(thread)

    def join(self) -> None:
        if not self._wait(SHUTDOWN_WAIT_S):
            return
        kill_detached_children()
        for thread in self._wait(KILLED_WAIT_S):
            logger.warning("%s did not stop before shutdown", thread.name)

    def _wait(self, timeout: float) -> list[threading.Thread]:
        deadline = time.monotonic() + timeout
        for thread in list(self._threads):
            thread.join(max(0.0, deadline - time.monotonic()))
        return [thread for thread in list(self._threads) if thread.is_alive()]
