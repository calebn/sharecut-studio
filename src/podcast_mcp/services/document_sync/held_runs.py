"""Held commands whose audio is prepared before the project lock is taken."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, cast

from podcast_mcp.edits.tighten.propose import keep_on_reproposal
from podcast_mcp.models import EditDecision, EpisodeProject
from podcast_mcp.models.actor import HostAgent, HostPerson, SubmitActor, current_host_actor
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import DebleedCommand, debleed_switch, prepare_debleed
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.edit_handler_results import HeldEditSummary
from podcast_mcp.services.document_sync.handlers.pipeline_runs import (
    EXPORT_NEEDS_STUDIO,
    NEEDS_STUDIO,
    TRANSFER_NEEDS_STUDIO,
)
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import REQUEST_RENDER_LOCK_TIMEOUT_SEC, render_lock

if TYPE_CHECKING:
    from podcast_mcp.services.document_sync.service import DocumentSyncService
    from podcast_mcp.services.jobs import HeldApproval, JobManager

log = logging.getLogger(__name__)

_NOT_APPLIED_TO: dict[str, Any] = {
    "render": True,
    "review": True,
    "history": True,
    "document_sync": True,
    "storage": True,
    "editorial": {"edit_decisions"},
    "timeline": {"tracks": {"__all__": {"proxy"}}},
    "sources": {"__all__": {"storage"}},
}
_MIXED_FIRST = "ExportSocialClips"
_COMMENT_COMMANDS = frozenset({"ResolveComment", "SetActionDone"})
_OPEN_COMMENT_COMMANDS = frozenset(
    {
        "SetProgramMode",
        "SetDirectorParams",
        "SetCameraWide",
        "SetCameraFollows",
        "PinShot",
        "UnpinShots",
        "SetShotAngle",
    }
)


_OWNED: ContextVar[frozenset[str]] = ContextVar("owned_held_runs", default=frozenset())


@contextmanager
def owning(ids: Iterable[str]) -> Iterator[None]:
    """Mark items whose audio this thread prepared, so approving them only commits."""
    token = _OWNED.set(_OWNED.get() | frozenset(ids))
    try:
        yield
    finally:
        _OWNED.reset(token)


def owns_a_run() -> bool:
    """Whether this thread is the job of an approved item."""
    return bool(_OWNED.get())


def replays_in_background(item: EditDecision) -> bool:
    """Whether the item is a held command with a ``CommandSpec.background`` runner."""
    from podcast_mcp.services.document_sync.registry import COMMANDS

    proposal = item.command_proposal
    spec = None if proposal is None else COMMANDS.get(proposal.command_type)
    return spec is not None and spec.background is not None


def is_prepared(item: EditDecision) -> bool:
    """Whether the item's audio still has to be prepared off the locks before its replay."""
    proposal = item.command_proposal
    mixed_first = proposal is not None and proposal.command_type == _MIXED_FIRST
    return item.id not in _OWNED.get() and (mixed_first or replays_in_background(item))


def runs_in_background(item: EditDecision) -> bool:
    """Whether approving the item starts a Studio job instead of replaying it now."""
    from podcast_mcp.services.jobs import hosted_job_manager

    return (
        item.id not in _OWNED.get()
        and replays_in_background(item)
        and hosted_job_manager() is not None
    )


def _stays(item: EditDecision, reason: str, code: str) -> HeldEditSummary:
    assert item.command_proposal is not None
    return {"id": item.id, "label": item.command_proposal.summary, "reason": reason, "code": code}


def _background(command_type: str) -> str | None:
    from podcast_mcp.services.document_sync.registry import COMMANDS

    return COMMANDS[command_type].background


@dataclass(frozen=True)
class _HeldRun:
    doing: Callable[[Mapping[str, Any]], str]
    stopping: str
    failed_code: str
    start: Callable[
        [JobManager, DocumentSyncService, EditDecision, Mapping[str, Any], HeldApproval], None
    ]
    needs_studio_reason: str | None = None


def _start_pipeline(
    manager: JobManager,
    svc: DocumentSyncService,
    item: EditDecision,
    payload: Mapping[str, Any],
    held: HeldApproval,
) -> None:
    from podcast_mcp.services.jobs import JobOrigin

    manager.start(
        svc.ws.path,
        from_step=payload["from_step"],
        only_step=payload["only_step"],
        skip_steps=list(payload["skip_steps"]),
        origin=JobOrigin(author=item.author, held=held),
    )


