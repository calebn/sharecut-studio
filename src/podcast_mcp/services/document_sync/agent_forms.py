from __future__ import annotations

from typing import Any

from podcast_mcp.edits.audio_check_override import OVERRIDE_FLAG
from podcast_mcp.services.collaboration.assistant_link import assistant_link_refusal
from podcast_mcp.services.document_sync.policy import Gate
from podcast_mcp.services.document_sync.reviewable import REVIEW_WAIVED, REVIEWABLE_BY_DEFAULT
from podcast_mcp.util.coded_error import CodedPermissionError

AGENT_AUTHORED_COMMENTS = frozenset({"AddComment", "AddReply"})
AGENT_CREDITED_COMMENTS = frozenset({"ResolveComment", "SetActionDone"})


def _settle_plan_entries(entries: list[dict[str, Any]], review_all: bool) -> list[dict[str, Any]]:
    return [
        {
            **e,
            "applied": not (
                review_all or e.get("review_required") is True or e.get("applied") is False
            ),
            "review_required": True,
        }
        for e in entries
    ]


def _settle_review(gate: Gate, command_type: str, payload: dict[str, Any]) -> None:
    payload.pop(REVIEW_WAIVED, None)
    waived = gate.agent_review == "off" and payload.get("review_required") is not True
    payload["review_required"] = True
    if waived:
        payload[REVIEW_WAIVED] = True
    if command_type == "ApplyEditPlan":
        payload["edits"] = _settle_plan_entries(payload["edits"], review_all=not waived)


def stamp_agent_credit(command_type: str, payload: dict[str, Any], author: str | None) -> None:
    """Force the credit fields of an agent's command to the agent, whatever it sent."""
    if command_type in AGENT_AUTHORED_COMMENTS:
        payload["author"] = author
    if command_type in AGENT_CREDITED_COMMENTS:
        payload["by"] = author
    if command_type == "SetFeedField":
        payload["by"] = "agent"


def shape_agent_payload(gate: Gate, command_type: str, payload: dict[str, Any]) -> None:
    if gate.row != "host_person":
        payload.pop(REVIEW_WAIVED, None)
    if not gate.follows_agent_review:
        return
    if not gate.guest:
        stamp_agent_credit(command_type, payload, gate.edit_author)
    if payload.get(OVERRIDE_FLAG) is True:
        if gate.guest:
            raise assistant_link_refusal()
        raise CodedPermissionError(
            "an agent may not override the audio checks; the host decides",
            code="actor_not_permitted",
        )
    # At ``off`` a guest keeps its own payload: settling would mark it ``REVIEW_WAIVED``.
    if command_type in REVIEWABLE_BY_DEFAULT and not (gate.guest and gate.agent_review == "off"):
        _settle_review(gate, command_type, payload)
