"""Held commands whose audio is prepared before the project lock is taken."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from podcast_mcp.models.actor import HostAgent, current_host_actor
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import PREPARED_COMMANDS, DebleedCommand, prepare_debleed
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.services.document_sync.edit_handler_results import HeldEditSummary
from podcast_mcp.services.document_sync.payloads import validate_payload

if TYPE_CHECKING:
    from podcast_mcp.models import EditDecision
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


def is_prepared(item: EditDecision) -> bool:
    """Whether the item's audio is prepared off the locks before it is replayed."""
    proposal = item.command_proposal
    return proposal is not None and proposal.command_type in PREPARED_COMMANDS


def applied_to_digest(svc: DocumentSyncService) -> str:
    """Digest of the project and settings a held item applies to, less review and derived state."""
    state = {
        "project": svc.ws.project.model_dump(mode="json", exclude=_NOT_APPLIED_TO),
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
