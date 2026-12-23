"""Where a recording plays, clip by clip, for the reading copy of the transcript."""

from __future__ import annotations

from collections.abc import Iterator

from podcast_mcp.engines.session_timeline import SessionTimeline, clip_plays_lane
from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.util.intervals import HalfOpenIntervalIndex

# Wider than the 1 ms a zero-length word is mapped by, before or after its start.
_REACH_SEC = 0.01

_Placements = tuple[tuple[Clip, ...], HalfOpenIntervalIndex, bool]


class ReadablePlacements:
    """Each clip that plays a recording near some source seconds, with a timeline of it alone.

    A long episode has thousands of clips and thousands of runs of words, so the clips of each
    recording are looked up once and a run reads only those it can touch.
    """

    def __init__(self, project: EpisodeProject) -> None:
        self._project = project
        self._recordings: dict[tuple[str, str | None], _Placements] = {}
        self._alone: dict[int, SessionTimeline] = {}

    def near(
        self, track_id: str, source_id: str | None, start: float, end: float
    ) -> Iterator[tuple[Clip | None, SessionTimeline]]:
        """The clips under ``[start, end]`` in project order, or ``None`` for an unclipped lane."""
        key = (track_id, source_id)
        found = self._recordings.get(key)
        if found is None:
            found = self._recordings[key] = self._placements(track_id, source_id)
        clips, extents, unclipped = found
        if unclipped:
            yield None, SessionTimeline(self._project)
        for ordinal in sorted(extents.overlapping_ordinals(start - _REACH_SEC, end + _REACH_SEC)):
            yield clips[ordinal], self._timeline_of(clips[ordinal])

    def _placements(self, track_id: str, source_id: str | None) -> _Placements:
        project = self._project
        lane = [clip for clip in project.clips if clip_plays_lane(project, clip, track_id)]
        source_ids = project.equivalent_source_ids(track_id, source_id)
        clips = tuple(clip for clip in lane if clip.source_id in source_ids)
        extents = HalfOpenIntervalIndex.build((c.source_start, c.source_end) for c in clips)
        return clips, extents, not lane and None in source_ids

    def _timeline_of(self, clip: Clip) -> SessionTimeline:
        timeline = self._alone.get(id(clip))
        if timeline is None:
            alone = self._project.timeline.model_copy(update={"clips": [clip]})
            timeline = SessionTimeline(self._project.model_copy(update={"timeline": alone}))
            self._alone[id(clip)] = timeline
        return timeline