def _start_debleed(
    manager: JobManager,
    svc: DocumentSyncService,
    item: EditDecision,
    payload: Mapping[str, Any],
    held: HeldApproval,
) -> None:
    from podcast_mcp.services.jobs import HeldJob, HeldRunConfig

    assert item.command_proposal is not None
    cfg = HeldRunConfig(
        command_type=item.command_proposal.command_type,
        payload=dict(payload),
        switched_off=debleed_switch(svc.ws.project, payload),
    )
    manager.start_held_run(svc.ws.path, held, HeldJob("debleed", cfg.label, asdict(cfg)))


def _start_transfer(
    manager: JobManager,
    svc: DocumentSyncService,
    item: EditDecision,
    payload: Mapping[str, Any],
    held: HeldApproval,
) -> None:
    from podcast_mcp.services.jobs import HeldJob

    if payload["direction"] == "copy":
        job = HeldJob("storage_sync", "Copy originals", {"verify_only": False})
        with manager.auto_copy.yielding(holds_project_lock=True):
            manager.start_held_run(svc.ws.path, held, job)
    else:
        job = HeldJob("storage_restore", "Fetch originals", {"everything": True})
        manager.start_held_run(svc.ws.path, held, job)


def _start_export(
    manager: JobManager,
    svc: DocumentSyncService,
    item: EditDecision,
    payload: Mapping[str, Any],
    held: HeldApproval,
) -> None:
    from podcast_mcp.services.jobs import HeldJob

    assert item.command_proposal is not None
    command_type = item.command_proposal.command_type
    config = {"command_type": command_type, "payload": dict(payload)}
    if command_type == "ExportVideo":
        job = HeldJob("video_export", "Render video", config)
    elif command_type == "ExportSocialClips":
        job = HeldJob("export", "Export clips", config)
    else:
        job = HeldJob("export", "Export audio", config)
    manager.start_held_run(svc.ws.path, held, job)


def _transfer_doing(payload: Mapping[str, Any]) -> str:
    return "Copying originals" if payload["direction"] == "copy" else "Fetching originals"


def _pipeline_doing(payload: Mapping[str, Any]) -> str:
    from podcast_mcp.services.pipeline import run_doing

    return run_doing(payload)


def _debleed_doing(payload: Mapping[str, Any]) -> str:
    return "Removing bleed" if payload.get("enabled", True) else "Turning off bleed removal"


_RUNS: Mapping[str, _HeldRun] = MappingProxyType(
    {
        "debleed": _HeldRun(_debleed_doing, "Bleed removal", "debleed_failed", _start_debleed),
        "export": _HeldRun(
            lambda _: "Exporting",
            "The export",
            "export_failed",
            _start_export,
            EXPORT_NEEDS_STUDIO,
        ),
        "pipeline": _HeldRun(
            _pipeline_doing, "The run", "pipeline_failed", _start_pipeline, NEEDS_STUDIO
        ),
        "storage": _HeldRun(
            _transfer_doing,
            "The transfer",
            "storage_transfer_failed",
            _start_transfer,
            TRANSFER_NEEDS_STUDIO,
        ),
    }
)


def start_held_run(
    svc: DocumentSyncService, item: EditDecision, approve: DocumentCommand, actor: SubmitActor
) -> HeldEditSummary:
    """Start, or join, the job for an approved item; the reply says why it is still pending."""
    from podcast_mcp.services.jobs import (
        HeldApproval,
        JobSlotBusyError,
        hosted_job_manager,
        live_held_run,
    )

    proposal = item.command_proposal
    assert proposal is not None
    run = _RUNS[cast(str, _background(proposal.command_type))]
    try:
        payload = validate_payload(proposal.command_type, proposal.payload)
        doing = run.doing(payload)
        manager = hosted_job_manager()
        assert manager is not None and isinstance(actor, HostPerson)
        live = live_held_run(manager, svc.ws.path, item.id)
        if live is not None and live.cancel_requested:
            return _stays(
                item,
                f"{run.stopping} is still stopping; approve it again in a moment",
                "job_slot_busy",
            )
        if live is None:
            held = HeldApproval(
                item_id=item.id,
                client_id=approve.client_id,
                role=approve.role,
                surface=actor.surface,
                approve_command_id=approve.command_id,
            )
            run.start(manager, svc, item, payload, held)
    except JobSlotBusyError:
        return _stays(
            item, "Another job is running; approve it again when it finishes", "job_slot_busy"
        )
    except Exception as exc:
        log.warning("held command %s could not start its job", item.id, exc_info=True)
        return _stays(item, str(exc), getattr(exc, "code", None) or run.failed_code)
    return _stays(item, f"{doing} in the background", "running")


def nothing_to_run_reason(idle: str) -> str:
    return f"Bleed removal has nothing to run on ({idle}), so the item stays to be rejected"


