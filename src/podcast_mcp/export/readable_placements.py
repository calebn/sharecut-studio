"""Where a recording plays, clip by clip, for the reading copy of the transcript."""

from __future__ import annotations

from collections.abc import Iterator
from itertools import pairwise

from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import Clip
from podcast_mcp.util.intervals import HalfOpenIntervalIndex

# Wider than the 1 ms a zero-length word is mapped by, before or after its start.
_REACH_SEC = 0.01

_Placements = tuple[tuple[Clip, ...], HalfOpenIntervalIndex, bool]


class ReadablePlacements:
    """Each clip that plays a recording near some source seconds.

    A long episode has thousands of clips and thousands of runs of words, so the clips of each
    recording are looked up once and a run reads only those it can touch.
    """

    def __init__(self, timeline: SessionTimeline) -> None:
        self.timeline = timeline
        self._recordings: dict[tuple[str, str | None], _Placements] = {}

    def near(
        self, track_id: str, source_id: str | None, start: float, end: float
    ) -> Iterator[Clip | None]:
        """The clips under ``[start, end]`` in project order, or ``None`` for an unclipped lane."""
        key = (track_id, source_id)
        found = self._recordings.get(key)
        if found is None:
            found = self._recordings[key] = self._placements(track_id, source_id)
        clips, extents, unclipped = found
        if unclipped:
            yield None
        ordinals = extents.overlapping_ordinals(start - _REACH_SEC, end + _REACH_SEC)
        for ordinal in ordinals if len(ordinals) < 2 else sorted(ordinals):
            yield clips[ordinal]

    def _placements(self, track_id: str, source_id: str | None) -> _Placements:
        lane = self.timeline.lane_clips(track_id)
        source_ids = self.timeline.equivalent_source_ids(track_id, source_id)
        clips = tuple(clip for clip in lane if clip.source_id in source_ids)
        extents = HalfOpenIntervalIndex.build((c.source_start, c.source_end) for c in clips)
        return clips, extents, not lane and None in source_ids


def inserted_gap_starts(clip: Clip | None) -> list[float]:
    """Where *clip* goes on after a pause that was put in it."""
    if clip is None:
        return []
    pieces = clip.virtual_pieces()
    return [
        start
        for (a, b, previous_start), (_, _, start) in pairwise(pieces)
        if start > previous_start + b - a + (b - a) * (clip.time_scale - 1.0) + 1e-6
    ]
