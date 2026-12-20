"""Document-plane project setting handlers: saved at once, with no history step."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.services.app import ProjectWorkspace


def set_agent_review(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    mode = p["mode"]
    with ws.transaction() as project:
        previous = project.meta.agent_review
        if previous == mode:
            return {"unchanged": True, "agent_review": mode}
        project.meta.agent_review = mode
        ws.save()
    return {"agent_review": mode, "previous": previous}
