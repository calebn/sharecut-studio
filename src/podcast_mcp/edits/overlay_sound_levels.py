"""The volume curves of the tracks for b-roll sound (#6045).

A cut ripples the curves of the tracks it names (``edits/envelope_ripple.py``), and those for
b-roll sound are not among them. They go where the picture goes, so ``edits/program_remap.py``
takes them along with every move of the timeline. What a cut took out of them is kept with it, so
that Restore puts it back as it does on any other track.
"""

from __future__ import annotations

from podcast_mcp.edits.envelope_ripple import cut_levels, move_levels, open_levels
from podcast_mcp.edits.overlay_sound_clips import EPS, cut_away, with_sound
from podcast_mcp.edits.overlay_sound_track import is_sound_track
from podcast_mcp.edits.timeline_moves import CutOut, Moved, Opened, TimelineMove
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.models import EpisodeProject


def sound_lanes(project: EpisodeProject) -> list[str]:
    """The tracks for b-roll sound whose curve moves with the picture.

    One that only has someone's own sound left stays as it is, and so does its curve.
    """
    lanes = [track.id for track in project.tracks if is_sound_track(track)]
    if not lanes or with_sound(project) or cut_away(project):
        return lanes
    return [lane for lane in lanes if not clips_for_track(project, lane)]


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


__all__ = ["sound_lanes", "sound_levels_follow"]
