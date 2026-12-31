"""The threads a job manager started, so that its shutdown can wait for them to end."""

from __future__ import annotations

import logging
import threading
import time
import weakref
from collections.abc import Callable

from podcast_mcp.services.jobs.job import Job

logger = logging.getLogger(__name__)

SHUTDOWN_WAIT_S = 10.0


class JobThreads:
    def __init__(self) -> None:
        self._threads: weakref.WeakSet[threading.Thread] = weakref.WeakSet()

    def start(self, run: Callable[[Job], None], job: Job) -> None:
        thread = threading.Thread(
            target=run, args=(job,), daemon=True, name=f"pipeline-job-{job.id}"
        )
        thread.start()
        self._threads.add(thread)

    def join(self) -> None:
        deadline = time.monotonic() + SHUTDOWN_WAIT_S
        for thread in list(self._threads):
            thread.join(max(0.0, deadline - time.monotonic()))
            if thread.is_alive():
                logger.warning("%s did not stop before shutdown", thread.name)
