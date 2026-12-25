from typing import TYPE_CHECKING

from podcast_mcp.util.lazy_exports import resolve_export

if TYPE_CHECKING:
    from podcast_mcp.services.jobs.audio_edits import run_audio_edit
    from podcast_mcp.services.jobs.events import (
        JOB_EVENT_QUEUE_MAX,
        LIVE_JOB_STATUSES,
        TERMINAL_JOB_STATUSES,
        bind_job_manager,
        current_job_manager,
        job_events_hub,
        job_listener_count,
        publish_job_event,
    )
    from podcast_mcp.services.jobs.held_run_job import (
        HeldApproval,
        HeldRunConfig,
        live_held_run,
    )
    from podcast_mcp.services.jobs.job import (
        GUEST_EXPORT_KINDS,
        GUEST_PIPELINE_KINDS,
        GUEST_RENDER_KINDS,
        GUEST_SPEAKER_KINDS,
        BootstrapSlotBusyError,
        Job,
        JobKind,
        JobOrigin,
        JobSlotBusyError,
        StepTiming,
        guest_job_done,
        guest_job_projection,
        guest_job_view,
        guest_status_view,
        guest_visible_job,
        job_in_project,
        job_visible_to_share,
    )
    from podcast_mcp.services.jobs.job_results import GuestJob, GuestJobsStatus, JobSnapshot
    from podcast_mcp.services.jobs.manager import (
        JobManager,
        hosted_job_manager,
        shared_job_manager,
        studio_job_manager,
    )
    from podcast_mcp.services.jobs.reporter import AgentJobFanInReporter, SsePublishReporter
    from podcast_mcp.services.jobs.setup_runs import SetupRunQueue

__all__ = [
    "GUEST_EXPORT_KINDS",
    "GUEST_PIPELINE_KINDS",
    "GUEST_RENDER_KINDS",
    "GUEST_SPEAKER_KINDS",
    "JOB_EVENT_QUEUE_MAX",
    "LIVE_JOB_STATUSES",
    "TERMINAL_JOB_STATUSES",
    "AgentJobFanInReporter",
    "BootstrapSlotBusyError",
    "GuestJob",
    "GuestJobsStatus",
    "HeldApproval",
    "HeldRunConfig",
    "Job",
    "JobKind",
    "JobManager",
    "JobOrigin",
    "JobSlotBusyError",
    "JobSnapshot",
    "SetupRunQueue",
    "SsePublishReporter",
    "StepTiming",
    "bind_job_manager",
    "current_job_manager",
    "guest_job_done",
    "guest_job_projection",
    "guest_job_view",
    "guest_status_view",
    "guest_visible_job",
    "hosted_job_manager",
    "job_events_hub",
    "job_in_project",
    "job_listener_count",
    "job_visible_to_share",
    "live_held_run",
    "publish_job_event",
    "run_audio_edit",
    "shared_job_manager",
    "studio_job_manager",
]

_MODULE_BY_NAME = {
    "JOB_EVENT_QUEUE_MAX": "events",
    "LIVE_JOB_STATUSES": "events",
    "TERMINAL_JOB_STATUSES": "events",
    "AgentJobFanInReporter": "reporter",
    "BootstrapSlotBusyError": "job",
    "GuestJob": "job_results",
    "GuestJobsStatus": "job_results",
    "Job": "job",
    "JobKind": "job",
    "JobManager": "manager",
    "JobOrigin": "job",
    "JobSlotBusyError": "job",
    "JobSnapshot": "job_results",
    "SetupRunQueue": "setup_runs",
    "SsePublishReporter": "reporter",
    "StepTiming": "job",
    "GUEST_EXPORT_KINDS": "job",
    "GUEST_PIPELINE_KINDS": "job",
    "GUEST_RENDER_KINDS": "job",
    "GUEST_SPEAKER_KINDS": "job",
    "guest_job_done": "job",
    "guest_job_projection": "job",
    "guest_job_view": "job",
    "guest_status_view": "job",
    "guest_visible_job": "job",
    "job_events_hub": "events",
    "job_in_project": "job",
    "job_listener_count": "events",
    "job_visible_to_share": "job",
    "publish_job_event": "events",
    "run_audio_edit": "audio_edits",
    "bind_job_manager": "events",
    "current_job_manager": "events",
    "shared_job_manager": "manager",
    "studio_job_manager": "manager",
    "hosted_job_manager": "manager",
    "HeldApproval": "held_run_job",
    "HeldRunConfig": "held_run_job",
    "live_held_run": "held_run_job",
}


def __getattr__(name: str) -> object:
    return resolve_export(name, package=__name__, namespace=globals(), modules=_MODULE_BY_NAME)
