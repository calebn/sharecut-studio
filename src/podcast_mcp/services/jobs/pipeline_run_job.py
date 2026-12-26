"""The ``pipeline`` slot job: run or retry the steps through ``PipelineService``."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from filelock import Timeout

from podcast_mcp.models.actor import is_guest_author
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs.held_run_job import settle_approval
from podcast_mcp.services.media import restore_freed
from podcast_mcp.services.pipeline import (
    PipelineRetryUnavailable,
    PipelineRunIntent,
    PipelineService,
    admit_agent_run,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.project_state import PROJECT_BUSY_CODE, busy_message

if TYPE_CHECKING:
    from podcast_mcp.models import EpisodeProject
    from podcast_mcp.services.jobs.job import Job
    from podcast_mcp.services.jobs.reporter import JobProgressReporter


def _settle_approval(job: Job) -> None:
    """Fetch freed originals, then settle the item with the settings this computer admits now."""

    def admit(project: EpisodeProject, payload: Mapping[str, Any]) -> None:
        job.config = dict(admit_agent_run(project, payload))

    ws = ProjectWorkspace.open(Path(job.project_path))
    try:
        restore_freed(ws, cancel_check=lambda: job.cancel_requested)
    except Timeout as exc:
        raise CodedValueError(busy_message(exc), code=PROJECT_BUSY_CODE) from exc
    settle_approval(job, admit)


def run_pipeline_job(job: Job, reporter: JobProgressReporter) -> tuple[str, dict[str, Any] | None]:
    path = Path(job.project_path)

    def cancel_check() -> bool:
        return job.cancel_requested

    if job.cancel_requested:
        raise CancelledProgress(job.cancelled_message())
    if job.held is not None:
        _settle_approval(job)
    if is_guest_author(job.author):
        ws = ProjectWorkspace.open(path, share_author=job.author)
    else:
        ws = ProjectWorkspace.open(path)
    svc = PipelineService(ws)

    def capture_retry(state: PipelineRunIntent | PipelineRetryUnavailable) -> None:
        with job._lock:
            job._retry_state = state

    if job._retry_source is not None:
        run_result = svc.retry(
            job._retry_source,
            progress=reporter,
            cancel_check=cancel_check,
            on_model_wait=capture_retry,
            on_step_reuse=reporter.record_step_reuse,
        )
    else:
        run_result = svc.run(
            from_step=job.from_step,
            only_step=job.only_step,
            skip_steps=job.skip_steps or None,
            progress=reporter,
            unattended=job.unattended,
            config=job.config,
            cancel_check=cancel_check,
            on_model_wait=capture_retry,
            on_step_reuse=reporter.record_step_reuse,
        )
    job.result_step, job.result_steps = run_result.last_step, list(run_result.steps)
    job_result = run_result.job_result()
    return "Pipeline complete", None if job_result is None else dict(job_result)
