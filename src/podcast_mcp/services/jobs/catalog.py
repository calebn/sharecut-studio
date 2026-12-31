"""Job identity and bounded history: the pipeline slot, live agent jobs and finished lookups."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

from podcast_mcp.services.app import WorkspaceQuiescingError, assert_workspace_admitted
from podcast_mcp.services.jobs.events import LIVE_JOB_STATUSES
from podcast_mcp.services.jobs.job import Job, JobKind, JobSlotBusyError
from podcast_mcp.services.jobs.job_results import JobSnapshot
from podcast_mcp.services.jobs.status_results import JobsStatus

_AGENT_LIVE_LIMIT = 8
_BOOTSTRAP_RECENT = 3
VIDEO_JOB_KINDS: frozenset[JobKind] = frozenset(
    {
        "video_export",
        "video_collect",
        "video_sync",
        "video_import",
        "video_relink",
        "video_frame",
    }
)
# Kinds that run beside the main slot. The kinds of one side slot run one at a time. A video job can
# take an hour and a copy to a bucket longer, so neither may block a mix refresh or an audio export.
SIDE_SLOTS: Mapping[JobKind, str] = MappingProxyType(
    {**dict.fromkeys(VIDEO_JOB_KINDS, "video"), "storage_sync": "storage"}
)
# Which live job the status names first. A long side job never hides a main-slot one.
_PRIMARY_RANK: Mapping[JobKind, int] = MappingProxyType(
    {"storage_sync": 0, **dict.fromkeys(VIDEO_JOB_KINDS, 1)}
)


# Jobs in different slots that still may not run together on one episode: freeing space deletes
# originals that these jobs read.
_EXCLUDED_BY_FREEING: Mapping[JobKind, str] = MappingProxyType(
    {
        "storage_sync": "A copy to your bucket",
        "video_export": "A video export",
        "video_sync": "A camera sync",
        "video_import": "A camera import",
        "video_relink": "A camera file check",
        "video_frame": "An auto-frame of all shots",
    }
)


def _clash(starting: JobKind, live: JobKind) -> str | None:
    if starting == "storage_release":
        what = _EXCLUDED_BY_FREEING.get(live)
    elif live == "storage_release" and starting in _EXCLUDED_BY_FREEING:
        what = "Freeing up space"
    else:
        what = None
    return None if what is None else f"{what} is still running. Try again when it finishes."


def _busy_message(kind: JobKind) -> str:
    """What a start of *kind* is told while the slot it needs is taken."""
    what = (
        "A video export, Collect media, a camera import, a camera sync, a camera file check or an "
        "auto-frame of all shots"
        if kind in VIDEO_JOB_KINDS
        else "Another job"
    )
    return f"{what} is still running. Try again when it finishes."


def assert_job_workspace_admitted(project_path: Path | str) -> None:
    """Reject job starts or adoptions targeting a quiescing workspace as ``JobSlotBusyError``."""
    if not project_path:
        return
    try:
        assert_workspace_admitted(Path(project_path).resolve().parent)
    except WorkspaceQuiescingError as exc:
        raise JobSlotBusyError(str(exc), code=exc.code) from exc


class JobCatalog:
    """Owns job identity and bounded history.

    Caller-held lock methods are suffixed ``_locked`` or documented at the method.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._job: Job | None = None
        self._side_jobs: dict[str, Job] = {}
        self._finished: dict[str, Job] = {}
        self._finished_order: list[str] = []
        self._finished_limit = 8
        self._agent_live_limit = _AGENT_LIVE_LIMIT
        self._agent_live: dict[str, Job] = {}
        self._agent_claims: dict[str, Job] = {}
        self._agent_latest: Job | None = None
        self._served_project: str | None = None
        # The download slot is independent of the pipeline slot: neither blocks the other.
        self._bootstrap_job: Job | None = None
        self._bootstrap_finished: dict[str, Job] = {}

    def set_served_project(self, project_path: Path | str | None) -> None:
        """Set the project identity used by standalone agent-progress wraps."""
        with self._lock:
            self._served_project = (
                str(Path(project_path).expanduser().resolve()) if project_path is not None else None
            )

    @property
    def served_project(self) -> str | None:
        with self._lock:
            return self._served_project

    def slot_job_locked(self, kind: JobKind) -> Job | None:
        """The latest job in the slot that *kind* uses."""
        slot = SIDE_SLOTS.get(kind)
        return self._job if slot is None else self._side_jobs.get(slot)

    def set_slot_job_locked(self, kind: JobKind, job: Job | None) -> None:
        slot = SIDE_SLOTS.get(kind)
        if slot is None:
            self._job = job
        elif job is None:
            self._side_jobs.pop(slot, None)
        else:
            self._side_jobs[slot] = job

    def _slot_jobs_locked(self) -> list[Job]:
        main = [] if self._job is None else [self._job]
        return [*main, *self._side_jobs.values()]

    @staticmethod
    def cancel_slot_locked(
        job: Job | None, job_id: str | None, *, shutdown: bool = False
    ) -> Job | None:
        if job is None or (job_id is not None and job.id != job_id):
            return None
        if job.status in LIVE_JOB_STATUSES:
            job.interrupted_by_shutdown = shutdown
            job.cancel_requested = True
            job.message = "Cancel requested…"
        return job

    def interrupt_all_locked(self) -> None:
        for job in self._slot_jobs_locked():
            if not job.cancel_requested:
                self.cancel_slot_locked(job, job.id, shutdown=True)
        self.cancel_slot_locked(self._bootstrap_job, None)

    def slot_jobs(self) -> list[Job]:
        """The latest job of every slot."""
        with self._lock:
            return self._slot_jobs_locked()

    def slot_job_by_id_locked(self, job_id: str | None) -> Job | None:
        """The job with *job_id* in any slot."""
        return next((job for job in self._slot_jobs_locked() if job.id == job_id), None)

    def _running_jobs_locked(self) -> list[Job]:
        running = [job for job in self._slot_jobs_locked() if job.status in LIVE_JOB_STATUSES]
        running.extend(job for job in self._agent_live.values() if job.status in LIVE_JOB_STATUSES)
        return running

    def _awaited_jobs_locked(self) -> list[Job]:
        return [job for job in self._running_jobs_locked() if not job.automatic]

    def _visible_jobs_locked(self) -> list[Job]:
        seen = {job.id: job for job in self._slot_jobs_locked()}
        for job in self._agent_live.values():
            seen[job.id] = job
        if self._agent_latest is not None:
            seen.setdefault(self._agent_latest.id, self._agent_latest)
        # Recent archives so status poll can resolve a job after a successor
        # replaced ``_job`` (waitForPipelineJob / followExportJob).
        for job_id in reversed(self._finished_order):
            archived = self._finished.get(job_id)
            if archived is not None:
                seen.setdefault(archived.id, archived)
        return list(seen.values())

    def _primary_job_locked(self, scope: str | None = None) -> Job | None:
        running = [
            job for job in self._awaited_jobs_locked() if scope is None or job.project_path == scope
        ]
        if running:
            return max(running, key=lambda j: (_PRIMARY_RANK.get(j.kind, 2), j.started_at or 0.0))
        candidates = [
            job
            for job in (self._job, *self._side_jobs.values(), self._agent_latest)
            if job is not None
            and not job.automatic
            and (scope is None or job.project_path == scope)
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda job: job.started_at or 0.0)

    def status(self, project_path: str | None = None) -> JobsStatus:
        """Snapshot of pipeline/activity jobs, optionally scoped to a project.

        When ``project_path`` is given, only jobs for that project are
        included, so switching projects does not leak another project's
        finished job into the activity pill. ``None`` keeps the legacy
        unfiltered behavior.

        An automatic copy is listed in ``jobs`` only: ``running``, ``running_count`` and
        ``job`` are about work someone is waiting on.
        """
        with self._lock:
            scope = (
                str(Path(project_path).expanduser().resolve()) if project_path is not None else None
            )
            running = [
                job
                for job in self._awaited_jobs_locked()
                if scope is None or job.project_path == scope
            ]
            jobs = [
                job
                for job in self._visible_jobs_locked()
                if scope is None or job.project_path == scope
            ]
            primary = self._primary_job_locked(scope=scope)
            return {
                "running": bool(running),
                "job": None if primary is None else primary.snapshot(),
                "jobs": [job.snapshot() for job in jobs],
                "running_count": len(running),
            }

    def recent_snapshots(self, *, limit: int = 10) -> list[JobSnapshot]:
        """Last ≤ ``limit`` job snapshots for a diagnostics bundle.

        Recent model downloads come first (the live one, then up to ``_BOOTSTRAP_RECENT - 1``
        finished), since a failed download is the only job carrying a failure cause.
        """
        with self._lock:
            seen: set[str] = set()
            downloads: list[Job] = []
            candidates = [self._bootstrap_job] if self._bootstrap_job is not None else []
            candidates.extend(reversed(self._bootstrap_finished.values()))
            for download in candidates:
                if download.id not in seen and len(downloads) < _BOOTSTRAP_RECENT:
                    seen.add(download.id)
                    downloads.append(download)
            live: list[Job] = []
            for job in self._running_jobs_locked():
                if job.id not in seen:
                    seen.add(job.id)
                    live.append(job)
            for job in self._slot_jobs_locked():
                if job.id not in seen:
                    seen.add(job.id)
                    live.append(job)
            for job in self._agent_live.values():
                if job.id not in seen:
                    seen.add(job.id)
                    live.append(job)
            finished: list[Job] = []
            for job_id in reversed(self._finished_order):
                archived = self._finished.get(job_id)
                if archived is None or archived.id in seen:
                    continue
                seen.add(archived.id)
                finished.append(archived)
            # Running jobs are what a stuck-job report is about: they never lose their place
            # to older finished ones when the list is capped.
            room = max(0, limit - len(downloads) - len(live))
            ordered = [*downloads, *finished[:room], *live]
            return [job.snapshot() for job in ordered[:limit]]

    def listening_job(self, task_id: str) -> Job | None:
        """The live slot or agent job with SSE listeners that owns ``task_id``."""
        with self._lock:
            for job in (*self._slot_jobs_locked(), *self._agent_live.values()):
                if (
                    job.status in LIVE_JOB_STATUSES
                    and job.has_listeners()
                    and job.owns_task(task_id)
                ):
                    return job
            return None

    def get_job(self, job_id: str | None = None) -> Job | None:
        with self._lock:
            if job_id is None:
                return self._job
            for job in self._slot_jobs_locked():
                if job.id == job_id:
                    return job
            live = self._agent_live.get(job_id)
            if live is not None:
                return live
            if self._agent_latest is not None and self._agent_latest.id == job_id:
                return self._agent_latest
            return self._finished.get(job_id)

    def get_bootstrap_job(self, job_id: str | None = None) -> Job | None:
        with self._lock:
            if job_id is None:
                return self._bootstrap_job
            if self._bootstrap_job is not None and self._bootstrap_job.id == job_id:
                return self._bootstrap_job
            return self._bootstrap_finished.get(job_id)

    def live_export_job(self, project_path: Path | str) -> Job | None:
        """Return the live server export job for *project_path*, if any."""
        return self.live_run_job(project_path, kinds=frozenset({"export"}))

    def live_run_job(self, project_path: Path | str, *, kinds: frozenset[JobKind]) -> Job | None:
        """Return the live main-slot job of one of *kinds* for *project_path*, if any."""
        scope = str(Path(project_path).resolve())
        with self._lock:
            job = self._job
            if (
                job is not None
                and job.kind in kinds
                and job.status in LIVE_JOB_STATUSES
                and job.project_path == scope
            ):
                return job
            return None

    def assert_slot_available(self, project_path: Path | str, kind: JobKind) -> None:
        assert_job_workspace_admitted(project_path)
        with self._lock:
            self.assert_slot_available_locked(project_path, kind)

    def assert_slot_available_locked(self, project_path: Path | str, kind: JobKind) -> None:
        assert_job_workspace_admitted(project_path)
        current = self.slot_job_locked(kind)
        if current is not None and current.status in LIVE_JOB_STATUSES:
            raise JobSlotBusyError(_busy_message(kind))
        scope = str(Path(project_path).resolve())
        for job in self._slot_jobs_locked():
            live_here = job.status in LIVE_JOB_STATUSES and job.project_path == scope
            if live_here and (refusal := _clash(kind, job.kind)) is not None:
                raise JobSlotBusyError(refusal)

    def adopt_agent_job(
        self,
        *,
        tool_id: str,
        label: str,
        claim: str,
        project_path: str = "",
    ) -> Job:
        """Create or reuse an agent job. Does not take the pipeline single-flight lock."""
        assert_job_workspace_admitted(project_path)
        evicted: list[Job] = []
        with self._lock:
            existing = self._agent_claims.get(claim)
            if existing is not None:
                return existing
            path = str(Path(project_path).expanduser().resolve()) if project_path else ""
            if not path and self._served_project is not None:
                path = self._served_project
            if not path and self._job is not None:
                path = self._job.project_path
            while len(self._agent_live) >= self._agent_live_limit:
                oldest = min(
                    self._agent_live.values(),
                    key=lambda row: row.started_at or 0.0,
                )
                self._forget_agent_locked(oldest)
                self._archive_job(oldest)
                evicted.append(oldest)
            job = Job(
                id=uuid.uuid4().hex[:12],
                project_path=path,
                from_step=None,
                only_step=None,
                kind="agent",
                label=label,
                tool_id=tool_id,
                status="running",
                started_at=time.monotonic(),
                last_progress_at=time.time(),
                message=label,
            )
            self._agent_live[job.id] = job
            self._agent_claims[claim] = job
            self._agent_latest = job
        for old in evicted:
            with old._lock:
                if old.status in LIVE_JOB_STATUSES:
                    old.status = "cancelled"
                    old.message = "Replaced by newer activity"
                    old.finished_at = time.monotonic()
            old.publish({"type": "done", "job": old.snapshot()})
        job.publish({"type": "status", "job": job.snapshot()})
        return job

    def complete_agent_job(
        self,
        job: Job,
        *,
        status: str,
        message: str | None = None,
        error: str | None = None,
    ) -> None:
        """Mark an agent job terminal. Idempotent if already finished."""
        with job._lock:
            if job.status in LIVE_JOB_STATUSES:
                job.status = status
                job.finished_at = time.monotonic()
                if message is not None:
                    job.message = message
                if error is not None:
                    job.error = error
        with self._lock:
            present = job.id in self._agent_live or any(
                claimed is job for claimed in self._agent_claims.values()
            )
            if not present:
                return
            self._forget_agent_locked(job)
            self._archive_job(job)
        job.publish({"type": "done", "job": job.snapshot()})

    def _forget_agent_locked(self, job: Job) -> None:
        self._agent_live.pop(job.id, None)
        drop = [key for key, claimed in self._agent_claims.items() if claimed is job]
        for key in drop:
            self._agent_claims.pop(key, None)

    def _archive_bootstrap_locked(self, job: Job) -> None:
        """Keep a finished download findable by id, the newest ``_finished_limit`` only."""
        if job.id in self._bootstrap_finished:
            return
        self._bootstrap_finished[job.id] = job
        while len(self._bootstrap_finished) > self._finished_limit:
            del self._bootstrap_finished[next(iter(self._bootstrap_finished))]

    def _archive_job(self, job: Job) -> None:
        """Keep a finished job findable by id (caller holds ``_lock``)."""
        if job.id in self._finished:
            return
        self._finished[job.id] = job
        self._finished_order.append(job.id)
        while len(self._finished_order) > self._finished_limit:
            old_id = self._finished_order.pop(0)
            self._finished.pop(old_id, None)
