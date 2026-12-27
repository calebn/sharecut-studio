"""A volume curve that isn't saved yet, taken through edits of the show as a saved one is."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from podcast_mcp.edits.envelope_ripple import cut_levels, move_levels, open_levels
from podcast_mcp.edits.envelopes import volume_envelope_baseline
from podcast_mcp.edits.timeline_moves import CutOut, Moved, Opened, TimelineMove, time_after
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


def without_restored(
    moves: Sequence[TimelineMove], times: Sequence[float]
) -> tuple[TimelineMove, ...] | None:
    """*moves* without the cuts that were restored right after, since their sound is back.

    None when a cut that took one of *times* out was restored after other edits.
    """
    left: list[TimelineMove] = []
    cuts: list[_Closed] = []
    before: list[tuple[Sequence[float], list[_Closed]]] = []  # each of *left*
    for move in moves:
        back = _reopened(cuts, move)
        last = left[-1] if left else None
        if back is not None and back is cuts[-1] and _only_cut(last):
            left.pop()
            times, cuts = before.pop()
            continue
        if back is not None and back.took_points:
            return None
        before.append((times, cuts))
        cuts = [replace(c, at=time_after(c.at, [move])) for c in cuts]
        if isinstance(move, CutOut):
            cuts += [
                _Closed(time_after(a, [move]), b - a, any(a < at < b for at in times))
                for a, b in move.spans
            ]
        times = [time_after(at, [move]) for at in times]
        left.append(move)
    return tuple(left)


def _reopened(cuts: Sequence[_Closed], move: TimelineMove) -> _Closed | None:
    if not isinstance(move, Opened):
        return None
    return next(
        (c for c in reversed(cuts) if _is(c.at, move.at) and _is(c.length, move.duration)), None
    )


def _only_cut(move: TimelineMove | None) -> bool:
    return isinstance(move, CutOut) and len(move.spans) == 1


@dataclass(frozen=True)
class _Closed:
    """A cut on the way: where it was closed, how long it was, and whether points were in it."""

    at: float
    length: float
    took_points: bool


def _is(one: float, other: float) -> bool:
    return abs(one - other) <= _EPS
