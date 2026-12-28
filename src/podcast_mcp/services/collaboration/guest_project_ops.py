"""The Editor's pipeline, export and speaker work, shared by the HTTP twins and the guest MCP tools.

Each function is the body of a ``GUEST_OWNER_ROUTES`` row, taking the share's workspace and the
already-validated fields of its request. A refusal is a ``GuestRefusal``: the HTTP adapter sends
its status and code with the approved guest copy for that code, and a guest MCP tool sends the
code with the same copy. Nothing here takes a path from a client.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

from podcast_mcp.export.audio import GUEST_EXPORT_FORMATS
from podcast_mcp.project.history.author import history_author
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.assistant_link import Rule, refuse_on_assistant_link
from podcast_mcp.services.collaboration.frozen_view import refuse_if_frozen
from podcast_mcp.services.collaboration.guest_results import (
    GuestExportArchiveInfo,
    GuestExportedFileRow,
    GuestExportFilesResult,
    GuestExportFilesView,
    GuestJobEnvelope,
    GuestMoveLaneSpanResult,
)
from podcast_mcp.services.collaboration.share_access import (
    lookup_share,
    open_resolved_share_workspace,
)
from podcast_mcp.services.collaboration.share_capabilities import share_author
from podcast_mcp.services.collaboration.share_pause import refuse_if_paused
from podcast_mcp.services.collaboration.share_registry import SHARE_KIND_REVIEW
from podcast_mcp.services.document import ExportFilesService
from podcast_mcp.services.document_sync import edit_commands_allowed
from podcast_mcp.services.jobs import (
    GUEST_PIPELINE_KINDS,
    GUEST_RENDER_KINDS,
    GuestJobsStatus,
    Job,
    JobManager,
    JobOrigin,
    guest_job_projection,
    guest_job_view,
    guest_status_view,
    guest_visible_job,
    job_visible_to_share,
)
from podcast_mcp.services.media import SpeakerService
from podcast_mcp.services.pipeline import (
    WordAlignerMissingError,
    check_steps,
    config_store,
    ensure_whisper_cached_for_run,
    ensure_word_aligner_for_run,
    resolve_skip_steps,
    transcribe_run_config,
)
from podcast_mcp.util.coded_error import (
    CodedError,
    CodedKeyError,
    CodedPermissionError,
    CodedValueError,
    guest_message_for_code,
)
from podcast_mcp.util.guest_render import guest_render_enabled
from podcast_mcp.util.model_missing import ModelMissing
from podcast_mcp.util.progress import resolve_progress_task

log = logging.getLogger(__name__)

GUEST_BLOCKED_STEPS = frozenset({"export_deliverables"})
GUEST_MOVE_LANE_SPAN_KEYS = (
    "from_lane",
    "to_lane",
    "source_start",
    "source_end",
    "mute_region",
    "words_moved",
    "history_head_id",
)
SPLIT_REFUSAL_STATUS = {"speaker_backend_unavailable": 409}


class GuestRefusal(CodedError):
    """A refusal carrying the HTTP status its twin answers with."""

    def __init__(self, status: int, message: str, *, code: str) -> None:
        super().__init__(message, code=code)
        self.status = status


def guest_refusal(status: int, code: str) -> GuestRefusal:
    return GuestRefusal(status, guest_message_for_code(code), code=code)


def guest_only_keys(row: Mapping[str, Any], keys: Sequence[str]) -> Mapping[str, Any]:
    return {key: row[key] for key in keys}


def _ws_share_id(ws: ProjectWorkspace) -> str | None:
    return getattr(ws, "share_author", None)


def _require_editable_share(token: str, *, expected_author: str | None = None) -> None:
    row = lookup_share(token, kind=SHARE_KIND_REVIEW)
    if expected_author is not None and share_author(row) != expected_author:
        raise CodedKeyError("invalid or revoked share token", code="share_not_found")
    if not edit_commands_allowed(row.get("capabilities")):
        raise CodedPermissionError("share does not allow edit", code="share_capability_required")
    refuse_if_paused(row, "Editing")
    opened_row, ws = open_resolved_share_workspace(row)
    refuse_if_frozen(opened_row, ws, "Editing")
    refuse_on_assistant_link(row, Rule.WAITS)


def lookup_guest_job(
    jobs: JobManager, ws: ProjectWorkspace, job_id: str, kinds: frozenset[str]
) -> Job:
    """The share's job of one of *kinds*, else the shared 404."""
    job = guest_visible_job(jobs.get_job(job_id), ws.path, kinds, share_id=_ws_share_id(ws))
    if job is None:
        raise guest_refusal(404, "job_not_found")
    return job


