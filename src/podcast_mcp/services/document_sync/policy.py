"""Apply-vs-propose policy for structural and selected-range document commands.

The host and Editors **apply** immediately (undo via History) and
may approve or reject pending decisions. Commenters only **propose** pending
decisions for an Editor or the host. Viewers are denied. The gate (``open_gate``) reads the
verdict from ``actor_policy`` and the caller's ``intent``; a guest's capabilities decide on every
surface (DAW, transcript, guest MCP); only the host's own agents are told apart by intent.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from podcast_mcp.edits.edit_reasons import GUEST_SUGGEST_REASON
from podcast_mcp.models.actor import Guest, HostAgent, Intent, SubmitActor, author_of
from podcast_mcp.models.agent_policy import ActorClass, Verdict
from podcast_mcp.services.document_sync.actor import actor_class, audit_author
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.services.document_sync.capabilities import (
    STRUCTURAL_COMMANDS,
    authorize_document_command,
)
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError

# Commands that receive the submitter's author in ``_author``. All but ``ShortenWordGaps`` record
# it on the edit; ``ShortenWordGaps`` only skips the host audio-check override when it is set.
AUTHORED_COMMANDS: frozenset[str] = frozenset(
    {
        "SuggestPendingEdit",
        "ProposeChapter",
        "ProposeDucking",
        "ProposeEnvelope",
        "EditSelectedRange",
        "ShortenWordGaps",
        *STRUCTURAL_COMMANDS,
    }
)


class StructuralMutationMode(StrEnum):
    APPLY = "apply"
    PROPOSE = "propose"


@dataclass(frozen=True)
class Gate:
    row: ActorClass
    verdict: Verdict
    intent: Intent | None
    author: str | None

    @property
    def guest(self) -> bool:
        return self.row.startswith("guest_")

    @property
    def guest_editor(self) -> bool:
        return self.row == "guest_editor"


HOST_GATE = Gate("host_person", Verdict.ALLOW, None, None)
HOST_AGENT_GATE_ROW: ActorClass = "host_person"


def open_gate(actor: SubmitActor, command_type: str, intent: Intent | None) -> Gate:
    if isinstance(actor, Guest):
        found = authorize_document_command(actor.capabilities, command_type)
        row = actor_class(actor)
    else:
        row = HOST_AGENT_GATE_ROW if isinstance(actor, HostAgent) else actor_class(actor)
        found = verdict(row, command_type)
        if found is Verdict.REFUSE:
            raise CodedPermissionError(
                f"{author_of(actor)} may not run document command: {command_type}",
                code="actor_not_permitted",
            )
    return Gate(row, found, intent, audit_author(actor))


def structural_mode(gate: Gate) -> StructuralMutationMode:
    if gate.intent == "propose" or gate.verdict is Verdict.PROPOSE:
        return StructuralMutationMode.PROPOSE
    return StructuralMutationMode.APPLY


def range_mode(gate: Gate) -> StructuralMutationMode:
    if not gate.guest and gate.intent is None:
        return StructuralMutationMode.PROPOSE
    return structural_mode(gate)


def may_decide_exact_range(gate: Gate) -> bool:
    if gate.guest:
        return gate.guest_editor
    return gate.row == "host_person" and gate.intent is not None


def must_skip_unsure(gate: Gate, ids: object, requested: bool) -> bool:
    if requested:
        return True
    return gate.guest and isinstance(ids, list) and len(set(map(str, ids))) > 1


def must_skip_unsure_suggested(gate: Gate, requested: bool) -> bool:
    return requested or gate.guest


def authorize_own(gate: Gate, edit_author: str | None) -> None:
    if gate.verdict is Verdict.ALLOW_OWN and (gate.author is None or edit_author != gate.author):
        raise CodedPermissionError(
            "Commenters may retime only their own suggestions", code="share_capability_required"
        )


def range_reason(gate: Gate, mode: StructuralMutationMode) -> str:
    if gate.guest:
        return "guest:range" if mode is StructuralMutationMode.APPLY else GUEST_SUGGEST_REASON
    return "host:range" if gate.intent is not None else "agent:range"


def structural_mode_from_payload(payload: Mapping[str, Any]) -> StructuralMutationMode:
    """Read injected ``_structural_mode`` (set by DocumentSyncService.submit)."""
    raw = payload.get("_structural_mode", StructuralMutationMode.APPLY.value)
    try:
        return StructuralMutationMode(str(raw))
    except ValueError as exc:
        raise CodedValueError(
            f"invalid _structural_mode: {raw!r}", code="structural_mode_invalid"
        ) from exc
