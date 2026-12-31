from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal, cast

from pydantic import ValidationError

from podcast_mcp.edits.command_proposals import settle_command
from podcast_mcp.edits.cut_labels import cut_label
from podcast_mcp.edits.decisions import PendingEditChangedError
from podcast_mcp.models import CommandProposal, EditDecision, EpisodeProject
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
from podcast_mcp.project.history.episode_at import Past
from podcast_mcp.project.history.held_times import with_times_now
from podcast_mcp.project.history.session import mutation_epilogue
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.services.document_sync.agent_forms import stamp_agent_credit
from podcast_mcp.services.document_sync.commands import (
    PROGRAMMATIC_COMMAND,
    DocumentCommand,
    DocumentCommandType,
    TrustedCommandContext,
)
from podcast_mcp.services.document_sync.edit_handler_results import HeldEditSummary
from podcast_mcp.services.document_sync.expected_file import check_expected_file
from podcast_mcp.services.document_sync.held_runs import (
    applied_to_digest,
    is_prepared,
    owns_a_run,
    prepare_held,
    replays_in_background,
    runs_in_background,
    start_held_run,
)
from podcast_mcp.services.document_sync.held_shown import held_as_shown
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.services.document_sync.policy import Gate
from podcast_mcp.services.document_sync.render_locks import held_render_lock, ready_files_for
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError
from podcast_mcp.util.write_failure import project_write_failed

if TYPE_CHECKING:
    from podcast_mcp.services.document_sync.service import DocumentSyncService

log = logging.getLogger(__name__)

GUEST_DECIDING_COMMANDS = frozenset(
    {"ApproveEdits", "RejectEdits", "ApplySuggestedActions", "UpdatePendingEdit"}
)


def hold_rewrite(command: DocumentCommand, gate: Gate) -> tuple[DocumentCommand, Gate]:
    if command.type == "ProposeCommand":
        raise CodedPermissionError(
            "only the gate holds an agent command for the host", code="actor_not_permitted"
        )
    if gate.verdict is not Verdict.HOLD:
        return command, gate
    held_payload = dict(validate_payload(command.type, command.payload))
    stamp_agent_credit(command.type, held_payload, gate.edit_author)
    held = replace(
        command,
        type="ProposeCommand",
        payload={
            "command_type": command.type,
            "proposed_command_id": command.command_id,
            "payload": held_payload,
        },
    )
    return held, replace(gate, verdict=Verdict.ALLOW)


def audit_outcome(result: Mapping[str, Any]) -> Literal["applied", "unchanged", "held"]:
    if result.get("status") == "held":
        return "held"
    if result.get("unchanged") is True or result.get("approved_ids") == []:
        return "unchanged"
    return "applied"


def is_agent_item(item: EditDecision) -> bool:
    return item.command_proposal is not None or agent_slug_of(item.author) is not None


def _named_ids(payload: Mapping[str, Any]) -> set[str]:
    ids = payload.get("ids")
    overrides = payload.get("overrides")
    named = {str(i) for i in ids} if isinstance(ids, list) else set()
    named |= {str(i) for i in overrides} if isinstance(overrides, Mapping) else set()
    return named | ({str(payload["id"])} if payload.get("id") is not None else set())


def leave_agent_items_to_the_host(
    command: DocumentCommand, project: EpisodeProject
) -> Mapping[str, Any]:
    if command.type not in GUEST_DECIDING_COMMANDS:
        return command.payload
    agent_items = [e for e in project.edit_decisions if is_agent_item(e)]
    if {e.id for e in agent_items} & _named_ids(command.payload):
        raise CodedPermissionError(
            "the host decides edits an agent proposed", code="host_decides_agent_proposals"
        )
    if (
        command.type == "ApplySuggestedActions"
        and agent_items
        and command.payload.get("ids") is None
        and command.payload.get("revise") is not True
    ):
        skipped = {e.id for e in agent_items}
        return {
            **command.payload,
            "ids": [e.id for e in project.edit_decisions if e.id not in skipped],
        }
    return command.payload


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


def applies_cuts(command: DocumentCommand, project: EpisodeProject) -> bool:
    """Whether the command can land a cut, whose room tone is picked from the pools."""
    if command.type != "ApproveEdits":
        return command.type == "ApplySuggestedActions"
    ids = command.payload.get("ids")
    if not isinstance(ids, list):
        return True
    background = {e.id for e in project.edit_decisions if replays_in_background(e)}
    return not background.issuperset(map(str, ids))


def approval_runs(items: list[EditDecision]) -> list[list[EditDecision]]:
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
    known: set[str] = field(default_factory=set)
    decided: set[str] = field(default_factory=set)
    approved: set[str] = field(default_factory=set)
    seen: dict[str, dict[str, Any]] = field(default_factory=dict)
    pending: set[str] = field(default_factory=set)
    applied_to: str = ""


def _result_of(reply: Any) -> Mapping[str, Any]:
    result = ((reply.get("command") or {}).get("payload") or {}).get("result")
    return result if isinstance(result, dict) else {}