def guest_projected_job(job: Job, ws: ProjectWorkspace, kinds: frozenset[str]) -> GuestJobEnvelope:
    projected = guest_job_view(job, ws.path, kinds, share_id=_ws_share_id(ws))
    if projected is None:
        raise guest_refusal(404, "job_not_found")
    return {"job": projected}


def guest_cancel_job(
    jobs: JobManager, ws: ProjectWorkspace, job: Job, kinds: frozenset[str]
) -> GuestJobEnvelope:
    if guest_visible_job(job, ws.path, kinds, share_id=_ws_share_id(ws)) is None:
        raise guest_refusal(404, "job_not_found")
    cancelled = jobs.cancel(job.id)
    if cancelled is None:
        raise guest_refusal(404, "job_not_found")
    return guest_projected_job(cancelled, ws, kinds)


def _snap_visible_to_share(jobs: JobManager, snap: Mapping[str, Any], share_id: str | None) -> bool:
    job = jobs.get_job(str(snap.get("id") or ""))
    return job is not None and job_visible_to_share(getattr(job, "share_id", None), share_id)


def guest_job_status_view(
    jobs: JobManager, ws: ProjectWorkspace, kinds: frozenset[str]
) -> GuestJobsStatus:
    share_id = _ws_share_id(ws)
    visible = [
        snap for snap in jobs.status()["jobs"] if _snap_visible_to_share(jobs, snap, share_id)
    ]
    return guest_status_view({"jobs": visible}, ws.path, kinds)


def guest_start_pipeline_run(
    jobs: JobManager,
    ws: ProjectWorkspace,
    *,
    from_step: str | None,
    only_step: str | None,
    skip_steps: list[str] | None,
    force_transcribe: bool,
    retime_words: bool,
) -> GuestJobEnvelope:
    with resolve_progress_task(
        "guest_pipeline_run", "Starting pipeline", prefer_parent=True
    ) as task:
        task.set_phase("preflight", "Checking pipeline steps and models…")
        try:
            check_steps(from_step, only_step, skip_steps)
        except CodedValueError as exc:
            raise guest_refusal(400, exc.code) from exc
        if {from_step, only_step} & GUEST_BLOCKED_STEPS:
            raise guest_refusal(400, "pipeline_step_not_shared")
        working = config_store().get(ws.path, stage=False)
        if not working.unattended:
            raise guest_refusal(409, "pipeline_attended")
        skip_steps = resolve_skip_steps(skip_steps, working.enabled_steps)
        skip_steps = [*(skip_steps or []), *sorted(GUEST_BLOCKED_STEPS - set(skip_steps or []))]
        try:
            run_config = transcribe_run_config(
                working.config,
                force=force_transcribe,
                overwrite_edited=False,
                retime_words=retime_words,
            )
        except ValueError as exc:
            log.info("guest pipeline run refused: invalid pipeline config", exc_info=exc)
            code = exc.code if isinstance(exc, CodedError) else "pipeline_config_invalid"
            raise guest_refusal(400, code) from exc
        try:
            ensure_whisper_cached_for_run(
                config=run_config,
                from_step=from_step,
                only_step=only_step,
                skip_steps=skip_steps,
                memoize=True,  # early 409 only; PipelineService.run re-hashes before its checkpoint
            )
            ensure_word_aligner_for_run(
                run_config, from_step=from_step, only_step=only_step, skip_steps=skip_steps
            )
        except WordAlignerMissingError as exc:
            log.info("guest pipeline run refused: word aligner unusable", exc_info=exc)
            raise guest_refusal(409, "model_needed") from exc
        task.set_phase("queue", "Starting pipeline job…")
        share_id = _ws_share_id(ws)
        job = jobs.start(
            ws.path,
            from_step=from_step,
            only_step=only_step,
            skip_steps=skip_steps,
            unattended=True,
            config=run_config,
            origin=JobOrigin(share_id=share_id),
        )
    projected = guest_job_view(job, ws.path, GUEST_PIPELINE_KINDS, share_id=share_id)
    if projected is None:
        raise GuestRefusal(500, "Pipeline job unavailable", code="pipeline_job_unavailable")
    return {"job": projected}


def guest_start_render_preview(jobs: JobManager, ws: ProjectWorkspace) -> GuestJobEnvelope:
    """Start a guest render-preview job under the shared job manager and project it."""
    share_id = _ws_share_id(ws)
    job = jobs.start_render_preview(ws.path, share_id=share_id)
    projected = guest_job_view(job, ws.path, GUEST_RENDER_KINDS, share_id=share_id)
    if projected is None:
        raise GuestRefusal(
            500, "Render preview job unavailable", code="render_preview_job_unavailable"
        )
    return {"job": projected}


