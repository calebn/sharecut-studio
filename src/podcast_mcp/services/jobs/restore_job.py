from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs.catalog import JobCatalog
from podcast_mcp.services.jobs.events import LIVE_JOB_STATUSES
from podcast_mcp.services.jobs.job import Job, JobSlotBusyError
from podcast_mcp.services.jobs.storage_jobs import settle_held_transfer
from podcast_mcp.services.media import (
    ByoProfileStore,
    SourceRestoringError,
    cloud_only_paths,
    run_restore_job,
)
from podcast_mcp.util.progress import CancelledProgress

FETCH_FAILED = "The originals could not be fetched."


def _live_job(catalog: JobCatalog) -> Job | None:
    with catalog._lock:
        job = catalog._job
    return job if job is not None and job.status in LIVE_JOB_STATUSES else None


def start_restore(
    catalog: JobCatalog,
    spawn: Callable[..., Job],
    project_path: Path,
    *,
    everything: bool = False,
) -> str | None:
    """Start the fetch, or join the one running for this project. ``None``: the slot is taken."""
    current = _live_job(catalog)
    if current is None:
        start = partial(
            spawn,
            project_path,
            kind="storage_restore",
            label="Fetch originals",
            config={"everything": everything},
        )
        try:
            return start().id
        except JobSlotBusyError:
            current = _live_job(catalog)
    if (
        current is None
        or current.kind != "storage_restore"
        or current.project_path != str(project_path.resolve())
    ):
        return None
    if everything:
        with catalog._lock:
            current.config = {**(current.config or {}), "everything": True}
    return current.id


def refuse_while_restoring(catalog: JobCatalog, project_path: Path, kind: str) -> None:
    job = _live_job(catalog)
    if (
        kind != "storage_restore"
        and job is not None
        and job.kind == "storage_restore"
        and job.project_path == str(project_path.resolve())
    ):
        raise SourceRestoringError(
            "Your originals are being fetched back from your bucket. Try again in a moment.",
            job_id=job.id,
        )


def _wants_everything(job: Job) -> bool:
    return bool((job.config or {}).get("everything"))


def run_restore(
    ws: ProjectWorkspace, job: Job, cancel_check: Callable[[], bool]
) -> tuple[str, dict[str, int]]:
    """Run the fetch, and again if Get originals back joined a fetch of freed files only."""
    if job.held is not None:
        settle_held_transfer(job, FETCH_FAILED)
    while True:
        everything = _wants_everything(job)
        try:
            run_restore_job(ws, cancel_check, everything=everything)
        except CancelledProgress:
            # A fetch that a host cancel stopped while it waited still owes Get originals back.
            if everything or cancel_check() or not _wants_everything(job):
                raise
            continue
        if everything == _wants_everything(job):
            break
    remaining = len(cloud_only_paths(ws.reload(), ByoProfileStore()))
    done = "Some originals are still only in your bucket"
    return done if remaining else "Originals are back on this computer", {"remaining": remaining}