def approve_held(
    svc: DocumentSyncService,
    command: DocumentCommand,
    *,
    actor: SubmitActor,
    intent: Intent | None,
    trusted_context: TrustedCommandContext,
) -> Mapping[str, Any] | None:
    from podcast_mcp.services.document_sync.service import _file_wire, existing_document_command

    report = _Report()
    ids = command.payload.get("ids") if command.type == "ApproveEdits" else None
    if approves_commands(command, actor, svc.ws.project) and not owns_a_run():
        ready_files_for(
            svc.ws,
            [
                (e.command_proposal.command_type, e.command_proposal.payload)
                for e in svc.ws.project.edit_decisions
                if e.command_proposal is not None
                and e.id in cast(list[object], ids)
                and not runs_in_background(e)
            ],
            actor,
        )
    with held_render_lock(svc.ws.project, ids), svc._project_ownership():
        store = svc._existing_store()
        if not approves_commands(command, actor, svc.ws.project) or (
            store is not None and existing_document_command(store, command) is not None
        ):
            return None
        check_expected_file(
            command.expected_file,
            _file_wire(svc.ws.loaded_file_revision),
            project_path=svc.ws.path,
        )
        command.expected_file = None
        waiting = _approve_each(svc, command, actor, intent, trusted_context, report)
    while waiting is not None:
        failure = prepare_held(svc, waiting)
        if failure is not None:
            report.decided.add(waiting.id)
            report.held.append(failure)
        with held_render_lock(svc.ws.project, [waiting.id]), svc._project_ownership():
            waiting = _approve_each(
                svc, command, actor, intent, trusted_context, report, ready=waiting.id
            )
    return _approval_result(command, report)


def _approve_each(
    svc: DocumentSyncService,
    command: DocumentCommand,
    actor: SubmitActor,
    intent: Intent | None,
    trusted_context: TrustedCommandContext,
    report: _Report,
    *,
    ready: str | None = None,
) -> EditDecision | None:
    """Replay the requested items in order, up to the next one to prepare off the locks.

    An earlier item can change what a de-bleed reads, so each is prepared only once the items
    before it have landed. ``ready`` is the one just prepared. An item someone else edited while
    the locks were free stays pending, and so do all the rest if what they apply to changed then.
    """
    outer = dict(validate_payload("ApproveEdits", command.payload))
    requested = list(dict.fromkeys(map(str, outer["ids"])))
    project = svc.ws.project
    report.known = {e.id for e in project.edit_decisions} | {
        i for record in project.editorial.edit_log for i in record.decision_ids
    }
    moved, unreadable = False, None
    if ready is not None:
        try:
            moved = applied_to_digest(svc, requested, report.pending) != report.applied_to
        except CodedValueError as exc:
            unreadable = exc
    todo: list[EditDecision] = []
    for item in project.edit_decisions:
        if item.id not in requested or item.id in report.decided:
            continue
        edited = item.id in report.seen and report.seen[item.id] != item.model_dump(mode="json")
        if unreadable is not None:
            _leave(report, project, item, str(unreadable), unreadable.code)
            continue
        if moved or edited:
            _leave(
                report,
                project,
                item,
                f"{'This edit' if edited else 'The project'} changed while the approval was "
                "running. Review it and approve it again",
                PendingEditChangedError.code,
            )
            continue
        todo.append(item)
    waiting = next(
        (e for e in todo if e.id != ready and is_prepared(e) and not runs_in_background(e)), None
    )
    if waiting is not None:
        todo = todo[: todo.index(waiting)]
    report.decided |= {e.id for e in todo}

    def submit(
        inner: DocumentCommand, context: TrustedCommandContext, credit: str | None = None
    ) -> Mapping[str, Any]:
        return _result_of(
            svc._submit(
                inner,
                actor=actor,
                intent=intent,
                audience="host",
                trusted_context=context,
                include_snapshot=False,
                wait_for_room_tone=False,
                credit=credit,
            )
        )

    gone: set[str] = set()
    for requested_run in approval_runs(todo):
        # An item before these can apply them (Auto edits), or take them along (Remove track).
        now = svc.ws.project
        there = {e.id for e in now.edit_decisions}
        run = [e for e in requested_run if e.id in there]
        applied = {i for record in now.editorial.edit_log for i in record.decision_ids}
        gone |= {e.id for e in requested_run} - there - applied
        if not run:
            continue
        if run[0].command_proposal is None:
            result = submit(
                DocumentCommand(
                    type="ApproveEdits",
                    payload={**outer, "ids": [e.id for e in run]},
                    client_id=command.client_id,
                    role=command.role,
                    client_seq=None,
                    command_id=f"{command.command_id}:{run[0].id}",
                    causation_id=command.command_id,
                ),
                trusted_context,
            )
            report.count += int(result.get("count") or 0)
            report.held += result.get("held") or []
            report.dropped += result.get("dropped_chapter_titles") or []
            for key in ("needs_confirmation", "confirm_ids"):
                if key in result:
                    report.asked.setdefault(key, result[key])
        elif runs_in_background(run[0]):
            report.held.append(start_held_run(svc, run[0], command, actor))
        else:
            _replay_held(svc.ws, run[0], command, submit, report)
    after = {e.id for e in svc.ws.project.edit_decisions}
    stayed = {h["id"] for h in report.held} | set(report.asked.get("confirm_ids") or [])
    report.approved |= {e.id for e in todo} - after - stayed - gone
    report.seen = {
        e.id: e.model_dump(mode="json")
        for e in svc.ws.project.edit_decisions
        if e.id in requested and e.id not in report.decided
    }
    if waiting is None:
        return None
    return _ready_to_release(svc, requested, waiting, report)


