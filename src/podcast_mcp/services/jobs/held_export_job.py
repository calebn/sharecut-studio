"""The job of an approved audio or video export: fetch, settle the item, then render.

The render holds no project lock, so Studio stays usable for its minutes.
"""

from __future__ import annotations

import time
from collections.abc import Collection, Mapping
from functools import partial
from pathlib import Path
from typing import Any

from podcast_mcp.export.held_exports import NAMES_TAKEN
from podcast_mcp.export.names import ExportFilesExistError
from podcast_mcp.pipeline.steps import write_export_qc
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import ClipService
from podcast_mcp.services.jobs.held_run_job import settle_approval
from podcast_mcp.services.jobs.job import Job
from podcast_mcp.services.media import (
    SocialClipsRenderResult,
    VideoExportRequest,
    check_video_export,
    held_video_export,
    render_video_export,
    restore_freed,
    restore_video_originals,
)
from podcast_mcp.services.pipeline import (
    PipelineService,
    admit_export,
    held_run_defaults,
    reconcile_pending,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress.task import raise_if_cancel_requested


def _wait_for_reconcile(job: Job) -> None:
    from podcast_mcp.services.jobs.manager import (
        EXPORT_PREVIEW_WAIT_S,
        RECONCILE_POLL_S,
        TRANSCRIPT_STILL_UPDATING,
    )

    deadline = time.monotonic() + EXPORT_PREVIEW_WAIT_S
    while reconcile_pending(Path(job.project_path)):
        raise_if_cancel_requested(lambda: job.cancel_requested)
        if time.monotonic() >= deadline:
            raise CodedValueError(TRANSCRIPT_STILL_UPDATING, code="job_slot_busy")
        time.sleep(RECONCILE_POLL_S)


def render_video(
    job: Job,
    ws: ProjectWorkspace,
    request: VideoExportRequest,
    *,
    replaceable: Collection[str] | None = None,
) -> tuple[str, dict[str, Any]]:
    done = render_video_export(
        ws, request, cancel_check=lambda: job.cancel_requested, replaceable=replaceable
    )
    result = dict(done.to_dict())
    if not isinstance(done, SocialClipsRenderResult):
        return "Video exported", result
    with job._lock:
        job.message = None  # the last clip's
    return done.notice, {**result, "notice": done.notice}


def run_held_export(job: Job) -> tuple[str, dict[str, Any]]:
    """Run the approved export. It replaces only the files its request named, apart from the
    feed file and artwork copy an episode export refreshes."""
    cfg = job.config or {}
    command_type: str = cfg["command_type"]
    payload: Mapping[str, Any] = cfg["payload"]
    path = Path(job.project_path)
    ws = ProjectWorkspace.open(path)

    def cancel_check() -> bool:
        return job.cancel_requested

    video = None
    if command_type == "ExportVideo":
        video = held_video_export(ws, payload)
        check_video_export(ws, video)
        restore_video_originals(ws, video, cancel_check=cancel_check)
    else:
        restore_freed(ws, cancel_check=cancel_check)
    _wait_for_reconcile(job)
    payload = settle_approval(job, partial(admit_export, command_type=command_type))

    ws = ProjectWorkspace.open(path)
    files = payload["files"]
    try:
        if command_type == "ExportSocialClips":
            exported = ClipService(ws).export(
                payload["ids"],
                replaceable=files,
                cancel_check=cancel_check,
                require_all_ids=True,
            )
            return "Export complete", {
                "written": [Path(row[kind]).name for row in exported for kind in ("wav", "json")]
            }
        if video is not None:
            return render_video(job, ws, video, replaceable=files)
        service = PipelineService(ws)
        if command_type == "ExportPart":
            part = service.export_part(
                payload["start_s"],
                payload["end_s"],
                name=payload["name"],
                overwrite=True,
                cancel_check=cancel_check,
                replaceable=files,
                run_defaults=held_run_defaults(payload),
            )
            return "Export complete", part.job_result()
        defaults = held_run_defaults(payload)
        done = service.export_audio(
            cancel_check=cancel_check, replaceable=files, run_defaults=defaults
        )
        # It may be the export of an assistant's run, which leaves this report when it exports.
        write_export_qc(ProjectWorkspace.open(path).project, defaults=defaults)
        return "Export complete", dict(done.job_result())
    except ExportFilesExistError as exc:
        raise CodedValueError(NAMES_TAKEN, code="export_names_changed") from exc
