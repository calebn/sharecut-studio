from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.models.actor import agent_slug_of

HELD_COMMAND_ROW = "command"
HOST_ONLY_EVENT_TYPE = "ExternalMutate"
_AGENT_EVENT_TYPES = frozenset({"ProposeCommand"})


def hidden_from_guests(row: object) -> bool:
    if not isinstance(row, Mapping):
        return False
    return row.get("type") == HELD_COMMAND_ROW or agent_slug_of(row.get("author")) is not None


def guest_event_type(command_type: Any) -> Any:
    return HOST_ONLY_EVENT_TYPE if command_type in _AGENT_EVENT_TYPES else command_type
