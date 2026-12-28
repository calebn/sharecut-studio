"""Clips that sit on another lane than the one their recording was made for."""

from __future__ import annotations

from collections.abc import Collection

from podcast_mcp.models import EpisodeProject


def mark_emptied_lanes(project: EpisodeProject, touched: Collection[str]) -> None:
    """Say of each lane in ``touched`` whether a clip is left on it.

    A lane without clips plays its whole recording unless it says that it is empty.
    """
    filled = {clip.track_id for clip in project.clips}
    for track in project.tracks:
        if track.id in touched:
            track.timeline_empty = track.id not in filled
