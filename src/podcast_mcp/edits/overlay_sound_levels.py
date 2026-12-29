"""The volume curves of the tracks for b-roll sound (#6045).

A cut ripples the curves of the tracks it names (``edits/envelope_ripple.py``), and those for
b-roll sound are not among them. They go where the picture goes, so ``edits/program_remap.py``
takes them along with every move of the timeline. What a cut took out of them is kept with it, so
that Restore puts it back as it does on any other track.
"""

from __future__ import annotations

from collections.abc import Collection

from typing_extensions import TypedDict

from podcast_mcp.edits.envelope_ripple import capture_levels, cut_levels, move_levels, open_levels
from podcast_mcp.edits.overlay_sound_clips import EPS, cut_away, with_sound
from podcast_mcp.edits.overlay_sound_track import is_sound_track
from podcast_mcp.edits.timeline_moves import CutOut, Moved, Opened, TimelineMove
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.models import EpisodeProject, ReinsertClips
from podcast_mcp.models.editorial import SeamLevels


def sound_lanes(project: EpisodeProject) -> list[str]:
    """The tracks for b-roll sound whose curve moves with the picture.

    One that only has someone's own sound left stays as it is, and so does its curve.
    """
    lanes = [track.id for track in project.tracks if is_sound_track(track)]
    if not lanes or with_sound(project) or cut_away(project):
        return lanes
    return [lane for lane in lanes if not clips_for_track(project, lane)]


class CurvesHeld(TypedDict):
    """What a cut keeps of the volume curves for Restore (:class:`ReinsertClips`)."""

    levels: list[SeamLevels]
    still_curves: list[str]


def curves_held(
    project: EpisodeProject, start: float, end: float, track_ids: Collection[str]
) -> CurvesHeld:
    """What a cut of ``[start, end)`` on *track_ids* takes from the curves, and which it leaves."""
    moved = {*sound_lanes(project), *track_ids}
    return {
        "levels": capture_levels(project, start, end, moved),
        "still_curves": [t.id for t in project.tracks if is_sound_track(t) and t.id not in moved],
    }


def curves_to_open(project: EpisodeProject, inverse: ReinsertClips) -> set[str]:
    """The tracks for b-roll sound whose curve Restore of a cut opens again.

    That is what the cut moved, also once only someone's own sound is left there. A track whose
    curve it left, or that has b-roll only since, goes by what it is now.
    """
    moved = {row.track_id for row in inverse.levels or ()}
    then = {t.id for t in project.tracks if is_sound_track(t) and t.id in moved}
    return then | {lane for lane in sound_lanes(project) if lane not in inverse.still_curves}


def sound_levels_follow(project: EpisodeProject, move: TimelineMove) -> None:
    """Take the volume curves of the tracks for b-roll sound along (mutates *project*).

    Call it before the b-roll itself moves. An edit that names a track moves its curve itself.
    """
    named = move.track_ids or () if isinstance(move, CutOut | Opened) else ()
    lanes = [lane for lane in sound_lanes(project) if lane not in named]
    if not lanes:
        return
    if isinstance(move, CutOut):
        cut_levels(project, move.spans, lanes)
    elif isinstance(move, Opened):
        if move.duration > 0:
            open_levels(project, move.at, move.duration, lanes)
        else:
            cut_levels(project, [(move.at + move.duration, move.at)], lanes)
    elif isinstance(move, Moved):
        move_levels(project, move.start, move.end, move.insert_at, lanes)
    else:
        grown = move.new_length - (move.end - move.start)
        if grown > EPS:
            open_levels(project, move.end, grown, lanes)
        elif grown < -EPS:
            cut_levels(project, [(move.end + grown, move.end)], lanes)


__all__ = ["curves_held", "curves_to_open", "sound_levels_follow"]
