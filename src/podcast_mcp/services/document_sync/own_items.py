from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from podcast_mcp.models import EditDecision, EpisodeProject
from podcast_mcp.models.actor import DEFAULT_AGENT_SLUG, HTTP_AGENT_SLUG, agent_slug_of
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.policy import Gate, refuse_not_own

UNNAMED_AGENT_SLUGS = frozenset({DEFAULT_AGENT_SLUG, HTTP_AGENT_SLUG})
OWN_CHECKED_COMMANDS = frozenset(
    {"UpdatePendingEdit", "RejectEdits", "UpdateComment", "DeleteComment"}
)
OWN_STEP_COMMANDS = frozenset({"UndoHistory", "RedoHistory"})
AGENT_RANGE_REASON = "agent:range"


def _ids(payload: Mapping[str, Any], key: str) -> set[str]:
    raw = payload.get(key)
    if isinstance(raw, (list, tuple)):
        return {str(i) for i in raw}
    return set() if raw is None else {str(raw)}


def target_authors(
    command_type: str, payload: Mapping[str, Any], project: EpisodeProject
) -> Iterable[str | None]:
    if command_type in {"UpdatePendingEdit", "RejectEdits", "ApproveEdits"}:
        wanted = _ids(payload, "id") | _ids(payload, "ids")
        return [e.author for e in project.edit_decisions if e.id in wanted]
    wanted = _ids(payload, "comment_id")
    targeted = [c for c in project.comments if c.id in wanted]
    authors = [c.author for c in targeted]
    if command_type == "DeleteComment":
        authors += [reply.author for c in targeted for reply in c.replies]
    return authors


def _plain_own_item(item: EditDecision) -> bool:
    return (
        item.command_proposal is None
        and item.exact_range is None
        and item.reason != AGENT_RANGE_REASON
    )


def _owns_head_step(command_type: str, ws: ProjectWorkspace, mine: str) -> bool:
    owners = ws.history().step_owners(ws.project)
    return (owners.undo if command_type == "UndoHistory" else owners.redo) == mine


def authorize_own_targets(
    gate: Gate, command_type: str, payload: Mapping[str, Any], ws: ProjectWorkspace
) -> None:
    if gate.verdict is not Verdict.ALLOW_OWN:
        return
    mine = gate.edit_author
    unnamed = not gate.guest and agent_slug_of(mine) in UNNAMED_AGENT_SLUGS
    checked = command_type in OWN_CHECKED_COMMANDS | OWN_STEP_COMMANDS | {"ApproveEdits"}
    if mine is None or unnamed or not checked:
        refuse_not_own(gate)
    if command_type in OWN_STEP_COMMANDS:
        if not _owns_head_step(command_type, ws, mine):
            refuse_not_own(gate)
        return
    project = ws.project
    if any(author != mine for author in target_authors(command_type, payload, project)):
        refuse_not_own(gate)
    if command_type == "ApproveEdits" and not all(
        _plain_own_item(e) for e in project.edit_decisions if e.id in _ids(payload, "ids")
    ):
        refuse_not_own(gate)
