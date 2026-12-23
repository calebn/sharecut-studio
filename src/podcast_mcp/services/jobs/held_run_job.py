"""The Studio job for an approved held de-bleed: prepare unlocked, then replay the approval."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from filelock import Timeout

from podcast_mcp.models.actor import HostPerson
from podcast_mcp.services.document import (
    DebleedCommand,
    authored_inputs,
    debleed_switch,
    idle_debleed,
    prepare_debleed,
)
from podcast_mcp.services.jobs.events import LIVE_JOB_STATUSES
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.progress.task import raise_if_cancel_requested
from podcast_mcp.util.project_state import (
    PROJECT_BUSY_CODE,
    REQUEST_RENDER_LOCK_TIMEOUT_SEC,
    busy_message,
    render_lock,
)

if TYPE_CHECKING:
    from podcast_mcp.services.document_sync import DocumentSyncService
    from podcast_mcp.services.jobs.job import Job
    from podcast_mcp.services.jobs.manager import JobManager
    from podcast_mcp.services.jobs.reporter import JobProgressReporter
    from podcast_mcp.services.session_sync import ClientRole

_REJECTED = "Not applied: the request was rejected"


@dataclass(frozen=True)
class HeldRunConfig:
    """Which approved item the job runs, and who approved it."""

    item_id: str
    command_type: str
    payload: Mapping[str, Any]
    client_id: str
    role: str
    surface: str
    approve_command_id: str
    switched_off: bool | None

    @property
    def label(self) -> str:
        return "Remove bleed" if self.payload.get("enabled", True) else "Turn off bleed removal"


def live_held_run(manager: JobManager, project_path: Path, item_id: str) -> Job | None:
    """The live slot job when it is running ``item_id`` of this project."""
    job = manager.get_job()
    if (
        job is not None
        and job.kind == "debleed"
        and job.status in LIVE_JOB_STATUSES
        and job.project_path == str(project_path.resolve())
        and (job.config or {}).get("item_id") == item_id
    ):
        return job
    return None


def run_held_job(job: Job, reporter: JobProgressReporter) -> tuple[str, dict[str, Any] | None]:
    """Prepare and commit the approved item; a busy lock fails the job as ``project_busy``."""
    try:
        return _prepare_and_commit(job, reporter)
    except Timeout as exc:
        raise CodedValueError(busy_message(exc), code=PROJECT_BUSY_CODE) from exc


def _prepare_and_commit(
    job: Job, reporter: JobProgressReporter
) -> tuple[str, dict[str, Any] | None]:
    """Prepare with no lock held, then commit; prepare once more if only reconcile moved."""
    from podcast_mcp.services.document_sync import (
        DocumentSyncService,
        nothing_to_run_reason,
        owning,
    )

    cfg = HeldRunConfig(**(job.config or {}))
    svc = DocumentSyncService.open(Path(job.project_path))
    command_type = cast(DebleedCommand, cfg.command_type)
    force = bool(cfg.payload.get("force", False))

    def cancel_check() -> bool:
        return job.cancel_requested

    for first in (True, False):
        raise_if_cancel_requested(cancel_check)
        authored = authored_inputs(svc.ws, command_type, cfg.payload)
        idle = prepare_debleed(
            svc.ws,
            command_type,
            {**cfg.payload, "force": force and first},
            progress=reporter,
            cancel_check=cancel_check,
        )
        if idle is not None:
            raise CodedValueError(nothing_to_run_reason(idle), code="replay_not_applied")
        with owning({cfg.item_id}):
            result = _approve(svc, cfg, "run" if first else "rerun", cancel_check)
        if cfg.item_id in result.get("approved_ids", []):
            with job._lock:
                job.message = None
            return _done_message(svc, cfg), dict(result)
        held = next((h for h in result.get("held", []) if h["id"] == cfg.item_id), None)
        if held is None:
            break
        if not (
            first
            and held.get("code") == "debleed_stale"
            and authored_inputs(svc.ws, command_type, cfg.payload) == authored
        ):
            raise CodedValueError(held["reason"], code=held.get("code") or "debleed_failed")
    raise CancelledProgress(_REJECTED)


def _done_message(svc: DocumentSyncService, cfg: HeldRunConfig) -> str:
    """What the job reports, without claiming removed bleed when only a switch changed."""
    if not cfg.payload.get("enabled", True):
        return "Turned off bleed removal"
    command_type = cast(DebleedCommand, cfg.command_type)
    if command_type == "SetTrackDebleed" and idle_debleed(svc.ws, command_type, cfg.payload):
        return "Turned on bleed removal"
    return "Removed bleed"


def _approve(
    svc: DocumentSyncService, cfg: HeldRunConfig, attempt: str, cancel_check: Callable[[], bool]
) -> Mapping[str, Any]:
    """Replay the approval, with every last check made under the locks the commit holds."""
    from podcast_mcp.services.document_sync import (
        DocumentCommand,
        command_context_for_role,
        host_command_result,
        nothing_to_run_reason,
    )

    role = cast("ClientRole", cfg.role)
    with (
        render_lock(
            svc.ws.project, timeout=REQUEST_RENDER_LOCK_TIMEOUT_SEC, cancel_check=cancel_check
        ),
        svc.ws.transaction() as project,
    ):
        raise_if_cancel_requested(cancel_check)
        if all(e.id != cfg.item_id for e in project.edit_decisions):
            raise CancelledProgress(_REJECTED)
        if debleed_switch(project, cfg.payload) not in (None, cfg.switched_off):
            raise CodedValueError(
                "Bleed removal was switched on or off for this track while the job ran. "
                "Review it and approve it again",
                code="pending_edit_changed",
            )
        idle = idle_debleed(svc.ws, cast(DebleedCommand, cfg.command_type), cfg.payload)
        if idle is not None:
            raise CodedValueError(nothing_to_run_reason(idle), code="replay_not_applied")
        before = {t.id: repr(t.debleed) for t in project.tracks}
        reply = svc.submit(
            DocumentCommand(
                type="ApproveEdits",
                payload={"ids": [cfg.item_id]},
                client_id=cfg.client_id,
                role=role,
                client_seq=None,
                command_id=f"{cfg.approve_command_id}:{cfg.item_id}:{attempt}",
                causation_id=cfg.approve_command_id,
            ),
            actor=HostPerson(cast("Literal['studio', 'cli']", cfg.surface), cfg.client_id),
            trusted_context=command_context_for_role(role),
            include_snapshot=False,
        )
        changed = sum(repr(t.debleed) != before.get(t.id) for t in svc.ws.project.tracks)
    return {
        **host_command_result(reply),
        "history_head_id": reply.get("history_head_id"),
        "debleed_tracks": changed,
    }
