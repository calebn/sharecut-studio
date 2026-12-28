"""Clip moves that were made on an earlier step of History, as moves of the show as it is now."""

from __future__ import annotations

import math
from typing import Any

from podcast_mcp.edits.ripple import ripple_track_ids
from podcast_mcp.edits.timeline_moves import starts_after
from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.history.moves import moves_between


def moves_read_at(
    project: EpisodeProject, clips: list[dict[str, Any]], times_head_id: str | None
) -> list[dict[str, Any]]:
    """*clips* with each start where the edits made since *times_head_id* took that time.

    A clip dragged while someone else cuts, or sent late from the offline queue, stays in step
    with what it was dropped against. Clips on tracks that stay put when the speech is cut,
    such as music under it, stay where they were put. When History no
    longer knows the step, the starts are taken as they are.
    """
    if times_head_id is None:
        return clips
    rippled = ripple_track_ids(project)
    since = moves_between(project.history, times_head_id, project.history.head_id())
    along = [i for i, clip in enumerate(clips) if clip.get("track_id") in rippled]
    starts = [clips[i].get("timeline_start", math.nan) for i in along]
    if not since or not all(isinstance(at, (int, float)) and 0 <= at < math.inf for at in starts):
        return clips
    now = dict(zip(along, starts_after(starts, since), strict=True))
    return [
        {**clip, "timeline_start": now[i]} if i in now else clip for i, clip in enumerate(clips)
    ]
