from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, TypedDict

from podcast_mcp.models.actor import HostAgent, SubmitActor

PENDING_STATUS = "pending_host_approval"
HELD_MESSAGE = (
    "Waiting for the host to approve in ShareCut Studio's Review Queue. Nothing changed yet. "
    "Do not retry this call: the same request is already queued. Results such as new clip ids "
    "exist only after approval. To withdraw it, call reject_edits_tool with the proposal id."
)


class HeldEnvelope(TypedDict):
    status: str
    proposal_ids: list[str]
    summary: str
    message: str


class HeldReplyFacts(TypedDict, total=False):
    outcome: Literal["held"]
    proposal_ids: list[str]


class HeldForHost(Exception):
    def __init__(self, envelope: Mapping[str, Any]) -> None:
        super().__init__(str(envelope["summary"]))
        self.envelope = dict(envelope)


def held_reply_facts(result: object) -> HeldReplyFacts:
    if not isinstance(result, Mapping) or result.get("status") != "held":
        return {}
    return {"outcome": "held", "proposal_ids": [str(result["decision_id"])]}


def held_envelope(result: Mapping[str, Any]) -> HeldEnvelope:
    return {
        "status": PENDING_STATUS,
        "proposal_ids": [str(result["decision_id"])],
        "summary": str(result.get("summary") or ""),
        "message": HELD_MESSAGE,
    }


def raise_if_held(actor: SubmitActor, result: Mapping[str, Any]) -> None:
    if isinstance(actor, HostAgent) and result.get("status") == "held":
        raise HeldForHost(held_envelope(result))


def held_cause(exc: BaseException) -> HeldForHost | None:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, HeldForHost):
            return current
        seen.add(id(current))
        current = current.__cause__
    return None
