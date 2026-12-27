from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from filelock import Timeout

from podcast_mcp.models.actor import HostPerson
from podcast_mcp.project.history.episode_at import Past
from podcast_mcp.project.history.held_times import with_times_now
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
    from podcast_mcp.models import EpisodeProject
    from podcast_mcp.services.document_sync import DocumentSyncService
    from podcast_mcp.services.jobs.job import Job, JobKind
    from podcast_mcp.services.jobs.manager import JobManager
    from podcast_mcp.services.jobs.reporter import JobProgressReporter
    from podcast_mcp.services.session_sync import ClientRole

_REJECTED = "Not applied: the request was rejected"


@dataclass(frozen=True)
class HeldApproval:
    """The approved item a job runs, and who approved it."""

    item_id: str
    client_id: str
    role: str
    surface: str
    approve_command_id: str


@dataclass(frozen=True)
class HeldRunConfig:
    """The de-bleed an approved item asks for."""

    command_type: str
    payload: Mapping[str, Any]
    switched_off: bool | None

    @property
    def label(self) -> str:
        return "Remove bleed" if self.payload.get("enabled", True) else "Turn off bleed removal"


@dataclass(frozen=True)
class HeldJob:
    kind: JobKind
    label: str
    config: dict[str, Any]


def live_held_run(manager: JobManager, project_path: Path, item_id: str) -> Job | None:
    """The live job of any slot that is running ``item_id`` of this project."""
    for job in manager.slot_jobs():
        if (
            job.held is not None
            and job.held.item_id == item_id
            and job.status in LIVE_JOB_STATUSES
            and job.project_path == str(project_path.resolve())
        ):
            return job
    return None


def settle_approval(
    job: Job, admit: Callable[[EpisodeProject, Mapping[str, Any]], None] | None = None
) -> Mapping[str, Any]:
    """Approve the job's held item before its work; ``admit`` raises to leave it pending.

    The answer is its payload, with its times where the show has them now.
    """
    from podcast_mcp.services.document_sync import (
        DocumentSyncService,
        host_command_result,
        validate_payload,
    )

    held = job.held
    assert held is not None
    try:
        svc = DocumentSyncService.open(Path(job.project_path))
        with svc.ws.transaction() as locked:
            raise_if_cancel_requested(lambda: job.cancel_requested)
            item = next((e for e in locked.edit_decisions if e.id == held.item_id), None)
            if item is None or item.command_proposal is None:
                raise CancelledProgress(_REJECTED)
            proposal = item.command_proposal
            payload = with_times_now(
                Past(svc.ws.history(), locked),
                proposal,
                validate_payload(proposal.command_type, proposal.payload),
            )
            if admit is not None:
                admit(locked, payload)
            reply = host_command_result(submit_approval(svc, held, "run"))
    except Timeout as exc:
        raise CodedValueError(busy_message(exc), code=PROJECT_BUSY_CODE) from exc
    if held.item_id not in reply.get("approved_ids", []):
        stayed: Mapping[str, Any] = next(iter(reply.get("held") or []), {})
        raise CodedValueError(
            stayed.get("reason") or "The approval did not go through",
            code=stayed.get("code") or "replay_not_applied",
        )
    return payload


def run_held_job(job: Job, reporter: JobProgressReporter) -> tuple[str, dict[str, Any] | None]:
    """Prepare and commit the approved item; a busy lock fails the job as ``project_busy``."""
    try:
        return _prepare_and_commit(job, reporter)
    except Timeout as exc:
        raise CodedValueError(busy_message(exc), code=PROJECT_BUSY_CODE) from exc


def _prepare_and_commit(
    job: Job, reporter: JobProgressReporter
) -> tuple[str, dict[str, Any] | None]:
    from podcast_mcp.services.document_sync import DocumentSyncService, nothing_to_run_reason

    held = job.held
    assert held is not None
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
        result = _approve(svc, held, cfg, "run" if first else "rerun", cancel_check)
        if held.item_id in result.get("approved_ids", []):
            with job._lock:
                job.message = None
            return _done_message(svc, cfg), dict(result)
        stayed = next((h for h in result.get("held", []) if h["id"] == held.item_id), None)
        if stayed is None:
            break
        if not (
            first
            and stayed.get("code") == "debleed_stale"
            and authored_inputs(svc.ws, command_type, cfg.payload) == authored
        ):
            raise CodedValueError(stayed["reason"], code=stayed.get("code") or "debleed_failed")
    raise CancelledProgress(_REJECTED)


def _done_message(svc: DocumentSyncService, cfg: HeldRunConfig) -> str:
    if not cfg.payload.get("enabled", True):
        return "Turned off bleed removal"
    command_type = cast(DebleedCommand, cfg.command_type)
    if command_type == "SetTrackDebleed" and idle_debleed(svc.ws, command_type, cfg.payload):
        return "Turned on bleed removal"
    return "Removed bleed"


def submit_approval(
    svc: DocumentSyncService, held: HeldApproval, attempt: str
) -> Mapping[str, Any]:
    """Approve the held item as the person who clicked; the caller holds the project lock."""
    from podcast_mcp.services.document_sync import (
        DocumentCommand,
        command_context_for_role,
        owning,
    )

    role = cast("ClientRole", held.role)
    with owning({held.item_id}):
        return svc.submit(
            DocumentCommand(
                type="ApproveEdits",
                payload={"ids": [held.item_id]},
                client_id=held.client_id,
                role=role,
                client_seq=None,
                command_id=f"{held.approve_command_id}:{held.item_id}:{attempt}",
                causation_id=held.approve_command_id,
            ),
            actor=HostPerson(cast("Literal['studio', 'cli']", held.surface), held.client_id),
            trusted_context=command_context_for_role(role),
            include_snapshot=False,
        )


def _approve(
    svc: DocumentSyncService,
    held: HeldApproval,
    cfg: HeldRunConfig,
    attempt: str,
    cancel_check: Callable[[], bool],
) -> Mapping[str, Any]:
    from podcast_mcp.services.document_sync import host_command_result, nothing_to_run_reason

    with (
        render_lock(
            svc.ws.project, timeout=REQUEST_RENDER_LOCK_TIMEOUT_SEC, cancel_check=cancel_check
        ),
        svc.ws.transaction() as project,
    ):
        raise_if_cancel_requested(cancel_check)
        if all(e.id != held.item_id for e in project.edit_decisions):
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
        reply = submit_approval(svc, held, attempt)
        changed = sum(repr(t.debleed) != before.get(t.id) for t in svc.ws.project.tracks)
    return {
        **host_command_result(reply),
        "history_head_id": reply.get("history_head_id"),
        "debleed_tracks": changed,
    }
