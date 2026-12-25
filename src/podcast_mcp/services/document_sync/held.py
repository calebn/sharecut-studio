from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, NotRequired

from typing_extensions import TypedDict

from podcast_mcp.models.actor import HostAgent, SubmitActor
from podcast_mcp.services.document_sync.own_items import UNNAMED_AGENT_SLUGS
from podcast_mcp.util.progress import HandedOff

PENDING_STATUS = "pending_host_approval"
HELD_MESSAGE = (
    "Waiting for the host to approve in ShareCut Studio's Review Queue. Nothing changed yet. "
    "Do not retry this call: the same request is already queued. Results such as new clip ids "
    "exist only after approval. {withdraw}"
)
WITHDRAW_NAMED = "To withdraw it, call reject_edits_tool with the proposal id."
WITHDRAW_UNNAMED = "This client sends no name, so only the host can withdraw it."
DUPLICATE_MESSAGE = (
    "An identical request from you is already waiting ({twin}); nothing new was queued. "
    "To do it twice, wait for the host to decide the first."
)


class HeldEnvelope(TypedDict):
    status: str
    proposal_ids: list[str]
    summary: str
    message: str
    duplicate_of: NotRequired[str]


class HeldReplyFacts(TypedDict, total=False):
    outcome: Literal["held"]
    proposal_ids: list[str]


class HeldForHost(HandedOff):
    progress_note = "Waiting for the host to approve"

    def __init__(self, envelope: Mapping[str, Any]) -> None:
        super().__init__(str(envelope["summary"]))
        self.envelope = dict(envelope)


def held_reply_facts(result: object) -> HeldReplyFacts:
    if not isinstance(result, Mapping) or result.get("status") != "held":
        return {}
    return {"outcome": "held", "proposal_ids": [str(result["decision_id"])]}


def held_envelope(actor: HostAgent, result: Mapping[str, Any]) -> HeldEnvelope:
    envelope: HeldEnvelope = {
        "status": PENDING_STATUS,
        "proposal_ids": [str(result["decision_id"])],
        "summary": str(result.get("summary") or ""),
        "message": HELD_MESSAGE.format(
            withdraw=WITHDRAW_UNNAMED if actor.slug in UNNAMED_AGENT_SLUGS else WITHDRAW_NAMED
        ),
    }
    if result.get("duplicate_of"):
        twin = str(result["duplicate_of"])
        envelope["duplicate_of"] = twin
        envelope["message"] = DUPLICATE_MESSAGE.format(twin=twin)
    return envelope


def raise_if_held(actor: SubmitActor, result: Mapping[str, Any]) -> None:
    if isinstance(actor, HostAgent) and result.get("status") == "held":
        raise HeldForHost(held_envelope(actor, result))


def held_cause(exc: BaseException) -> HeldForHost | None:
    current: BaseException | None = exc
    while current is not None:
        if isinstance(current, HeldForHost):
            return current
        current = current.__cause__
    return None
