from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.actor import agent_slug_of
from podcast_mcp.util.coded_error import CodedKeyError

HELD_COMMAND_ROW = "command"
HOST_ONLY_EVENT_TYPE = "ExternalMutate"
_AGENT_EVENT_TYPES = frozenset({"ProposeCommand"})


def hidden_from_guests(row: object) -> bool:
    if not isinstance(row, Mapping):
        return False
    return row.get("type") == HELD_COMMAND_ROW or agent_slug_of(row.get("author")) is not None


def guest_visible_project(project: EpisodeProject) -> EpisodeProject:
    seen = [e for e in project.edit_decisions if not hidden_from_guests(e.model_dump(mode="json"))]
    editorial = project.editorial.model_copy(update={"edit_decisions": seen})
    return project.model_copy(update={"editorial": editorial})


def guest_event_type(command: Mapping[str, Any]) -> Any:
    command_type = command.get("type")
    if command_type in _AGENT_EVENT_TYPES or (
        command.get("role") == "agent" and command_type != "SystemMutation"
    ):
        return HOST_ONLY_EVENT_TYPE
    return command_type


def refuse_unseen_edit(project: EpisodeProject, edit_id: str) -> None:
    edit = next((e for e in project.edit_decisions if e.id == edit_id), None)
    if edit is not None and hidden_from_guests(edit.model_dump(mode="json")):
        raise CodedKeyError(f"pending edit not found: {edit_id}", code="edit_not_found")
