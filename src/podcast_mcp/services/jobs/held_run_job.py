"""The Studio job for an approved held de-bleed: prepare unlocked, then replay the approval."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from podcast_mcp.models.actor import HostPerson
from podcast_mcp.services.document import DebleedCommand, authored_inputs, prepare_debleed
from podcast_mcp.services.jobs.events import LIVE_JOB_STATUSES
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.progress.task import raise_if_cancel_requested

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


def live_held_run(manager: JobManager, project_path: Path, item_id: str) -> bool:
    """Whether the live slot job is already running ``item_id`` of this project."""
    job = manager.get_job()
    return (
        job is not None
        and job.kind == "debleed"
        and job.status in LIVE_JOB_STATUSES
        and job.project_path == str(project_path.resolve())
        and (job.config or {}).get("item_id") == item_id
    )


def run_held_job(job: Job, reporter: JobProgressReporter) -> tuple[str, dict[str, Any] | None]:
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
        raise_if_cancel_requested(cancel_check)
        with owning({cfg.item_id}):
            result = _approve(svc, cfg, "run" if first else "rerun")
        if cfg.item_id in result.get("approved_ids", []):
            return "Removed bleed", dict(result)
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


def _approve(svc: DocumentSyncService, cfg: HeldRunConfig, attempt: str) -> Mapping[str, Any]:
    from podcast_mcp.services.document_sync import (
        DocumentCommand,
        command_context_for_role,
    )

    with svc.ws.transaction():
        if all(e.id != cfg.item_id for e in svc.ws.project.edit_decisions):
            raise CancelledProgress(_REJECTED)
    role = cast("ClientRole", cfg.role)
    reply: Any = svc.submit(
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
    return ((reply.get("command") or {}).get("payload") or {}).get("result") or {}
