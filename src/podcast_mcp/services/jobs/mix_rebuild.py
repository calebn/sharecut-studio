"""The premix rebuild as the job manager sees it: whether one is live, waiting it out, and telling
open tabs when one starts or ends."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from podcast_mcp.services.jobs.events import LIVE_JOB_STATUSES
from podcast_mcp.services.jobs.job import Job, JobSlotBusyError

if TYPE_CHECKING:
    from podcast_mcp.services.jobs.catalog import JobCatalog

MIX_REBUILD_MAX_SEC = 900.0
MIX_STILL_UPDATING = "The mix is still updating. Try again when it finishes."


class MixRebuild:
    """The job manager's handling of the live ``render_preview`` job."""

    _catalog: JobCatalog
    wait: Callable[..., Job]

    def _wait_out_mix_rebuild(self, scope: str, deadline: float) -> None:
        while (rebuild := self._live_mix_rebuild(scope)) is not None:
            try:
                self.wait(rebuild, timeout=max(0.0, deadline - time.monotonic()))
            except TimeoutError:
                raise JobSlotBusyError(MIX_STILL_UPDATING) from None

    def mix_rebuild_until(self, project_path: Path) -> float | None:
        """Epoch second a live premix rebuild of *project_path* stops counting, else ``None``.

        Derived from the live ``render_preview`` job, so it clears itself when the job
        finishes, is cancelled or dies; the cap only bounds a job that never ends.
        """
        job = self._live_mix_rebuild(str(project_path.resolve()))
        if job is None:
            return None
        started = job.started_wall_at if job.started_wall_at is not None else job.created_wall_at
        until = started + MIX_REBUILD_MAX_SEC
        return until if until > time.time() else None

    def _live_mix_rebuild(self, scope: str) -> Job | None:
        with self._catalog._lock:
            job = self._catalog._job
        if (
            job is not None
            and job.kind == "render_preview"
            and job.project_path == scope
            and job.status in LIVE_JOB_STATUSES
        ):
            return job
        return None

    @staticmethod
    def _announce_mix_rebuild(job: Job) -> None:
        """Push the premix's rebuilding flag to open tabs when a premix rebuild starts or ends."""
        if job.kind != "render_preview":
            return
        from podcast_mcp.services.document_sync import notify_document_changed

        notify_document_changed(job.project_path)


__all__ = ["MIX_REBUILD_MAX_SEC", "MIX_STILL_UPDATING", "MixRebuild"]
