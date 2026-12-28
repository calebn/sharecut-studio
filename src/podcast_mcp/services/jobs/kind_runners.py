from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from podcast_mcp.services.jobs.file_runs import (
    FileRun,
    run_daw_export,
    run_video_collect,
    run_video_export,
    run_video_frame,
    run_video_import,
    run_video_relink,
    run_video_sync,
)
from podcast_mcp.services.jobs.held_run_job import run_held_job
from podcast_mcp.services.jobs.pipeline_run_job import run_pipeline_job
from podcast_mcp.services.jobs.storage_jobs import run_storage_release, run_storage_sync

if TYPE_CHECKING:
    from podcast_mcp.services.jobs.job import Job
    from podcast_mcp.services.jobs.reporter import JobProgressReporter

KindRunner = Callable[["Job", "JobProgressReporter"], tuple[str, dict[str, Any] | None]]


def _writes_files(run: Callable[[Job], FileRun]) -> KindRunner:
    return lambda job, _reporter: run(job)


KIND_RUNNERS: Mapping[str, KindRunner] = MappingProxyType(
    {
        "daw_export": _writes_files(run_daw_export),
        "debleed": run_held_job,
        "pipeline": run_pipeline_job,
        "storage_release": run_storage_release,
        "storage_sync": run_storage_sync,
        "video_collect": _writes_files(run_video_collect),
        "video_export": _writes_files(run_video_export),
        "video_frame": _writes_files(run_video_frame),
        "video_import": _writes_files(run_video_import),
        "video_relink": _writes_files(run_video_relink),
        "video_sync": _writes_files(run_video_sync),
    }
)
