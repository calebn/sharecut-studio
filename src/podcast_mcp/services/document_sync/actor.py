from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.models.actor import (
    HTTP_AGENT_SLUG,
    Actor,
    Guest,
    HostAgent,
    HostPerson,
    Intent,
    SubmitActor,
    System,
    author_of,
    is_through_link_assistant,
)
from podcast_mcp.models.agent_policy import ActorClass
from podcast_mcp.services.collaboration import ReviewRole, review_role_for_capabilities, share_id_of
from podcast_mcp.services.session_sync import ClientRole
from podcast_mcp.util.coded_error import CodedValueError

_GUEST_CLASS: dict[ReviewRole | None, ActorClass] = {
    ReviewRole.COMMENTER: "guest_commenter",
    ReviewRole.EDITOR: "guest_editor",
}
_PERSON_ROLE: dict[str, ClientRole] = {"studio": "viewer", "cli": "cli"}


def actor_class(actor: SubmitActor) -> ActorClass:
    match actor:
        case HostPerson():
            return "host_person"
        case HostAgent():
            return "host_agent"
        case Guest():
            return _GUEST_CLASS.get(
                review_role_for_capabilities(sorted(actor.capabilities)), "guest_viewer"
            )


def audit_kind(actor: Actor) -> str:
    return "system" if isinstance(actor, System) else actor_class(actor)


def audit_author(actor: Actor) -> str | None:
    match actor:
        case Guest():
            return actor.display_name or author_of(actor)
        case System():
            return actor.author
        case HostAgent():
            return author_of(actor)
        case HostPerson():
            return None


def journal_role(actor: Actor) -> ClientRole:
    match actor:
        case HostPerson():
            return _PERSON_ROLE[actor.surface]
        case Guest():
            return "guest"
        case _:
            return "agent"


def host_actor_for_role(role: str, client_id: str) -> HostPerson | HostAgent:
    match role:
        case "viewer":
            return HostPerson("studio", client_id)
        case "cli":
            return HostPerson("cli", client_id)
        case "agent":
            return HostAgent(HTTP_AGENT_SLUG, client_id)
    raise CodedValueError(f"Unknown client role: {role!r}", code="unknown_client_role")


def guest_actor(
    share: Mapping[str, Any],
    client_id: str,
    display_name: str | None = None,
    *,
    seen_as: str | None = None,
) -> Guest:
    return Guest(
        share_id_of(share),
        client_id,
        frozenset(share.get("capabilities") or ()),
        display_name,
        assistant_made=bool(share.get("minted_by")),
        seen_as=seen_as,
        through_assistant=is_through_link_assistant(),
    )


def intent_from_wire(structural_mode: str | None, default: Intent | None = None) -> Intent | None:
    return "propose" if structural_mode == "propose" else default
