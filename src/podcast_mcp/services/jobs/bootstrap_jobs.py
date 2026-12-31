"""Bootstrap slot lifecycle mixin for JobManager (independent of ``_spawn``)."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from podcast_mcp.services.jobs.events import LIVE_JOB_STATUSES, TERMINAL_JOB_STATUSES
from podcast_mcp.services.jobs.job import BootstrapSlotBusyError, Job
from podcast_mcp.services.jobs.reporter import JobProgressReporter
from podcast_mcp.services.pipeline import BootstrapRequest, model_spec
from podcast_mcp.util.progress import CancelledProgress, ProgressReporter

if TYPE_CHECKING:
    from podcast_mcp.services.jobs.catalog import JobCatalog
    from podcast_mcp.services.jobs.job_threads import JobThreads

logger = logging.getLogger(__name__)


class BootstrapJobStarts:
    """First-run model download slot on ``JobManager``."""

    _catalog: JobCatalog
    _closed: bool
    _job_threads: JobThreads
    _model_removal_lock: threading.Lock

    @staticmethod
    def _cancel_slot(job: Job | None, job_id: str | None) -> Job | None:
        raise NotImplementedError

    @staticmethod
    def _invoke_bootstrap(
        components: list[str] | None,
        *,
        whisper_model: str | None = None,
        force: bool = False,
        progress: ProgressReporter | None = None,
        cancel_check: Callable[[], bool] | None = None,
        on_result: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> Mapping[str, Any]:
        raise NotImplementedError

    def start_bootstrap(
        self,
        *,
        components: list[str] | None = None,
        whisper_model: str | None = None,
        force: bool = False,
    ) -> tuple[Job, bool]:
        """First-run model download in the second slot: at most one, independent of ``_spawn``.

        Returns the job and whether it was already running. A request the live job already
        covers (see ``BootstrapRequest.covered_by``) joins it. Any other request while one
        runs, or while it is stopping, raises ``BootstrapSlotBusyError``, and so does a retry
        of a component the live job already failed: the slot holds one job, so the retry
        waits for it to end rather than joining a failure.
        """
        request = BootstrapRequest.of(
            components, whisper_model=whisper_model, force=force, catalog_only=True
        )
        with self._model_removal_lock, self._catalog._lock:
            if self._closed:
                raise BootstrapSlotBusyError(
                    "Studio is shutting down. Reopen Studio to download models.",
                    running=[],
                    cancelling=True,
                )
            current = self._catalog._bootstrap_job
            if current is not None and current.status in LIVE_JOB_STATUSES:
                running = list(current.components)
                live = BootstrapRequest(tuple(running), current.whisper_model, current.force)
                retries_failed = not set(request.components).isdisjoint(current.failed_components)
                if not current.cancel_requested and not retries_failed and request.covered_by(live):
                    return current, True
                raise BootstrapSlotBusyError(
                    "The running download is stopping; try again in a moment"
                    if current.cancel_requested
                    else f"Another download is already running ({', '.join(running)}); "
                    "try again when it finishes",
                    running=running,
                    cancelling=current.cancel_requested,
                )
            if current is not None and current.status in TERMINAL_JOB_STATUSES:
                self._catalog._archive_bootstrap_locked(current)
            job = Job.bootstrap(
                uuid.uuid4().hex[:12],
                list(request.components),
                whisper_model=request.whisper_model,
                force=request.force,
            )
            self._catalog._bootstrap_job = job

            try:
                self._job_threads.start(self._run_bootstrap_job, job)
            except Exception:
                self._catalog._bootstrap_job = current
                raise
        return job, False

    @staticmethod
    def _note_result(job: Job, name: str, info: Mapping[str, Any]) -> None:
        if not info.get("ok"):
            with job._lock:
                job.failed_components.append(name)

    def get_bootstrap_job(self, job_id: str | None = None) -> Job | None:
        return self._catalog.get_bootstrap_job(job_id)

    def cancel_bootstrap(self, job_id: str | None = None) -> Job | None:
        with self._catalog._lock:
            return self._cancel_slot(self._catalog._bootstrap_job, job_id)

    def _run_bootstrap_job(self, job: Job) -> None:
        job.status = "running"
        job.started_at = time.monotonic()
        job.publish({"type": "status", "job": job.snapshot()})
        reporter = JobProgressReporter(job)
        try:
            if job.cancel_requested:
                raise CancelledProgress("cancelled before it started")
            result = self._invoke_bootstrap(
                job.components or None,
                whisper_model=job.whisper_model,
                force=job.force,
                progress=reporter,
                cancel_check=lambda: job.cancel_requested,
                on_result=lambda name, info: self._note_result(job, name, info),
            )
            with job._lock:
                if job.cancel_requested:
                    job.status = "cancelled"
                    job.message = job.cancelled_message()
                elif not result.get("ok", False):
                    job.status = "error"
                    first = next(
                        (
                            info
                            for info in (result.get("results") or {}).values()
                            if isinstance(info, Mapping) and not info.get("ok")
                        ),
                        {},
                    )
                    job.failure = first.get("failure")
                    job.error = first.get("error") or "Bootstrap failed"
                    job.message = job.error
                else:
                    job.status = "ok"
                    job.message = "Bootstrap complete"
                    if unloadable := [
                        model_spec(name).label
                        for name, info in (result.get("results") or {}).items()
                        if isinstance(info, Mapping) and info.get("loads") is False
                    ]:
                        job.message = (
                            f"Download finished, but {', '.join(unloadable)} "
                            "cannot be loaded on this machine"
                        )
                job.result = dict(result)
                job.finished_at = time.monotonic()
        except Exception as exc:
            if isinstance(exc, CancelledProgress):
                logger.info("bootstrap job %s cancelled", job.id)
            else:
                logger.exception("bootstrap job %s failed", job.id)
            with job._lock:
                if job.cancel_requested:
                    job.status = "cancelled"
                    job.message = job.cancelled_message()
                else:
                    job.status = "error"
                    job.error = job.message = "The download could not be completed."
                job.finished_at = time.monotonic()
        finally:
            reporter.close()
        job.publish({"type": "done", "job": job.snapshot()})
