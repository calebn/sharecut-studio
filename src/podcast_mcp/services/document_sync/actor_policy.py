"""What each kind of submitter may do with each document command, derived from the registry.

The host person may do everything. A guest follows its share's capabilities, and the table reads
the role gates the registry already holds. The host's MCP agent follows ``CommandSpec.agent``:

- An agent may be allowed only what changes nothing a listener hears, nothing published and no
  host decision.
- Deciding a proposal or moving history is refused, except that with agent review off an agent
  may decide or undo only its own item or head step.
- Everything else waits for the host, or with agent review off applies as the agent's own step.
- A command whose ``CommandSpec.loses`` names something Undo cannot bring back waits at both
  settings.

Rerunning a generator that replaces existing candidates, and closing another person's request,
are host decisions.

``CommandSpec.agent`` has no default, so a new command cannot reach agents until someone
chooses its rule. ``contracts/actor-policy.json`` is generated from this table.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping

from podcast_mcp.clips.social import propose_social_clips_replaces
from podcast_mcp.edits.tighten.propose import propose_tighten_replaces
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.agent_policy import (
    ActorClass,
    AgentReview,
    Allow,
    AllowOwn,
    Hold,
    HoldCondition,
    HoldIf,
    Propose,
    Refuse,
    Verdict,
)
from podcast_mcp.models.irreversible import IRREVERSIBLE
from podcast_mcp.services.collaboration import (
    REVIEW_ROLE_CAPABILITIES,
    ReviewRole,
    has_capability,
    review_role_for_capabilities,
)
from podcast_mcp.services.document_sync.command_spec import LOOSENED_AT_OFF, CommandSpec
from podcast_mcp.services.document_sync.registry import COMMANDS
from podcast_mcp.services.document_sync.reviewable import REVIEWABLE_BY_DEFAULT
from podcast_mcp.util.coded_error import CodedValueError

ACTOR_CLASSES: tuple[ActorClass, ...] = (
    "host_person",
    "host_agent",
    "guest_viewer",
    "guest_commenter",
    "guest_editor",
)
AGENT_REVIEWS: tuple[AgentReview, ...] = ("required", "off")

_GUEST_ROLES: Mapping[str, ReviewRole] = {
    "guest_viewer": ReviewRole.VIEWER,
    "guest_commenter": ReviewRole.COMMENTER,
    "guest_editor": ReviewRole.EDITOR,
}
_RANK: Mapping[ReviewRole, int] = {
    ReviewRole.VIEWER: 0,
    ReviewRole.COMMENTER: 1,
    ReviewRole.EDITOR: 2,
}


_HOLD_CONDITIONS: Mapping[HoldCondition, Callable[[EpisodeProject], bool]] = {
    "replaces_tighten": propose_tighten_replaces,
    "replaces_social_clips": propose_social_clips_replaces,
}


def _agent_verdict(
    spec: CommandSpec, agent_review: AgentReview, *, project: EpisodeProject | None = None
) -> Verdict:
    if spec.loses is not None:
        return Verdict.HOLD
    explicit = agent_review == "off" and spec.agent_off is not None
    rule = spec.agent_off if explicit and spec.agent_off is not None else spec.agent
    loosened = agent_review == "off" and not explicit
    match rule:
        case Hold():
            return Verdict.ALLOW if loosened else Verdict.HOLD
        case HoldIf(condition=condition):
            if loosened:
                return Verdict.ALLOW
            if project is None or _HOLD_CONDITIONS[condition](project):
                return Verdict.HOLD
            return Verdict.ALLOW
        case Propose():
            return Verdict.ALLOW if loosened else Verdict.PROPOSE
        case Allow():
            return Verdict.ALLOW
        case AllowOwn():
            return Verdict.ALLOW_OWN
        case Refuse():
            return Verdict.REFUSE


def agent_reason_off(command_type: str, spec: CommandSpec) -> str | None:
    if spec.loses is not None:
        return IRREVERSIBLE[spec.loses].loses
    loosened = (
        isinstance(spec.agent, Hold | HoldIf | Propose) or command_type in REVIEWABLE_BY_DEFAULT
    )
    if spec.agent_off is None and loosened:
        return LOOSENED_AT_OFF
    return getattr(spec.agent_off or spec.agent, "reason", None)


def _guest_verdict(capabilities: Collection[str], spec: CommandSpec) -> Verdict:
    caps = list(capabilities)
    if spec.family == "comments":
        held = spec.guest_capability is not None and has_capability(caps, spec.guest_capability)
        return Verdict.ALLOW if held else Verdict.REFUSE
    role = review_role_for_capabilities(caps)
    if role is None or spec.guest is None or _RANK[role] < _RANK[spec.guest]:
        return Verdict.REFUSE
    if role is ReviewRole.COMMENTER and spec.editor_applies:
        return Verdict.ALLOW_OWN if spec.commenter_own_only else Verdict.PROPOSE
    return Verdict.ALLOW


def _spec(command_type: str) -> CommandSpec:
    spec = COMMANDS.get(command_type)
    if spec is None:
        raise CodedValueError(
            f"unknown document command: {command_type}", code="document_command_unknown"
        )
    return spec


def guest_verdict(capabilities: Collection[str], command_type: str) -> Verdict:
    return _guest_verdict(capabilities, _spec(command_type))


def verdict(
    cls: ActorClass,
    command_type: str,
    *,
    agent_review: AgentReview = "required",
    project: EpisodeProject | None = None,
) -> Verdict:
    spec = _spec(command_type)
    if cls == "host_person":
        return Verdict.ALLOW
    if cls == "host_agent":
        return _agent_verdict(spec, agent_review, project=project)
    return _guest_verdict(REVIEW_ROLE_CAPABILITIES[_GUEST_ROLES[cls]], spec)


def policy_matrix(agent_review: AgentReview) -> Mapping[tuple[str, ActorClass], Verdict]:
    return {
        (command_type, cls): verdict(cls, command_type, agent_review=agent_review)
        for command_type in COMMANDS
        for cls in ACTOR_CLASSES
    }
