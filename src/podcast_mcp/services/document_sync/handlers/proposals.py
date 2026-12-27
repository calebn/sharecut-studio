from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.models import CommandProposal
from podcast_mcp.models.actor import agent_slug_of
from podcast_mcp.project.history.held_times import with_times_now
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError


def propose_command(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    from podcast_mcp.services.document_sync.registry import COMMANDS

    author = p.get("_author")
    if agent_slug_of(author) is None:
        raise CodedPermissionError(
            "only the gate holds an agent command for the host", code="actor_not_permitted"
        )
    command_type = str(p["command_type"])
    held = dict(validate_payload(command_type, p.get("payload")))
    spec = COMMANDS[command_type]
    summary = spec.describe(held)

    def asked(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        return {k: v for k, v in payload.items() if k not in spec.card_only}

    def asks_the_same(proposal: CommandProposal) -> bool:
        # The same seconds name another part of the show after an edit.
        try:
            now = with_times_now(ws.history(), ws.project, proposal, proposal.payload)
        except CodedValueError:
            return False
        return asked(now) == asked(held)

    twin = next(
        (
            e
            for e in ws.project.edit_decisions
            if e.command_proposal is not None
            and e.author == author
            and e.command_proposal.command_type == command_type
            and asks_the_same(e.command_proposal)
        ),
        None,
    )
    if twin is not None:
        return {
            "decision_id": twin.id,
            "operation": "propose_command",
            "status": "held",
            "pending": True,
            "summary": twin.reason,
            "unchanged": True,
            "duplicate_of": twin.id,
        }
    decision = EditService(ws).propose_command(
        command_type=command_type,
        payload=held,
        proposed_command_id=str(p["proposed_command_id"]),
        summary=summary.text,
        overrides_audio_checks=held.get("override_audio_checks") is True,
        span=summary.span,
        track_ids=list(summary.track_ids),
        author=str(author),
    )
    return {
        "decision_id": decision.id,
        "operation": "propose_command",
        "status": "held",
        "pending": True,
        "summary": decision.reason,
    }
