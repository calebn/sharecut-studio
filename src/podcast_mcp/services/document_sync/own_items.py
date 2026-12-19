from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.actor import DEFAULT_AGENT_SLUG, HTTP_AGENT_SLUG, agent_slug_of
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.services.document_sync.policy import Gate, refuse_not_own

UNNAMED_AGENT_SLUGS = frozenset({DEFAULT_AGENT_SLUG, HTTP_AGENT_SLUG})
OWN_CHECKED_COMMANDS = frozenset(
    {"UpdatePendingEdit", "RejectEdits", "UpdateComment", "DeleteComment"}
)


def _ids(payload: Mapping[str, Any], key: str) -> set[str]:
    raw = payload.get(key)
    if isinstance(raw, (list, tuple)):
        return {str(i) for i in raw}
    return set() if raw is None else {str(raw)}


def target_authors(
    command_type: str, payload: Mapping[str, Any], project: EpisodeProject
) -> Iterable[str | None]:
    if command_type in {"UpdatePendingEdit", "RejectEdits"}:
        wanted = _ids(payload, "id") | _ids(payload, "ids")
        return [e.author for e in project.edit_decisions if e.id in wanted]
    wanted = _ids(payload, "comment_id")
    targeted = [c for c in project.comments if c.id in wanted]
    authors = [c.author for c in targeted]
    if command_type == "DeleteComment":
        authors += [reply.author for c in targeted for reply in c.replies]
    return authors


def authorize_own_targets(
    gate: Gate, command_type: str, payload: Mapping[str, Any], project: EpisodeProject
) -> None:
    if gate.verdict is not Verdict.ALLOW_OWN:
        return
    mine = gate.edit_author
    unnamed = not gate.guest and agent_slug_of(mine) in UNNAMED_AGENT_SLUGS
    if mine is None or unnamed or command_type not in OWN_CHECKED_COMMANDS:
        refuse_not_own(gate)
    if any(author != mine for author in target_authors(command_type, payload, project)):
        refuse_not_own(gate)
