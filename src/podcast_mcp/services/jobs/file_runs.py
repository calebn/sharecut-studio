"""What the jobs that write one set of files do: a bounce, an export, a DAW session, a video
render, the copies of Collect media, a listen to the camera files, a check of one or an auto-frame."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from podcast_mcp.export.daw_format import DawFormat
from podcast_mcp.export.names import BOUNCES_DIRNAME
from podcast_mcp.models.editorial import ExactRangeTarget
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs.held_export_job import render_video, run_held_export
from podcast_mcp.services.jobs.job import Job
from podcast_mcp.services.pipeline import ExportTarget, PipelineService

FileRun = tuple[str, dict[str, Any]]


def run_daw_export(job: Job) -> FileRun:
    from podcast_mcp.services.media import export_daw_archive

    file_id = export_daw_archive(
        Path(job.project_path),
        DawFormat((job.config or {})["format"]),
        job.id,
        lambda: job.cancel_requested,
    )
    return "DAW session exported", {"file_ids": [file_id]}


def run_bounce(ws: ProjectWorkspace, job: Job, cancel_check: Callable[[], bool]) -> FileRun:
    from podcast_mcp.services.media import BounceRequest, BounceService

    cfg = job.config or {}
    exact = cfg.get("exact_range")
    paths = BounceService(ws).bounce(
        BounceRequest(
            track_ids=cfg.get("track_ids"),
            start_s=cfg.get("start_s"),
            end_s=cfg.get("end_s"),
            formats=cfg.get("formats"),
            exact_range=ExactRangeTarget.model_validate(exact) if exact else None,
        ),
        cancel_check=cancel_check,
    )
    return "Bounce complete", {
        "paths": [str(p) for p in paths],
        "file_ids": [f"{BOUNCES_DIRNAME}/{p.name}" for p in paths],
    }


def run_export(
    svc: PipelineService,
    job: Job,
    variant_target: ExportTarget | None,
    cancel_check: Callable[[], bool],
) -> FileRun:
    if job.held is not None:
        return run_held_export(job)
    cfg = job.config or {}
    if cfg.get("range"):
        part = svc.export_part(
            cfg["range"]["start_s"],
            cfg["range"]["end_s"],
            cfg.get("formats"),
            name=cfg["range"].get("name"),
            overwrite=bool(cfg["range"].get("overwrite")),
            cancel_check=cancel_check,
        )
        return "Export complete", part.job_result()
    if variant_target is not None:
        v = svc.export_variant(
            variant_target, cfg.get("formats"), cancel_check=cancel_check, job_id=job.id
        )
        return "Export complete", dict(v.job_result())
    canonical_export = svc.export_audio(
        cfg.get("formats"), cancel_check=cancel_check, job_id=job.id
    )
    return "Export complete", dict(canonical_export.job_result())


def run_video_export(job: Job) -> FileRun:
    if job.held is not None:
        return run_held_export(job)
    ws = ProjectWorkspace.open(Path(job.project_path))
    return render_video(job, ws, (job.config or {})["request"])


def run_video_collect(job: Job) -> FileRun:
    from podcast_mcp.services.media import collect_media

    result = collect_media(
        job.project_path,
        apply=True,
        cancel_check=lambda: job.cancel_requested,
        **(job.config or {}),
    )
    with job._lock:
        job.message = None  # the last file's, or a cancel that came too late
    counts = result.counts()
    nothing = counts["failures"] and not counts["collected"]
    return "No media collected" if nothing else "Media collected", dict(counts)


def run_video_sync(job: Job) -> FileRun:
    from podcast_mcp.services.media import sync_cameras_from_sound

    result = sync_cameras_from_sound(
        job.project_path, cancel_check=lambda: job.cancel_requested, **(job.config or {})
    )
    with job._lock:
        job.message = None  # the last file's, or a cancel that came too late
    return "Cameras listened to", dict(result.to_dict())


def run_video_import(job: Job) -> FileRun:
    from podcast_mcp.services.media import import_camera, import_cameras

    cfg = job.config or {}
    if "source_paths" in cfg:
        done = import_camera(job.project_path, cancel_check=lambda: job.cancel_requested, **cfg)
        with job._lock:
            job.message = None  # the last file's, or a cancel that came once it was in
        return "Camera imported", {
            "name": done.camera.name,
            "files": len(done.camera.media),
            "sound": done.sound and done.sound.to_dict(),
            "sync_failed": done.sync_failed,
            "sync_cancelled": done.sync_cancelled,
        }
    result = import_cameras(job.project_path, cancel_check=lambda: job.cancel_requested, **cfg)
    with job._lock:
        job.message = None  # the last file's, or a cancel that came too late
    asked = len(result.imported) + len(result.present) + len(result.refused)
    said = (
        f"{len(result.refused)} of {asked} cameras couldn't be imported"
        if result.refused
        else "Cameras imported"
    )
    return said, dict(result.to_dict())


def run_video_relink(job: Job) -> FileRun:
    from podcast_mcp.services.media import (
        find_missing_media,
        relink_camera_media,
        shown_media_path,
        use_changed_file,
    )

    ws, cfg = ProjectWorkspace.open(Path(job.project_path)), job.config or {}
    if "camera_id" not in cfg:
        result = find_missing_media(ws, cancel_check=lambda: job.cancel_requested, **cfg)
        with job._lock:
            job.message = None  # as below
        return "Camera files looked for", {"found": len(result.found), "lines": result.lines}
    take = relink_camera_media if "search_roots" in cfg else use_changed_file
    done = take(ws, cancel_check=lambda: job.cancel_requested, **cfg)
    with job._lock:
        job.message = None  # the last file's, or a cancel that came too late
    folder = ws.path.parent
    return "Camera file in use", {
        **done.to_dict(),
        "previous_path": shown_media_path(done.previous_path, folder),
        "path": shown_media_path(done.path, folder),
    }


def run_video_frame(job: Job) -> FileRun:
    from podcast_mcp.services.media import frame_all_shots_job

    done = frame_all_shots_job(
        ProjectWorkspace.open(Path(job.project_path)),
        cancel_check=lambda: job.cancel_requested,
        **(job.config or {}),
    )
    with job._lock:
        job.message = None  # the last camera's, or a cancel that came once the crops were saved
    return done.summary, dict(done.to_dict())
