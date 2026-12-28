"""Tell what an export noted down in the project apart from an edit."""

from __future__ import annotations

from typing import Any

from podcast_mcp.models import EpisodeProject, HistoryEntry
from podcast_mcp.models.history import EXPORT_FACTS_OPERATION, ProjectStateSnapshot
from podcast_mcp.project.store import history_snapshot_matches, read_history_snapshot

_FEED_FACTS = ("guid", "first_exported_at", "show_id")


def operation_of_unrecorded_state(
    project: EpisodeProject, head: HistoryEntry, state: ProjectStateSnapshot
) -> str | None:
    """``EXPORT_FACTS_OPERATION`` when ``state`` differs from ``head`` only by what an export
    saved without a step of its own: the episode's identity in its feed, and where a social
    clip's file is. ``None`` for any other state, and when ``head`` can't be read."""
    try:
        saved = read_history_snapshot(project, head)
    except (OSError, ValueError):
        return None
    files = {clip.get("id"): clip for clip in saved.social.get("clip_candidates") or []}
    clips = [
        _with(clip, files.get(clip.get("id"), {}), ("exported_path",))
        for clip in state.social.get("clip_candidates") or []
    ]
    before_export = state.model_copy(
        update={
            "feed": _with(state.feed, saved.feed, _FEED_FACTS),
            "social": {**state.social, "clip_candidates": clips},
        }
    )
    same = history_snapshot_matches(project, head, before_export)
    return EXPORT_FACTS_OPERATION if same else None


def _with(own: dict[str, Any], saved: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    kept = {key: value for key, value in own.items() if key not in keys}
    return {**kept, **{key: saved[key] for key in keys if key in saved}}