def guest_export_files_view(
    jobs: JobManager,
    ws: ProjectWorkspace,
    *,
    token: str,
    after: str | None,
    list_files: Callable[[], Mapping[str, Any]],
) -> GuestExportFilesResult:
    """Return the guest export listing or only the revision token when ``after`` matches."""
    exporting = jobs.export_running(ws)
    guest_render = guest_render_enabled()
    revision: str | None = None
    if after is not None:
        stamp = ExportFilesService(ws).publication_stamp()
        revision = hashlib.sha256(
            repr((token, ws.path, stamp, exporting, guest_render)).encode()
        ).hexdigest()
        if after == revision:
            return {"revision": revision}
    listing = list_files()
    view: GuestExportFilesView = {
        "files": cast(list[GuestExportedFileRow], listing["files"]),
        "archive": cast(GuestExportArchiveInfo | None, listing["archive"]),
        "last_exported_at": cast(str | None, listing["last_exported_at"]),
        "exporting": exporting,
        "guest_render": guest_render,
    }
    if revision is not None:
        view["revision"] = revision
    return view


def guest_start_export(
    jobs: JobManager, ws: ProjectWorkspace, who: str, formats: Sequence[str] | None
) -> GuestJobEnvelope:
    specs = None if formats is None else [dict(GUEST_EXPORT_FORMATS[f]) for f in formats]
    with resolve_progress_task("guest_export_start", "Starting export", prefer_parent=True) as task:
        task.set_phase("queue", "Starting export job…")
        job = jobs.start_export(
            ws.path, formats=specs, wait_for_rebuild=False, share_id=_ws_share_id(ws)
        )
    log.info("guest export started by=%s job=%s", who, job.id)
    return {"job": guest_job_projection(job)}


def _past_the_end(
    ws: ProjectWorkspace, track_id: str, enrollment: Mapping[str, Sequence[Any]] | None
) -> bool:
    track = ws.project.track_by_id(track_id)
    duration = track.media.duration_sec if track is not None and track.media else None
    spans = (span for spans in (enrollment or {}).values() for span in spans)
    return duration is not None and any(start >= duration for start, _end in spans)


def guest_start_speaker_split(
    jobs: JobManager,
    ws: ProjectWorkspace,
    who: str,
    *,
    track_id: str,
    speaker_count: int,
    names: list[str] | None,
    enrollment: dict[str, list[tuple[float, float]]] | None,
    token: str | None = None,
) -> GuestJobEnvelope:
    with resolve_progress_task(
        "guest_speaker_split", "Starting speaker split", prefer_parent=True
    ) as task:
        task.set_phase("preflight", "Checking speaker split track and samples…")
        if _past_the_end(ws, track_id, enrollment):
            raise guest_refusal(400, "enrollment_past_end")
        task.set_phase("queue", "Starting speaker split job…")
        author = str(who)
        guard = (
            (lambda: _require_editable_share(token, expected_author=author))
            if token is not None
            else None
        )
        try:
            job = jobs.start_split_speakers(
                ws.path,
                track_id=track_id,
                speaker_count=speaker_count,
                names=names,
                enrollment=enrollment,
                share_id=_ws_share_id(ws),
                author=author,
                before_commit=guard,
            )
        except ModelMissing:
            raise
        except CodedValueError as exc:
            raise guest_refusal(SPLIT_REFUSAL_STATUS.get(exc.code, 400), exc.code) from exc
    log.info("guest speaker split started by=%s job=%s", who, job.id)
    return {"job": guest_job_projection(job)}


def guest_move_lane_span(
    ws: ProjectWorkspace,
    who: str,
    *,
    from_lane: str,
    to_lane: str,
    timeline_start: float,
    timeline_end: float,
) -> GuestMoveLaneSpanResult:
    try:
        with history_author(str(who)):
            moved = SpeakerService(ws).move_lane_span(
                from_lane, to_lane, timeline_start=timeline_start, timeline_end=timeline_end
            )
    except CodedValueError as exc:
        raise guest_refusal(400, exc.code) from exc
    view = guest_only_keys(moved, GUEST_MOVE_LANE_SPAN_KEYS)
    log.info("guest speaker move by=%s", who)
    return {
        "from_lane": view["from_lane"],
        "to_lane": view["to_lane"],
        "source_start": view["source_start"],
        "source_end": view["source_end"],
        "mute_region": view["mute_region"],
        "words_moved": view["words_moved"],
        "history_head_id": view["history_head_id"],
    }
