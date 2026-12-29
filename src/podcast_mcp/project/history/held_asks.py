"""Whether a command that waits for the host can be done at all.

An assistant that names a phrase nobody says, or a track that isn't there, hears so at once and
can ask for the right one. The host would only find it at the click on Approve.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.edits.part_times import (
    check_gap_time,
    check_starts_in_the_show,
    part_of_the_show,
)
from podcast_mcp.edits.timeline_ops import phrase_on_timeline
from podcast_mcp.engines.track_ids import slug_track_id
from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.history.held_words import PHRASES
from podcast_mcp.util.tracks import unknown_track


def _coming_tracks(project: EpisodeProject) -> set[str]:
    """Ids of the tracks that a waiting suggestion adds."""
    asked = (e.command_proposal for e in project.edit_decisions if not e.applied)
    return {
        slug_track_id(str(held.payload["track_id"]))
        for held in asked
        if held is not None and held.command_type == "AddTrack" and held.payload.get("track_id")
    }


def _overlay_starts_in_the_show(project: EpisodeProject, payload: Mapping[str, Any]) -> None:
    start, end = payload["start"], payload.get("end")
    overlays = project.timeline.program.overlays
    row = next((o for o in overlays if o.id == payload.get("overlay_id")), None)
    if row is not None:
        if start == row.start:
            return
        end = start + row.end - row.start if end is None else end
    if project.clips and end is not None:
        check_starts_in_the_show(project, start, end)


def require_possible(project: EpisodeProject, kind: str, payload: Mapping[str, Any]) -> None:
    for query, at in PHRASES.get(kind, ()):
        label = query.removesuffix("_query").replace("query", "transcript")
        phrase_on_timeline(project, payload[query], label=label, at=payload.get(at))
    if kind != "AddTrack":
        asked = [payload.get("track_id"), *(payload.get("track_ids") or ())]
        named = {str(track_id) for track_id in asked if track_id is not None}
        for track_id in sorted(named - {t.id for t in project.tracks} - _coming_tracks(project)):
            raise unknown_track(track_id, project)
    if kind == "CutRange":
        check_starts_in_the_show(project, payload["start"], payload["end"])
    elif kind in ("DuplicateSegment", "MoveSegment"):
        part_of_the_show(
            project, payload["source_start"], payload["source_end"], payload["insert_at"]
        )
    elif kind.endswith("Overlay") and payload.get("start") is not None:
        _overlay_starts_in_the_show(project, payload)
    elif kind == "InsertGap":
        check_gap_time(project, payload["at_time"])