def _read_by_a_replay(edit: EditDecision, asked: bool, existed: bool) -> bool:
    if existed:
        return not (asked and edit.review_required)
    return not edit.review_required or not keep_on_reproposal(edit)


def _comments_read(project: EpisodeProject, requested: Collection[str]) -> list[Any]:
    proposals = [
        e.command_proposal
        for e in project.edit_decisions
        if e.command_proposal is not None and e.id in requested
    ]
    named = {
        str(p.payload.get("comment_id")) for p in proposals if p.command_type in _COMMENT_COMMANDS
    }
    every_open = any(p.command_type in _OPEN_COMMENT_COMMANDS for p in proposals)
    return [
        c.model_dump(mode="json")
        for c in project.review.comments
        if c.id in named or (every_open and not c.resolved)
    ]


def _files_read(project: EpisodeProject) -> list[tuple[str, str]]:
    workspace = project.workspace_path()
    paths = [
        workspace / "transcript_context.yaml",
        workspace / "show_glossary.yaml",
        *(project.artifacts_dir() / "speaker_profiles").glob("*.json"),
    ]
    read: list[tuple[str, str]] = []
    for path in paths:
        try:
            read.append((path.name, hashlib.sha256(path.read_bytes()).hexdigest()))
        except (FileNotFoundError, IsADirectoryError):
            continue
        except OSError as exc:
            raise CodedValueError(
                f"The approval could not read {path.name}; check it can be opened and approve again",
                code="approval_files_unreadable",
            ) from exc
    return sorted(read)


def applied_to_digest(
    svc: DocumentSyncService, requested: Collection[str], existing: Collection[str]
) -> str:
    """Digest of what a held replay reads; ``existing`` is the pending ids at lock release."""
    project = svc.ws.project
    state = {
        "project": project.model_dump(mode="json", exclude=_NOT_APPLIED_TO),
        "pending": {
            e.id: e.model_dump(mode="json")
            for e in project.edit_decisions
            if _read_by_a_replay(e, e.id in requested, e.id in existing)
        },
        "comments": _comments_read(project, requested),
        "snapshots": [s.model_dump(mode="json") for s in project.history.snapshots],
        "files": _files_read(project),
        "config": svc.ws.effective_config(),
    }
    return hashlib.sha256(json.dumps(state, sort_keys=True, default=str).encode()).hexdigest()


def _mix_for_clips(svc: DocumentSyncService, item: EditDecision) -> HeldEditSummary | None:
    """Make the master mix current, so the replay does not mix under the project lock."""
    from podcast_mcp.export.held_exports import missing_clips
    from podcast_mcp.services.pipeline import refresh_master

    assert item.command_proposal is not None
    project = svc.ws.project
    if missing_clips(project, item.command_proposal.payload["ids"]):
        return None
    try:
        with render_lock(project, timeout=REQUEST_RENDER_LOCK_TIMEOUT_SEC):
            refresh_master(svc.ws, lambda _: None)
    except Exception as exc:
        log.warning("held command %s could not be mixed", item.id, exc_info=True)
        return _stays(item, str(exc), getattr(exc, "code", None) or "mix_failed")
    return None


def prepare_held(svc: DocumentSyncService, item: EditDecision) -> HeldEditSummary | None:
    """Prepare an approved item with no project lock held; why it stays pending if that fails."""
    proposal = item.command_proposal
    assert proposal is not None
    if proposal.command_type == _MIXED_FIRST:
        return _mix_for_clips(svc, item)
    if reason := _RUNS[cast(str, _background(proposal.command_type))].needs_studio_reason:
        return _stays(item, reason, "approval_needs_studio")
    try:
        payload = validate_payload(proposal.command_type, proposal.payload)
        idle = prepare_debleed(svc.ws, cast(DebleedCommand, proposal.command_type), payload)
    except Exception as exc:
        log.warning("held command %s could not be prepared", item.id, exc_info=True)
        return _stays(item, str(exc), getattr(exc, "code", None) or "debleed_failed")
    if idle is None:
        return None
    return _stays(item, nothing_to_run_reason(idle), "replay_not_applied")


def prepare_unless_held(
    project_path: str | Path, command_type: DebleedCommand, payload: Mapping[str, Any]
) -> None:
    """Prepare the audio before a host tool submits, unless the host holds the call."""
    ws = ProjectWorkspace.open(project_path)
    if isinstance(current_host_actor(), HostAgent) and (
        verdict("host_agent", command_type, agent_review=ws.project.meta.agent_review)
        is Verdict.HOLD
    ):
        return
    prepare_debleed(ws, command_type, payload)
