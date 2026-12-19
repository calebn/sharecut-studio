from __future__ import annotations

from typing import Any

from podcast_mcp.edits.audio_check_override import OVERRIDE_FLAG
from podcast_mcp.services.document_sync.policy import Gate
from podcast_mcp.services.document_sync.reviewable import REVIEW_WAIVED, REVIEWABLE_BY_DEFAULT
from podcast_mcp.util.coded_error import CodedPermissionError

AGENT_AUTHORED_COMMENTS = frozenset({"AddComment", "AddReply"})


def _settle_review(gate: Gate, command_type: str, payload: dict[str, Any]) -> None:
    entries = payload.get("edits") if command_type == "ApplyEditPlan" else None
    if gate.agent_review == "required":
        payload["review_required"] = True
        if entries is not None:
            payload["edits"] = [{**e, "applied": False, "review_required": True} for e in entries]
    elif payload.get("review_required") is None:
        payload["review_required"] = False
        payload[REVIEW_WAIVED] = True
    elif payload["review_required"] is False:
        payload[REVIEW_WAIVED] = True


def shape_agent_payload(gate: Gate, command_type: str, payload: dict[str, Any]) -> None:
    if gate.row != "host_agent":
        return
    if command_type in AGENT_AUTHORED_COMMENTS:
        payload["author"] = gate.edit_author
    if payload.get(OVERRIDE_FLAG) is True:
        raise CodedPermissionError(
            "an agent may not override the audio checks; the host decides",
            code="actor_not_permitted",
        )
    if command_type in REVIEWABLE_BY_DEFAULT:
        _settle_review(gate, command_type, payload)
