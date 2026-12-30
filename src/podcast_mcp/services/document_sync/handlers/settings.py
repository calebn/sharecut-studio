"""Document-plane project setting handlers: saved at once, with no history step."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.project.history.session import is_settling, settle_without_step
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.pipeline import shipped_room_tone_switch


def set_agent_review(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    mode = p["mode"]
    with ws.transaction() as project:
        previous = project.meta.agent_review
        if previous == mode:
            return {"unchanged": True, "agent_review": mode}
        project.meta.agent_review = mode
        ws.save()
    return {"agent_review": mode, "previous": previous}


def set_room_tone_extract(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    enabled = p["enabled"]
    saved = None if enabled == shipped_room_tone_switch() else enabled
    with ws.transaction() as project:
        if project.meta.room_tone_extract_bed == saved and not is_settling():
            return {"unchanged": True, "enabled": enabled}
        project.meta.room_tone_extract_bed = saved
        settle_without_step(project)
        ws.save()
    return {"enabled": enabled}
