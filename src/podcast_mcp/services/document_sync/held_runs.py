"""Held commands whose audio is prepared before the project lock is taken."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from podcast_mcp.edits.tighten.propose import keep_on_reproposal
from podcast_mcp.models import EditDecision, EpisodeProject
from podcast_mcp.models.actor import HostAgent, current_host_actor
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import PREPARED_COMMANDS, DebleedCommand, prepare_debleed
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.services.document_sync.edit_handler_results import HeldEditSummary
from podcast_mcp.services.document_sync.payloads import validate_payload

if TYPE_CHECKING:
    from podcast_mcp.services.document_sync.service import DocumentSyncService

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
_COMMENT_COMMANDS = frozenset({"ResolveComment", "SetActionDone"})
_OPEN_COMMENT_COMMANDS = frozenset(
    {"SetProgramMode", "SetDirectorParams", "PinShot", "UnpinShots", "SetShotAngle"}
)


def is_prepared(item: EditDecision) -> bool:
    """Whether the item's audio is prepared off the locks before it is replayed."""
    proposal = item.command_proposal
    return proposal is not None and proposal.command_type in PREPARED_COMMANDS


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
    return sorted(
        (p.name, hashlib.sha256(p.read_bytes()).hexdigest()) for p in paths if p.is_file()
    )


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


def prepare_held(svc: DocumentSyncService, item: EditDecision) -> HeldEditSummary | None:
    """Prepare an approved held de-bleed with no lock held; why it stays pending if that fails."""
    proposal = item.command_proposal
    assert proposal is not None
    try:
        payload = validate_payload(proposal.command_type, proposal.payload)
        idle = prepare_debleed(svc.ws, cast(DebleedCommand, proposal.command_type), payload)
    except Exception as exc:
        log.warning("held command %s could not be prepared", item.id, exc_info=True)
        return {
            "id": item.id,
            "label": proposal.summary,
            "reason": str(exc),
            "code": getattr(exc, "code", None) or "debleed_failed",
        }
    if idle is None:
        return None
    return {
        "id": item.id,
        "label": proposal.summary,
        "reason": f"Bleed removal has nothing to run on ({idle}), so the item stays to be rejected",
        "code": "replay_not_applied",
    }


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
