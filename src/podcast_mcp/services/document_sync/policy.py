"""Apply-vs-propose policy for structural and selected-range document commands.

The host and Editors **apply** immediately (undo via History) and
may approve or reject pending decisions. Commenters only **propose** pending
decisions for an Editor or the host. Viewers are denied. The gate (``open_gate``) reads the
verdict from ``actor_policy`` and the caller's ``intent``; a guest's capabilities decide on every
surface (DAW, transcript, guest MCP), narrowed to the assistant's verdict on a link an assistant
made; only the host's own agents are told apart by intent.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from podcast_mcp.edits.edit_reasons import GUEST_SUGGEST_REASON
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.actor import Guest, HostAgent, HostPerson, Intent, SubmitActor, author_of
from podcast_mcp.models.agent_policy import ActorClass, AgentReview, Verdict
from podcast_mcp.services.collaboration import assistant_link_refusal
from podcast_mcp.services.document_sync.actor import actor_class, audit_author
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.services.document_sync.capabilities import (
    COMMENT_COMMANDS,
    SHARE_CHECKED_COMMENT_TYPES,
    STRUCTURAL_COMMANDS,
    authorize_document_command,
)
from podcast_mcp.services.document_sync.commands import (
    PROGRAMMATIC_COMMAND,
    DocumentCommand,
    TrustedCommandContext,
)
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError

if TYPE_CHECKING:
    from podcast_mcp.services.app import ProjectWorkspace

AUTHORED_COMMANDS: frozenset[str] = frozenset(
    {
        "SuggestPendingEdit",
        "ProposeChapter",
        "ProposeDucking",
        "ProposeEnvelope",
        "EditSelectedRange",
        "ShortenWordGaps",
        "ProposeCommand",
        *STRUCTURAL_COMMANDS,
    }
)

AGENT_CREDITED_COMMANDS: frozenset[str] = frozenset(
    {
        "StageTimeRangeCut",
        "StageTextMatchCut",
        "StageUtteranceCut",
        "StageWordsCut",
        "ProposeTighten",
        "ApplyEditPlan",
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
    edit_author: str | None
    audit_author: str | None
    agent_review: AgentReview = "required"
    command_type: str | None = None
    initial_verdict: Verdict | None = None
    #: A host agent, or a guest on a link an assistant made.
    follows_agent_review: bool = False
    scoped_approval_grant_id: str | None = None
    scoped_approval_host: str | None = None
    scoped_approval_port: int | None = None
    scoped_approval_actor_slug: str | None = None

    @property
    def guest(self) -> bool:
        return self.row.startswith("guest_")

    @property
    def queued_under(self) -> AgentReview | None:
        return self.agent_review if self.row == "host_agent" else None

    @property
    def guest_editor(self) -> bool:
        return self.row == "guest_editor"


HOST_GATE = Gate("host_person", Verdict.ALLOW, None, None, None)


def _on_assistant_link(share: Verdict, assistant: Verdict) -> Verdict:
    """What an assistant-made link may do: the share's verdict, narrowed to the assistant's."""
    if assistant in (Verdict.HOLD, Verdict.REFUSE):
        raise assistant_link_refusal()
    return share if assistant is Verdict.ALLOW else assistant


def open_gate(
    actor: SubmitActor,
    command_type: str,
    intent: Intent | None,
    *,
    share_checked_comment: bool = False,
    agent_review: AgentReview | None = None,
    project: EpisodeProject | None = None,
) -> Gate:
    effective_review: AgentReview = (
        agent_review
        if agent_review is not None
        else (project.meta.agent_review if project is not None else "required")
    )
    if isinstance(actor, Guest):
        if share_checked_comment and command_type not in SHARE_CHECKED_COMMENT_TYPES:
            raise CodedPermissionError(
                f"{command_type} is not a share-checked comment command",
                code="share_capability_required",
            )
        if not share_checked_comment and command_type in COMMENT_COMMANDS:
            raise CodedPermissionError(
                f"share capabilities do not allow document command: {command_type}",
                code="share_capability_required",
            )
        found = judged = authorize_document_command(actor.capabilities, command_type)
        row = actor_class(actor)
        if actor.assistant_made:
            judged = verdict(
                "host_agent", command_type, agent_review=effective_review, project=project
            )
            found = _on_assistant_link(found, judged)
    else:
        row = actor_class(actor)
        found = judged = verdict(row, command_type, agent_review=effective_review, project=project)
        if found is Verdict.REFUSE:
            raise CodedPermissionError(
                f"{author_of(actor)} may not run document command: {command_type}",
                code="actor_not_permitted",
            )
    return Gate(
        row,
        found,
        intent,
        None if isinstance(actor, HostPerson) else author_of(actor),
        audit_author(actor),
        effective_review,
        command_type,
        judged,
        row == "host_agent" or (isinstance(actor, Guest) and actor.assistant_made),
    )


def apply_scoped_sharing_gate(
    gate: Gate,
    command_type: str,
    payload: Mapping[str, Any],
    actor: SubmitActor,
    project_path: Path,
) -> Gate:
    """Honor an active scoped host approval (or loopback bind) for ``OpenNetworkViewer``."""
    if (
        command_type != "OpenNetworkViewer"
        or not isinstance(actor, HostAgent)
        or gate.verdict is not Verdict.HOLD
    ):
        return gate
    from podcast_mcp.services.collaboration import authorize_delegated_sharing

    raw_host = payload.get("host", "")
    raw_port = payload.get("port", 8765)
    if (
        not isinstance(raw_host, str)
        or not isinstance(raw_port, int)
        or isinstance(raw_port, bool)
        or not (1 <= raw_port <= 65535)
    ):
        return gate
    port_num = raw_port
    decision = authorize_delegated_sharing(
        project_path,
        "launch_network_viewer",
        actor=actor,
        host=raw_host,
        port=port_num,
    )
    if decision.verdict != "allow":
        return gate
    return replace(
        gate,
        verdict=Verdict.ALLOW,
        initial_verdict=Verdict.ALLOW,
        scoped_approval_grant_id=decision.grant_id,
        scoped_approval_host=raw_host,
        scoped_approval_port=port_num,
        scoped_approval_actor_slug=actor.slug,
    )


def open_submit_gate(
    actor: SubmitActor,
    command: DocumentCommand,
    intent: Intent | None,
    trusted_context: TrustedCommandContext,
    ws: ProjectWorkspace,
    credit: str | None,
) -> tuple[Gate, TrustedCommandContext]:
    """The gate one submit runs under, and the context its write gets."""
    gate = apply_scoped_sharing_gate(
        open_gate(
            actor,
            command.type,
            intent,
            share_checked_comment=trusted_context.share_checked_comment,
            project=ws.project,
        ),
        command.type,
        command.payload,
        actor,
        ws.path,
    )
    gate = replace(gate, edit_author=credit) if credit else gate
    if gate.follows_agent_review:
        trusted_context = replace(
            trusted_context, boundary_intent=PROGRAMMATIC_COMMAND.boundary_intent
        )
    return gate, trusted_context


def structural_mode(gate: Gate) -> StructuralMutationMode:
    if gate.intent == "propose" or gate.verdict is Verdict.PROPOSE:
        return StructuralMutationMode.PROPOSE
    return StructuralMutationMode.APPLY


def range_mode(gate: Gate) -> StructuralMutationMode:
    if gate.verdict is Verdict.PROPOSE or (not gate.guest and gate.intent is None):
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


def refuse_not_own(gate: Gate, ids: Iterable[str] = ()) -> NoReturn:
    """Refuse the whole command; ``ids`` are the items in it that someone else made."""
    if gate.guest and gate.follows_agent_review:
        raise assistant_link_refusal()
    listed = ", ".join(ids)
    named = f", and these are not: {listed}. Nothing changed; leave them out" if listed else ""
    raise CodedPermissionError(
        "Commenters may retime only their own suggestions"
        if gate.guest
        else f"this actor may change only its own items{named}",
        code="share_capability_required" if gate.guest else "actor_not_permitted",
    )


def range_reason(gate: Gate, mode: StructuralMutationMode) -> str:
    if gate.guest:
        return "guest:range" if mode is StructuralMutationMode.APPLY else GUEST_SUGGEST_REASON
    return "host:range" if may_decide_exact_range(gate) else "agent:range"


def structural_mode_from_payload(payload: Mapping[str, Any]) -> StructuralMutationMode:
    """Read injected ``_structural_mode`` (set by DocumentSyncService.submit)."""
    raw = payload.get("_structural_mode", StructuralMutationMode.APPLY.value)
    try:
        return StructuralMutationMode(str(raw))
    except ValueError as exc:
        raise CodedValueError(
            f"invalid _structural_mode: {raw!r}", code="structural_mode_invalid"
        ) from exc
