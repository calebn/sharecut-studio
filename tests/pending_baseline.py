from __future__ import annotations

from typing import Any

from podcast_mcp.models import EpisodeProject


def pending_baseline(project: EpisodeProject, edit_id: str) -> dict[str, Any]:
    edit = next(e for e in project.edit_decisions if e.id == edit_id)
    return {
        "track_id": edit.track_id,
        "type": edit.type.value,
        "timebase": edit.timebase or "source",
        "start": edit.start,
        "end": edit.end,
    }
