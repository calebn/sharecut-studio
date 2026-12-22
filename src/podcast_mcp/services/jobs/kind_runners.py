"""Job kinds that open their own project, dispatched before the manager opens one."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from podcast_mcp.services.jobs.file_runs import run_daw_export
from podcast_mcp.services.jobs.held_run_job import run_held_job

if TYPE_CHECKING:
    from podcast_mcp.services.jobs.job import Job
    from podcast_mcp.services.jobs.reporter import JobProgressReporter

KindRunner = Callable[["Job", "JobProgressReporter"], tuple[str, dict[str, Any] | None]]


def _daw_export(job: Job, _reporter: JobProgressReporter) -> tuple[str, dict[str, Any] | None]:
    return run_daw_export(job)


KIND_RUNNERS: Mapping[str, KindRunner] = MappingProxyType(
    {"daw_export": _daw_export, "debleed": run_held_job}
)
