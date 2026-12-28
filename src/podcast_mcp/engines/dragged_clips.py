"""Clips that sit on another lane than the one their recording was made for."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from typing import Any

from podcast_mcp.engines.camera_frame import PAD_SOURCE_PREFIXES
from podcast_mcp.models import Clip, EpisodeProject, Track


def is_primary_track_clip(project: EpisodeProject, track_id: str, clip: Clip) -> bool:
    """Whether ``clip`` reads ``track_id``'s primary recording (``source_id`` None or equivalent)."""
    return None in project.equivalent_source_ids(track_id, clip.source_id)


def mark_emptied_lanes(project: EpisodeProject, touched: Collection[str]) -> None:
    """Say of each lane in ``touched`` whether a clip is left on it.

    A lane without clips plays its whole recording unless it says that it is empty.
    """
    filled = {clip.track_id for clip in project.clips}
    for track in project.tracks:
        if track.id in touched:
            track.timeline_empty = track.id not in filled


def recorded_on(project: EpisodeProject, track: Track, clip: Clip) -> Track:
    """The track whose de-bled recording ``clip`` plays: another one when it was dragged here.

    It is ``track`` when nobody else's is de-bled, or when two tracks share that file, as after a
    split by speaker, because the clip doesn't say whose it was.
    """
    source_id = clip.source_id
    if source_id is None or source_id.startswith(PAD_SOURCE_PREFIXES):
        return track
    others = [t for t in project.tracks if t.id != track.id and t.media is not None]
    if not any(other.debleed for other in others) or is_primary_track_clip(project, track.id, clip):
        return track
    owners = [t for t in others if is_primary_track_clip(project, t.id, clip)]
    return owners[0] if len(owners) == 1 else track


def carried_debleed(
    project: EpisodeProject,
    track: Track,
    clips: Iterable[Clip],
    payload: Callable[[EpisodeProject, Track], Any],
) -> dict[str, Any]:
    """``payload`` of each other track whose de-bled recording plays on ``track``, by track id."""
    if not any(other.debleed for other in project.tracks if other.id != track.id):
        return {}
    by_source = {
        clip.source_id: clip
        for clip in clips
        if clip.source_id is not None and not clip.source_id.startswith(PAD_SOURCE_PREFIXES)
    }
    owners = {
        owner.id: owner for owner in (recorded_on(project, track, c) for c in by_source.values())
    }
    return {
        track_id: payload(project, owner)
        for track_id, owner in sorted(owners.items())
        if track_id != track.id and owner.debleed is not None
    }
