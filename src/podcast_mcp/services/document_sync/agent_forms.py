from __future__ import annotations

from typing import Any

from podcast_mcp.edits.audio_check_override import OVERRIDE_FLAG
from podcast_mcp.models.agent_policy import Propose, Verdict
from podcast_mcp.services.document_sync.policy import Gate
from podcast_mcp.services.document_sync.registry import COMMANDS
from podcast_mcp.util.coded_error import CodedPermissionError

AGENT_AUTHORED_COMMENTS = frozenset({"AddComment", "AddReply"})


def shape_agent_payload(gate: Gate, command_type: str, payload: dict[str, Any]) -> None:
    if gate.row != "host_agent":
        return
    if command_type in AGENT_AUTHORED_COMMENTS:
        payload["author"] = gate.edit_author
    if gate.verdict is not Verdict.PROPOSE:
        return
    if payload.get(OVERRIDE_FLAG) is True:
        raise CodedPermissionError(
            "an agent may not override the audio checks on a proposal; the host decides",
            code="actor_not_permitted",
        )
    rule = COMMANDS[command_type].agent
    if isinstance(rule, Propose) and rule.form == "review_required":
        payload["review_required"] = True
        if command_type == "ApplyEditPlan":
            payload["edits"] = [
                {**entry, "applied": False, "review_required": True}
                for entry in payload.get("edits") or []
            ]
