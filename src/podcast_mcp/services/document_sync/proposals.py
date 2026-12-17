from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal, cast

from podcast_mcp.edits.command_proposals import settle_command
from podcast_mcp.models import EditDecision, EpisodeProject
from podcast_mcp.models.actor import (
    DEFAULT_AGENT_SLUG,
    AgentSlug,
    HostAgent,
    HostPerson,
    Intent,
    SubmitActor,
    acting_as,
    agent_slug_of,
)
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.project.history.session import mutation_epilogue
from podcast_mcp.services.document import EditService
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.services.document_sync.commands import (
    DocumentCommand,
    DocumentCommandType,
    TrustedCommandContext,
)
from podcast_mcp.services.document_sync.edit_handler_results import HeldEditSummary
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.services.document_sync.policy import Gate, agent_reads_its_own_column
from podcast_mcp.services.document_sync.registry import COMMANDS
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError

if TYPE_CHECKING:
    from podcast_mcp.services.document_sync import service_results as sr
    from podcast_mcp.services.document_sync.service import DocumentSyncService

DECIDING_COMMANDS = frozenset({"ApproveEdits", "RejectEdits", "ApplySuggestedActions"})


def hold_rewrite(command: DocumentCommand, gate: Gate) -> tuple[DocumentCommand, Gate]:
    if gate.verdict is not Verdict.HOLD:
        return command, gate
    payload = dict(validate_payload(command.type, command.payload))
    summary = COMMANDS[command.type].describe(payload)
    held = replace(
        command,
        type="ProposeCommand",
        payload={
            "command_type": command.type,
            "proposed_command_id": command.command_id,
            "payload": payload,
            "summary": summary.text,
            "span": list(summary.span) if summary.span else None,
            "track_ids": list(summary.track_ids),
            "overrides_audio_checks": payload.get("override_audio_checks") is True,
        },
    )
    return held, replace(gate, verdict=Verdict.ALLOW)


def audit_outcome(result: Mapping[str, Any]) -> Literal["applied", "unchanged", "held"]:
    if result.get("status") == "held":
        return "held"
    return "unchanged" if result.get("unchanged") is True else "applied"


def leave_agent_items_to_the_host(command: DocumentCommand, project: EpisodeProject) -> None:
    if command.type not in DECIDING_COMMANDS:
        return
    agent_ids = {e.id for e in project.edit_decisions if agent_slug_of(e.author) is not None}
    named = command.payload.get("ids")
    if named is None and command.type == "ApplySuggestedActions":
        if agent_ids:
            command.payload = {
                **command.payload,
                "ids": [e.id for e in project.edit_decisions if e.id not in agent_ids],
            }
        return
    if agent_ids.intersection(map(str, named or [])):
        raise CodedPermissionError(
            "the host decides edits an agent proposed", code="host_decides_agent_proposals"
        )


def approves_commands(
    command: DocumentCommand, actor: SubmitActor, project: EpisodeProject
) -> bool:
    ids = command.payload.get("ids")
    return (
        command.type == "ApproveEdits"
        and isinstance(actor, HostPerson)
        and isinstance(ids, list)
        and any(e.command_proposal is not None and e.id in ids for e in project.edit_decisions)
    )


def _runs(items: list[EditDecision]) -> list[list[EditDecision]]:
    runs: list[list[EditDecision]] = []
    for item in items:
        if item.command_proposal is None and runs and runs[-1][0].command_proposal is None:
            runs[-1].append(item)
        else:
            runs.append([item])
    return runs


@dataclass
class _Report:
    count: int = 0
    held: list[HeldEditSummary] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    asked: dict[str, Any] = field(default_factory=dict)


def _result_of(reply: Any) -> Mapping[str, Any]:
    result = ((reply.get("command") or {}).get("payload") or {}).get("result")
    return result if isinstance(result, dict) else {}


def hold_for_test(
    svc: DocumentSyncService, command: DocumentCommand, actor: HostAgent
) -> sr.DocumentSubmitResult:
    if verdict("host_agent", command.type) is not Verdict.HOLD:
        raise CodedValueError(f"{command.type} is not held for the host", code="command_not_held")
    with agent_reads_its_own_column():
        return svc.submit(command, actor=actor)


def approve_proposals(
    svc: DocumentSyncService,
    command: DocumentCommand,
    *,
    actor: SubmitActor,
    intent: Intent | None,
    trusted_context: TrustedCommandContext,
) -> Mapping[str, Any]:
    outer = dict(validate_payload("ApproveEdits", command.payload))
    requested = list(dict.fromkeys(map(str, outer["ids"])))
    project = svc.ws.project
    known = {e.id for e in project.edit_decisions} | {
        i for record in project.editorial.edit_log for i in record.decision_ids
    }
    before = {e.id for e in project.edit_decisions}
    report = _Report()

    def submit(inner: DocumentCommand) -> Mapping[str, Any]:
        return _result_of(
            svc._submit(
                inner,
                actor=actor,
                intent=intent,
                audience="host",
                trusted_context=trusted_context,
                include_snapshot=False,
            )
        )

    for number, run in enumerate(_runs([e for e in project.edit_decisions if e.id in requested])):
        if run[0].command_proposal is None:
            result = submit(
                DocumentCommand(
                    type="ApproveEdits",
                    payload={**outer, "ids": [e.id for e in run]},
                    client_id=command.client_id,
                    role=command.role,
                    client_seq=None,
                    command_id=f"{command.command_id}:{number}",
                    causation_id=command.command_id,
                )
            )
            report.count += int(result.get("count") or 0)
            report.held += result.get("held") or []
            report.dropped += result.get("dropped_chapter_titles") or []
            for key in ("needs_confirmation", "confirm_ids"):
                if key in result:
                    report.asked.setdefault(key, result[key])
        else:
            _replay_held(svc, run[0], command, submit, report)
    after = {e.id for e in svc.ws.project.edit_decisions}
    stayed = {h["id"] for h in report.held} | set(report.asked.get("confirm_ids") or [])
    decided: dict[str, Any] = {
        "count": report.count,
        "held": report.held,
        "unknown_ids": [i for i in requested if i not in known],
        "approved_ids": [i for i in requested if i in before and i not in after | stayed],
        **report.asked,
    }
    if report.dropped:
        decided["dropped_chapter_titles"] = report.dropped
    return decided


def _replay_held(
    svc: DocumentSyncService,
    item: EditDecision,
    command: DocumentCommand,
    submit: Any,
    report: _Report,
) -> None:
    proposal = item.command_proposal
    assert proposal is not None
    inner = DocumentCommand(
        type=cast(DocumentCommandType, proposal.command_type),
        payload=dict(proposal.payload),
        client_id=command.client_id,
        role=command.role,
        client_seq=None,
        command_id=f"{proposal.proposed_command_id}:approved",
        causation_id=command.command_id,
    )
    proposer = HostAgent(
        AgentSlug(agent_slug_of(item.author) or DEFAULT_AGENT_SLUG), command.client_id
    )
    try:
        with acting_as(proposer), mutation_epilogue(lambda p: settle_command(p, item.id)):
            submit(inner)
    except (DocumentConflictError, CodedValueError) as exc:
        report.held.append(
            {"id": item.id, "label": proposal.summary, "reason": str(exc), "code": exc.code}
        )
        return
    report.count += 1
    if any(e.id == item.id for e in svc.ws.project.edit_decisions):
        EditService(svc.ws).settle_command(item.id)
