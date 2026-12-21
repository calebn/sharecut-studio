"""Held commands whose audio is prepared before the project lock is taken."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from podcast_mcp.models.actor import HostAgent, SubmitActor, current_host_actor
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import PREPARED_COMMANDS, DebleedCommand, prepare_debleed
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.edit_handler_results import HeldEditSummary
from podcast_mcp.services.document_sync.payloads import validate_payload

if TYPE_CHECKING:
    from podcast_mcp.services.document_sync.service import DocumentSyncService

log = logging.getLogger(__name__)


def prepare_held(
    svc: DocumentSyncService, command: DocumentCommand, actor: SubmitActor
) -> Mapping[str, HeldEditSummary]:
    """Prepare each approved held de-bleed with no lock held; the items that failed, by id.

    Reads the in-memory project like ``held_render_lock``. A failed item stays pending and
    its replay is skipped, so the host sees the reason and the code.
    """
    from podcast_mcp.services.document_sync.proposals import approves_commands

    ids = command.payload.get("ids")
    if not approves_commands(command, actor, svc.ws.project) or not isinstance(ids, list):
        return {}
    failed: dict[str, HeldEditSummary] = {}
    for item in list(svc.ws.project.edit_decisions):
        proposal = item.command_proposal
        if proposal is None or item.id not in ids or proposal.command_type not in PREPARED_COMMANDS:
            continue
        try:
            payload = validate_payload(proposal.command_type, proposal.payload)
            prepare_debleed(svc.ws, cast(DebleedCommand, proposal.command_type), payload)
        except Exception as exc:
            log.warning("held command %s could not be prepared", item.id, exc_info=True)
            failed[item.id] = {
                "id": item.id,
                "label": proposal.summary,
                "reason": str(exc),
                "code": getattr(exc, "code", None) or "debleed_failed",
            }
    return failed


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
