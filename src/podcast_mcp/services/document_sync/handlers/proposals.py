from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.models.actor import agent_slug_of
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError


def propose_command(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    from podcast_mcp.services.document_sync.payloads import validate_payload

    author = p.get("_author")
    if agent_slug_of(author) is None:
        raise CodedPermissionError(
            "only the gate holds an agent command for the host", code="actor_not_permitted"
        )
    command_type = str(p["command_type"])
    if command_type == "ProposeCommand":
        raise CodedValueError("a held command cannot hold another", code="invalid_payload")
    held = dict(validate_payload(command_type, p.get("payload")))
    decision = EditService(ws).propose_command(
        command_type=command_type,
        payload=held,
        proposed_command_id=str(p["proposed_command_id"]),
        summary=str(p["summary"]),
        overrides_audio_checks=p.get("overrides_audio_checks") is True,
        span=p.get("span"),
        track_ids=list(p.get("track_ids") or []),
        author=str(author),
    )
    return {
        "decision_id": decision.id,
        "operation": "propose_command",
        "status": "held",
        "pending": True,
        "summary": decision.reason,
    }
