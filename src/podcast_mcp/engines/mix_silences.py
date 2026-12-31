"""Which words the mix leaves silent: on a muted track, in a full mute, or ignored."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass

from podcast_mcp.engines.session_timeline import SessionTimeline, source_span_on_timeline
from podcast_mcp.engines.split_lanes import silent_spans, split_for_track
from podcast_mcp.models import Clip
from podcast_mcp.models.transcript import TranscriptWord
from podcast_mcp.util.intervals import (
    intersect_intervals,
    merge_intervals,
    subtract_intervals,
)


@dataclass(frozen=True, slots=True)
class HeardWord:
    word: TranscriptWord
    start: float
    end: float


class MixSilences:
    """Which words the mix leaves silent, with each track looked at once."""

    def __init__(self, timeline: SessionTimeline) -> None:
        self._timeline = timeline
        self._tracks: dict[str, _Silence] = {}

    def covers(self, track_id: str, word: HeardWord) -> bool:
        return word.word.ignored or self._track(track_id).covers(word)

    def any_between(self, track_id: str, start: float, end: float) -> bool:
        """Whether a mute reaches into these seconds, so the words there need a look one by one."""
        return self._track(track_id).any_between(start, end)

    def _track(self, track_id: str) -> _Silence:
        if track_id not in self._tracks:
            self._tracks[track_id] = _Silence(self._timeline, track_id)
        return self._tracks[track_id]


class _Silence:
    """When the mix plays nothing of a lane's recordings although they are on the timeline.

    Words said over each other can play on a lane of their own, which a speaker split made.
    """

    def __init__(self, timeline: SessionTimeline, track_id: str) -> None:
        project = timeline.project
        muted_tracks = {track.id for track in project.tracks if track.muted}
        clips = timeline.lane_clips(track_id)
        self._always = not clips and track_id in muted_tracks
        split = split_for_track(project, track_id)
        if split is None and not any(
            clip.track_id in muted_tracks or clip.mute_regions for clip in clips
        ):
            self._silent = _EMPTY_SPANS
            self._played = _EMPTY_SPANS
            return
        muted, audible = _muted_and_audible(timeline, track_id, muted_tracks, clips)
        if split is not None and split.crosstalk_lane not in (None, track_id):
            audible += _muted_and_audible(timeline, split.crosstalk_lane, muted_tracks)[1]
        self._silent = _Spans(subtract_intervals(merge_intervals(muted), audible))
        self._played = _Spans(merge_intervals(muted + audible))

    def any_between(self, start: float, end: float) -> bool:
        return self._always or self._silent.any_between(start, end)

    def covers(self, word: HeardWord) -> bool:
        """Whether most of *word* is silent. A gap put in its middle is no part of it."""
        if self._always or not self._silent._starts:
            return self._always
        silent = self._silent.within(word)
        if silent == 0:
            return False
        return silent * 2 > self._played.within(word)


def _muted_and_audible(
    timeline: SessionTimeline,
    track_id: str,
    muted_tracks: set[str],
    clips: Sequence[Clip] | None = None,
) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    muted: list[tuple[float, float]] = []
    audible: list[tuple[float, float]] = []
    for clip in timeline.lane_clips(track_id) if clips is None else clips:
        played = source_span_on_timeline(clip, clip.source_start, clip.source_end)
        mutes = (
            played
            if clip.track_id in muted_tracks
            else [
                span
                for start, end in silent_spans(clip)
                for span in source_span_on_timeline(clip, start, end)
            ]
        )
        # A mute can reach past the clip, into what the next one plays.
        muted.extend(intersect_intervals(played, mutes))
        audible.extend(subtract_intervals(played, mutes))
    return muted, audible


class _Spans:
    def __init__(self, spans: list[tuple[float, float]]) -> None:
        self._starts = tuple(start for start, _ in spans)
        self._ends = tuple(end for _, end in spans)

    def any_between(self, start: float, end: float) -> bool:
        i = bisect_right(self._ends, start)
        return i < len(self._starts) and self._starts[i] < end

    def within(self, word: HeardWord) -> float:
        """The seconds of *word* that these spans cover."""
        if word.end <= word.start:
            return 0.0
        starts = self._starts
        ends = self._ends
        i = bisect_right(ends, word.start)
        n = len(starts)
        total = 0.0
        while i < n and starts[i] < word.end:
            total += min(word.end, ends[i]) - max(word.start, starts[i])
            i += 1
        return total


_EMPTY_SPANS = _Spans([])
