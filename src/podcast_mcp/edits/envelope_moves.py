"""A volume curve that isn't saved yet, taken through edits of the show as a saved one is."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from podcast_mcp.edits.envelope_ripple import cut_levels, move_levels, open_levels
from podcast_mcp.edits.envelopes import volume_envelope_baseline
from podcast_mcp.edits.timeline_moves import CutOut, Moved, Opened, TimelineMove
from podcast_mcp.models import AutomationEnvelope, AutomationPoint, EpisodeProject

_EPS = 1e-9


def curve_after(
    project: EpisodeProject,
    track_id: str,
    points: Sequence[Mapping[str, Any]],
    moves: Sequence[TimelineMove],
) -> list[dict[str, Any]] | None:
    """The volume *points* of a track after *moves*; None when something took their place."""
    curve = AutomationEnvelope(
        track_id=track_id,
        parameter="volume",
        points=[AutomationPoint(id=p["id"], time=p["time"], value=p["value"]) for p in points],
    )
    scratch = project.model_copy(
        update={
            "mix": project.mix.model_copy(update={"automation_envelopes": [curve]}),
            "editorial": project.editorial.model_copy(update={"edit_decisions": []}),
        }
    )
    for move in moves:
        if isinstance(move, CutOut):
            cut_levels(scratch, move.spans, [track_id])
        elif isinstance(move, Moved):
            move_levels(scratch, move.start, move.end, move.insert_at, [track_id])
        elif isinstance(move, Opened) and move.duration > 0:
            open_levels(scratch, move.at, move.duration, [track_id])
        elif isinstance(move, Opened):
            cut_levels(scratch, [(move.at + move.duration, move.at)], [track_id])
        else:
            (env,) = scratch.mix.automation_envelopes
            if any(move.start + _EPS < p.time < move.end - _EPS for p in env.points):
                return None
            cut_levels(scratch, [(move.start, move.end)], [track_id])
            open_levels(scratch, move.start, move.new_length, [track_id])
    return volume_envelope_baseline(scratch, track_id)
