"""The Studio jobs that copy a project's originals to its bucket (``storage_sync``) and delete
the copied ones from this computer (``storage_release``).

Their snapshots go into diagnostics, so they hold counts, bytes and codes only: every message here
is fixed copy, and a failure keeps its code but never its text, which can name a bucket, an
endpoint or a profile.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs.held_run_job import settle_approval
from podcast_mcp.services.media import (
    HeldTransfer,
    ReleaseResult,
    SyncResult,
    SyncStep,
    check_can_release,
    freeable_paths,
    release_local,
    sync_project,
)
from podcast_mcp.services.record import room_in_use
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.progress import CancelledProgress, progress_task
from podcast_mcp.util.project_state import PROJECT_BUSY_CODE
from podcast_mcp.util.size_text import size_text

if TYPE_CHECKING:
    from podcast_mcp.models import EpisodeProject
    from podcast_mcp.services.jobs.auto_copy import AutoCopy
    from podcast_mcp.services.jobs.catalog import JobCatalog
    from podcast_mcp.services.jobs.job import Job
    from podcast_mcp.services.jobs.reporter import JobProgressReporter

log = logging.getLogger(__name__)

RECORDING_OPEN = "Copy after the take stops and guests leave the recording room."
STOPPED_FOR_RECORDING = "Stopped copying because the recording room is in use."
CHECK_STOPPED_FOR_RECORDING = "Stopped checking because the recording room is in use."
COPY_FAILED = "The copy could not run."
FREE_FAILED = "Freeing up space could not run."
WAITING_TO_FREE = "Waiting for ShareCut to finish with this episode"
_ROOM_CHECK_SEC = 1.0


class RoomWatch:
    """Whether the recording room has come into use, read at most once a second."""

    def __init__(self, ws: ProjectWorkspace) -> None:
        self._project = ws.project
        self._read_at = 0.0
        self.opened = False

    def open(self) -> bool:
        if not self.opened and time.monotonic() - self._read_at >= _ROOM_CHECK_SEC:
            self._read_at = time.monotonic()
            self.opened = room_in_use(self._project)
        return self.opened


def refuse_while_recording(ws: ProjectWorkspace) -> None:
    if room_in_use(ws.project, bypass_cache=True):
        raise CodedValueError(RECORDING_OPEN, code="storage_recording_open")


class _CopyStep(Protocol):
    @property
    def index(self) -> int: ...
    @property
    def files(self) -> int: ...
    @property
    def done_bytes(self) -> int: ...
    @property
    def total_bytes(self) -> int: ...


class _FreeStep(_CopyStep, Protocol):
    @property
    def waiting(self) -> bool: ...


def copy_line(step: _CopyStep, verb: str) -> str:
    return (
        f"{verb} {step.index} of {step.files} · "
        f"{size_text(step.done_bytes)} of {size_text(step.total_bytes)}"
    )


_SAID_TO_THE_HOST = frozenset(
    {"storage_target_changed", "storage_recording_open", PROJECT_BUSY_CODE}
)


def settle_held_transfer(job: Job, failed: str) -> None:
    """Settle an approved copy or get-back against the same profile and bucket.

    A refusal that names no file, bucket or profile keeps its words; any other says ``failed``.
    """

    def admit(project: EpisodeProject, payload: Mapping[str, Any]) -> None:
        HeldTransfer.check_target(project, payload)

    try:
        settle_approval(job, admit)
    except CodedValueError as exc:
        if exc.code in _SAID_TO_THE_HOST:
            raise
        raise CodedValueError(failed, code=exc.code) from None


def _originals(count: int) -> str:
    return f"{count} original{'' if count == 1 else 's'}"


def _outcome(result: SyncResult) -> tuple[str, dict[str, Any]]:
    stored = sum(1 for i in result.items if i["state"] == "stored" and i["error"] is None)
    wire = result.wire()
    total = len(result.items)
    counts: dict[str, Any] = {
        "total": total,
        "stored": stored,
        "uploaded": wire["uploaded"],
        "failed": wire["failed"],
        "codes": sorted({i["error"] for i in result.items if i["error"] is not None}),
        "verify_only": result.verify_only,
    }
    of = "" if stored == total else f"{stored} of "
    done = "Checked" if result.verify_only else "Copied"
    return f"{done} {of}{_originals(total)}.", counts


def run_storage_sync(job: Job, reporter: JobProgressReporter) -> tuple[str, dict[str, Any]]:
    ws = ProjectWorkspace.open(Path(job.project_path), adopt=False)
    if job.held is not None and not job.cancel_requested:
        refuse_while_recording(ws)
        settle_held_transfer(job, COPY_FAILED)
    verify_only = bool((job.config or {}).get("verify_only"))
    verb = "Checking" if verify_only else "Copying"
    room = RoomWatch(ws)

    def cancel_check() -> bool:
        return job.cancel_requested or room.open()

    try:
        if job.cancel_requested:
            raise CancelledProgress("cancelled before it started")
        # boto3 reports sent bytes on its own threads, where no reporter is bound.
        with progress_task("storage-copy", f"{verb} originals", reporter=reporter) as task:

            def report(step: SyncStep) -> None:
                task.advance_to(
                    step.done_bytes, total=step.total_bytes, message=copy_line(step, verb)
                )

            result = sync_project(
                str(ws.path), verify_only=verify_only, cancel_check=cancel_check, on_step=report
            )
    except CancelledProgress:
        if job.cancel_requested or not room.opened:
            raise
        stopped = CHECK_STOPPED_FOR_RECORDING if verify_only else STOPPED_FOR_RECORDING
        return stopped, {"stopped_for_recording": True}
    except CodedError as exc:
        raise CodedValueError(COPY_FAILED, code=exc.code) from None
    except Exception as exc:
        log.warning("storage copy job failed: %s", type(exc).__name__)
        raise CodedValueError(COPY_FAILED, code="storage_sync_failed") from None
    return _outcome(result)


def _freed(result: ReleaseResult) -> tuple[str, dict[str, Any]]:
    wire = result.wire()
    released, kept = wire["released"], wire["failures"]
    counts: dict[str, Any] = {
        "released": released,
        "kept": kept,
        "bytes_freed": wire["bytes_freed"],
        "codes": sorted({i["error"] for i in result.items if i["error"] is not None}),
        "stopped": result.stopped,
    }
    left = f" {kept} {'was' if kept == 1 else 'were'} kept." if kept else ""
    return f"Freed {_originals(released)}.{left}", counts


def run_storage_release(job: Job, reporter: JobProgressReporter) -> tuple[str, dict[str, Any]]:
    ws = ProjectWorkspace.open(Path(job.project_path), adopt=False)
    try:
        if job.cancel_requested:
            raise CancelledProgress("cancelled before it started")
        with progress_task("storage-free", "Freeing up space", reporter=reporter) as task:

            def report(step: _FreeStep) -> None:
                line = WAITING_TO_FREE if step.waiting else copy_line(step, "Freeing")
                task.advance_to(step.done_bytes, total=step.total_bytes)
                task.message(line)

            result = release_local(
                str(ws.path),
                sources=freeable_paths(ws.project),
                apply=True,
                cancel_check=lambda: job.cancel_requested,
                on_step=report,
            )
    except CancelledProgress:
        raise
    except CodedError as exc:
        raise CodedValueError(FREE_FAILED, code=exc.code) from None
    except Exception as exc:
        log.warning("storage release job failed: %s", type(exc).__name__)
        raise CodedValueError(FREE_FAILED, code="storage_release_failed") from None
    return _freed(result)


class StorageJobStarts:
    """The job manager's Storage starts, on its single-flight ``_spawn``, and a person's Stop."""

    _spawn: Callable[..., Job]
    auto_copy: AutoCopy
    _catalog: JobCatalog
    interrupt: Callable[[str | None], Job | None]

    def cancel(self, job_id: str | None = None) -> Job | None:
        """A person's Stop. ``interrupt`` cancels without meaning that."""
        with self._catalog._lock:
            job = self._catalog.slot_job_by_id_locked(job_id)
        if job is not None and job.copies_originals:
            return self.auto_copy.person_stop(job)
        return self.interrupt(job_id)

    def start_copy(
        self, project_path: Path, *, verify_only: bool = False, automatic: bool = False
    ) -> Job:
        def validate() -> None:
            refuse_while_recording(ProjectWorkspace.open(project_path, adopt=False))

        start = partial(
            self._spawn,
            project_path,
            kind="storage_sync",
            label="Check copies" if verify_only else "Copy originals",
            config={"verify_only": verify_only, "automatic": automatic},
            validate=validate,
        )
        if automatic:
            return start()
        with self.auto_copy.yielding():
            return start()

    def start_release(self, project_path: Path) -> Job:
        def validate() -> None:
            check_can_release(ProjectWorkspace.open(project_path, adopt=False).project)

        with self.auto_copy.yielding(project_path):
            return self._spawn(
                project_path, kind="storage_release", label="Free up space", validate=validate
            )
