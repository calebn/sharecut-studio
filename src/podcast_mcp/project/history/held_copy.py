"""Held commands for a copy of a project that starts with an empty History."""

from __future__ import annotations

from typing import Any

from podcast_mcp.models.history import HISTORY_ROOT_ID
from podcast_mcp.project.history.held_times import with_times_now
from podcast_mcp.project.history.manager import HistoryManager
from podcast_mcp.project.history.moves import moves_between
from podcast_mcp.project.history.moves_read_at import moves_read_at
from podcast_mcp.project.store import ProjectStore
from podcast_mcp.util.coded_error import CodedValueError


def held_for_copy(store: ProjectStore) -> dict[str, dict[str, Any]]:
    """The held commands of the project in *store*, by item id, as if they were suggested just now.

    A copy has none of the steps that they were suggested at. One whose part of the show has
    changed is left out: in the copy it stays pending, as it would in the project itself.
    """
    project, manager = store.load(), HistoryManager(store)
    head = project.history.head_id()
    placed: dict[str, dict[str, Any]] = {}
    for item in project.edit_decisions:
        held = item.command_proposal
        if held is None:
            continue
        payload = dict(held.payload)
        read_at = payload.get("times_head_id") or held.base_head_id
        if held.command_type == "MoveClips":
            payload["clips"] = moves_read_at(project, payload["clips"], read_at)
        elif "times_head_id" in payload and moves_between(project.history, read_at, head) != ():
            continue
        try:
            payload = with_times_now(manager, project, held, payload)
        except CodedValueError:
            continue
        if "times_head_id" in payload:
            payload["times_head_id"] = None
        placed[item.id] = {"payload": payload, "base_head_id": HISTORY_ROOT_ID}
    return placed
