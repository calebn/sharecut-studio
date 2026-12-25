"""The ``pipeline`` slot job: run or retry the steps through ``PipelineService``."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from filelock import Timeout

from podcast_mcp.models.actor import is_guest_author
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs.held_run_job import submit_approval
from podcast_mcp.services.media import restore_freed
from podcast_mcp.services.pipeline import (
    PipelineRetryUnavailable,
    PipelineRunIntent,
    PipelineService,
    admit_agent_run,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.progress.task import raise_if_cancel_requested
from podcast_mcp.util.project_state import PROJECT_BUSY_CODE, busy_message

if TYPE_CHECKING:
    from podcast_mcp.services.jobs.held_run_job import HeldApproval
    from podcast_mcp.services.jobs.job import Job
    from podcast_mcp.services.jobs.reporter import JobProgressReporter
_REJECTED = "Not applied: the request was rejected"


def _settle_approval(job: Job, held: HeldApproval) -> None:
    """Check the approved run, then approve its item; a failure before that leaves it pending."""
    from podcast_mcp.services.document_sync import (
        DocumentSyncService,
        host_command_result,
        owning,
        validate_payload,
    )

    def cancel_check() -> bool:
        return job.cancel_requested

    svc = DocumentSyncService.open(Path(job.project_path))
    project = restore_freed(svc.ws, cancel_check=cancel_check)
    item = next((e for e in project.edit_decisions if e.id == held.item_id), None)
    if item is None or item.command_proposal is None:
        raise CancelledProgress(_REJECTED)
    proposal = item.command_proposal
    payload = validate_payload(proposal.command_type, proposal.payload)
    job.config = dict(admit_agent_run(project, payload))
    with owning({held.item_id}), svc.ws.transaction() as locked:
        raise_if_cancel_requested(cancel_check)
        if all(e.id != held.item_id for e in locked.edit_decisions):
            raise CancelledProgress(_REJECTED)
        reply = host_command_result(submit_approval(svc, held, "run"))
    if held.item_id not in reply.get("approved_ids", []):
        stayed: Mapping[str, Any] = next(iter(reply.get("held") or []), {})
        raise CodedValueError(
            stayed.get("reason") or "The approval did not go through",
            code=stayed.get("code") or "replay_not_applied",
        )


def run_pipeline_job(job: Job, reporter: JobProgressReporter) -> tuple[str, dict[str, Any] | None]:
    path = Path(job.project_path)

    def cancel_check() -> bool:
        return job.cancel_requested

    if job.cancel_requested:
        raise CancelledProgress(job.cancelled_message())
    if job.held is not None:
        try:
            _settle_approval(job, job.held)
        except Timeout as exc:
            raise CodedValueError(busy_message(exc), code=PROJECT_BUSY_CODE) from exc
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
