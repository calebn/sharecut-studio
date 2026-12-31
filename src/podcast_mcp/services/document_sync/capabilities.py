"""Which guest document commands each review-link role may run.

A share's capabilities resolve to a review role (``REVIEW_ROLE_CAPABILITIES``);
the role decides the command set. Viewers run none, Commenters suggest, and
Editors also apply and decide suggestions. A share that holds no role in full
runs none. ``policy`` asks these predicates whether a guest applies or proposes.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

from podcast_mcp.engines.effect_filters import validate_effect_params
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.services.collaboration import (
    REVIEW_ROLE_CAPABILITIES,
    ReviewRole,
    review_role_for_capabilities,
)
from podcast_mcp.services.document_sync.actor_policy import guest_verdict
from podcast_mcp.services.document_sync.registry import COMMANDS, commands_in_family
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError

# Structural ops share one command type; policy chooses apply vs propose.
STRUCTURAL_COMMANDS: frozenset[str] = commands_in_family("structural")

COMMENT_COMMANDS: frozenset[str] = commands_in_family("comments")

SHARE_CHECKED_COMMENT_TYPES: frozenset[str] = frozenset(
    t for t in COMMENT_COMMANDS if COMMANDS[t].guest_capability is not None
)

HOST_ONLY_DOCUMENT_COMMANDS: frozenset[str] = frozenset(
    t for t, spec in COMMANDS.items() if spec.host_only_reason is not None
)


def _role_commands(role: ReviewRole) -> frozenset[str]:
    return frozenset(
        t
        for t, spec in COMMANDS.items()
        if spec.family != "comments"
        and guest_verdict(REVIEW_ROLE_CAPABILITIES[role], t) is not Verdict.REFUSE
    )


ROLE_DOCUMENT_COMMANDS: Mapping[ReviewRole, frozenset[str]] = {
    role: _role_commands(role) for role in ReviewRole
}

SUGGEST_COMMANDS: frozenset[str] = ROLE_DOCUMENT_COMMANDS[ReviewRole.COMMENTER]

EDIT_COMMANDS: frozenset[str] = frozenset(
    t
    for t in ROLE_DOCUMENT_COMMANDS[ReviewRole.EDITOR]
    if guest_verdict(REVIEW_ROLE_CAPABILITIES[ReviewRole.COMMENTER], t) is not Verdict.ALLOW
)


def document_command_types_for_caps(caps: list[str] | None) -> frozenset[str]:
    """Document command types allowed for a share's capability set.

    The same set applies on the browser and the guest MCP surface.
    """
    role = review_role_for_capabilities(caps)
    return ROLE_DOCUMENT_COMMANDS[role] if role is not None else frozenset()


def edit_commands_allowed(caps: list[str] | None) -> bool:
    """Whether the share is an Editor: it applies edits and decides suggestions.

    Edit-only side surfaces (render preview, media upload) follow this, so they
    match the commands the guest can run.
    """
    return review_role_for_capabilities(caps) is ReviewRole.EDITOR


def authorize_document_command(
    caps: Collection[str],
    command_type: str,
) -> Verdict:
    found = Verdict.REFUSE if command_type not in COMMANDS else guest_verdict(caps, command_type)
    if found is Verdict.REFUSE:
        raise CodedPermissionError(
            f"share capabilities do not allow document command: {command_type}",
            code="share_capability_required",
        )
    return found


def stamp_guest_payload(command_type: str, payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """The payload a share's command runs with: a listing value it sets is marked as the guest's."""
    if command_type == "SetFeedField":
        return {**payload, "by": "guest"}
    return payload


def authorize_document_payload(
    caps: Collection[str],
    command_type: str,
    payload: dict[str, Any],
) -> None:
    """Raise PermissionError if *caps* may run *command_type* but not this payload shape.

    A room tone fill without a range (no ``start_sec``/``end_sec``) is host-only; a guest
    Editor fills an explicit range. A guest edits only this episode's listing values
    (an episode row a person may pin), never the show's (``channel.*``). An effect ``model`` param names a host file
    and is host-only. Effect params are checked against the effect's schema.
    """
    if command_type in {"SetFeedField", "ClearFeedField"}:
        from podcast_mcp.feed.fields import guest_pinnable, lookup

        key = payload.get("key")
        if isinstance(key, str) and lookup(key) is None:
            raise CodedValueError(f"{key} is not a listing field", code="feed_field_unknown")
        if not isinstance(key, str) or not guest_pinnable(key, "episode"):
            raise CodedPermissionError(
                "guests edit this episode's listing values, not the show's",
                code="share_capability_required",
            )
        if payload.get("by", "person") not in {"person", "guest"}:
            raise CodedPermissionError(
                "a share link edits as a person; only an agent session can set a value as an agent",
                code="share_capability_required",
            )
        return
    if command_type == "SetDeliverSkip":
        output = payload.get("output")
        if output == "chapters":
            return
        if output == "feed":
            if guest_verdict(caps, "SetFeedField") is Verdict.REFUSE:
                raise CodedPermissionError(
                    "skipping show notes and feed requires listing edit permission",
                    code="share_capability_required",
                )
            return
        if output in {"listen", "clips"}:
            raise CodedPermissionError(
                "skipping listen links and clips is host-only",
                code="share_capability_required",
            )
        raise CodedValueError(f"{output} cannot be skipped", code="invalid_deliver_output")
    if command_type == "FillRoomTone" and (
        payload.get("start_sec") is None or payload.get("end_sec") is None
    ):
        raise CodedPermissionError(
            "a room tone fill without a range is host-only; guests fill a selected range",
            code="share_capability_required",
        )
    names_settings = command_type in {"AddEffect", "ChangeEffect"}
    if names_settings and not isinstance(payload.get("params") or {}, Mapping):
        raise CodedValueError("effect params must be an object", code="invalid_effect_params")
    if names_settings and "model" in (payload.get("params") or {}):
        raise CodedPermissionError(
            "an effect model file is host-only; guests leave out the model",
            code="share_capability_required",
        )
    if command_type == "AddEffect" and payload.get("effect"):
        validate_effect_params(payload["effect"], payload.get("params"))
