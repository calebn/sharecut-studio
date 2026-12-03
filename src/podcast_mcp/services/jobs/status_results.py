from typing_extensions import TypedDict

from podcast_mcp.services.jobs.job_results import JobSnapshot


class JobsStatus(TypedDict):
    running: bool
    job: JobSnapshot | None
    jobs: list[JobSnapshot]
    running_count: int
