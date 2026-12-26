"""Which recording a track plays over a timeline range, and where in it."""

from __future__ import annotations

from typing import NamedTuple

from podcast_mcp.engines.main_play import is_room_tone
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.timebase import SourceSec, TimelineSec

_MAX_CLOCK_SCALE = 1.05  # timeline seconds per source second, clock drift included


class PlayedRange(NamedTuple):
    start: SourceSec
    end: SourceSec
    source_id: str | None
    """None for the track's own file, under whatever name its clips use."""
    source_ids: frozenset[str | None] | None
    """Every name of the recording; None on a track without clips there."""

    def moved(
        self, timeline: SessionTimeline, track_id: str, asked: float, chosen: float, source: float
    ) -> float:
        """Where the edge ``asked``, at ``source``, goes when the cut takes ``chosen`` instead.

        It stays when the chosen second only plays somewhere else.
        """
        at = timeline.source_to_timeline_clamped(
            track_id, SourceSec(chosen), near=TimelineSec(asked), source_ids=self.source_ids
        )
        reach = abs(chosen - source) * _MAX_CLOCK_SCALE + 1e-3
        return at if abs(at - asked) <= reach else asked


def played_range(
    project: EpisodeProject, timeline: SessionTimeline, track_id: str, start: float, end: float
) -> PlayedRange | None:
    """The seconds of the one recording that *track_id* plays from *start* to *end*.

    None when the range starts or ends in silence, or runs from one recording into another:
    each counts its own seconds.
    """
    names = {
        clip.source_id
        for clip in timeline.clips_near(start, end)
        if clip.track_id == track_id
        and min(end, clip.timeline_end) > max(start, clip.timeline_start) + 1e-6
        and not is_room_tone(project, clip)
    }
    source_id = next(iter(names), None)
    ids = timeline.equivalent_source_ids(track_id, source_id) if names else None
    if ids is not None and not names <= ids:
        return None
    first = timeline.timeline_to_source(track_id, TimelineSec(start), source_ids=ids)
    last = timeline.timeline_to_source(track_id, TimelineSec(end), source_ids=ids)
    if first is None or last is None or last <= first:
        return None
    track = project.track_by_id(track_id)
    source = project.source_by_id(source_id) if source_id is not None else None
    if source is None or (track and track.media and track.media.path == source.path):
        source_id = None
    return PlayedRange(first, last, source_id, ids)