def _ready_to_release(
    svc: DocumentSyncService, requested: list[str], waiting: EditDecision, report: _Report
) -> EditDecision | None:
    project = svc.ws.project
    report.pending = {e.id for e in project.edit_decisions}
    try:
        report.applied_to = applied_to_digest(svc, requested, report.pending)
    except CodedValueError as exc:
        for item in project.edit_decisions:
            if item.id in report.seen:
                _leave(report, project, item, str(exc), exc.code)
        return None
    return waiting


def _leave(
    report: _Report, project: EpisodeProject, item: EditDecision, reason: str, code: str
) -> None:
    report.decided.add(item.id)
    report.held.append(
        {"id": item.id, "label": cut_label(project, item), "reason": reason, "code": code}
    )


def _approval_result(command: DocumentCommand, report: _Report) -> Mapping[str, Any]:
    requested = list(dict.fromkeys(map(str, command.payload["ids"])))
    decided: dict[str, Any] = {
        "count": report.count,
        "held": report.held,
        "unknown_ids": [i for i in requested if i not in report.known | report.decided],
        "approved_ids": [i for i in requested if i in report.approved],
        **report.asked,
    }
    if report.dropped:
        decided["dropped_chapter_titles"] = report.dropped
    return decided


def read_at_proposal(proposal: CommandProposal, payload: dict[str, Any]) -> None:
    if payload.get("times_head_id", "") is None:
        # An overlay or a pin goes to the words that it was proposed for.
        payload["times_head_id"] = proposal.base_head_id


@contextmanager
def replaying(
    item: EditDecision, command_id: str, client_id: str, settled: list[bool]
) -> Iterator[None]:
    """Run a held command as its proposer, and take it off the list in the step it records."""
    from podcast_mcp.services.collaboration import host_approved_replay

    proposer = HostAgent(AgentSlug(agent_slug_of(item.author) or DEFAULT_AGENT_SLUG), client_id)
    with (
        acting_as(proposer),
        host_approved_replay(command_id),
        mutation_epilogue(lambda p: settled.append(settle_command(p, item))),
    ):
        yield


def _replay_held(
    ws: ProjectWorkspace,
    item: EditDecision,
    command: DocumentCommand,
    submit: Callable[..., Mapping[str, Any]],
    report: _Report,
) -> None:
    proposal = item.command_proposal
    assert proposal is not None

    def stays(reason: str, code: str) -> None:
        label = held_as_shown(ws.project, item).reason or proposal.summary
        report.held.append({"id": item.id, "label": label, "reason": reason, "code": code})

    try:
        if verdict("host_agent", proposal.command_type) is not Verdict.HOLD:
            stays(
                f"{proposal.command_type} is not a command the host holds for agents",
                "command_not_held",
            )
            return
        payload = dict(validate_payload(proposal.command_type, proposal.payload))
    except (CodedValueError, ValidationError) as exc:
        stays(str(exc), getattr(exc, "code", "invalid_payload"))
        return
    stamp_agent_credit(proposal.command_type, payload, item.author)
    read_at_proposal(proposal, payload)
    inner = DocumentCommand(
        type=cast(DocumentCommandType, proposal.command_type),
        payload=payload,
        client_id=command.client_id,
        role=command.role,
        client_seq=None,
        command_id=f"{command.command_id}:{item.id}",
        causation_id=command.causation_id or command.command_id,
    )
    settled: list[bool] = []
    try:
        inner.payload = with_times_now(Past(ws.history(), ws.project), proposal, payload)
        with replaying(item, command.command_id, command.client_id, settled):
            result = submit(inner, PROGRAMMATIC_COMMAND, item.author)
    except Exception as exc:
        log.warning("held command %s could not be replayed", item.id, exc_info=True)
        told = project_write_failed(exc, ws.project.workspace_path()) or exc
        stays(str(told), getattr(told, "code", "replay_failed"))
        return
    if True not in settled:
        first: Mapping[str, Any] = next(iter(result.get("held") or []), {})
        stays(
            first.get("reason") or "the command changed nothing, so the item stays to be rejected",
            first.get("code") or "replay_not_applied",
        )
        return
    report.count += 1
    report.held += result.get("held") or []
