"""Which recordings a lane plays, and where their words are, for the transcript views."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from podcast_mcp.engines.clip_origin import lane_player
from podcast_mcp.engines.main_play import main_line
from podcast_mcp.engines.session_timeline import (
    SessionTimeline,
    SourceSpanMapper,
)
from podcast_mcp.models import EpisodeProject, Transcript
from podcast_mcp.util.timebase import TimelineSec


@dataclass(frozen=True)
class LaneRecording:
    """The recording a combined row's words come from, and the clips that play it.

    On a lane holding one recording, ``placements`` is ``None`` and words map through
    every clip of the track's media. On a lane holding several takes, each take's words
    map only through that take's own clips (the clip ``source_id`` values that name
    it): mapped through the whole lane, a take's source second also lands wherever
    another take plays the same second, and the transcript lights up rows far from the
    playhead.
    """

    track_id: str
    transcript: Transcript | None
    placements: frozenset[str | None] | None = None
    # The clip ``source_id`` values that name this recording, also where words map lane-wide.
    clip_sources: frozenset[str | None] = frozenset()

    @property
    def source_id(self) -> str | None:
        return self.transcript.source_id if self.transcript else None

    @property
    def words_key(self) -> tuple[str, str | None]:
        """Identity of the transcript word list this recording reads."""
        return (self.track_id, self.source_id)

    @property
    def key(self) -> tuple[str, str | None, bool]:
        """Identity for caches: the transcript and whether words map per take."""
        return (self.track_id, self.source_id, self.placements is not None)

    def map_words(
        self, timeline: SessionTimeline, words: Sequence[tuple[float, float]]
    ) -> list[list[tuple[TimelineSec, TimelineSec]]]:
        """Each word's timeline spans. A word that plays again in a copied part, such as a
        teaser, keeps those of the episode's main line, where the words around it play."""
        mapped = self._map_words(timeline, words)
        line = self._main_line(timeline)
        if line is None:
            return mapped
        return [
            main or spans for main, spans in zip(self._map_words(line, words), mapped, strict=True)
        ]

    def span_mappers(
        self, timeline: SessionTimeline
    ) -> tuple[SourceSpanMapper, SourceSpanMapper | None]:
        """A mapper through every clip, and one through the main line where that is not all."""
        line = self._main_line(timeline)
        return self._span_mapper(timeline), self._span_mapper(line) if line else None

    def _main_line(self, timeline: SessionTimeline) -> SessionTimeline | None:
        return main_line(timeline, self.track_id, source_ids=self.clip_sources)

    def _span_mapper(self, timeline: SessionTimeline) -> SourceSpanMapper:
        return timeline.source_span_mapper(self.track_id, source_ids=self.placements)

    def _map_words(
        self, timeline: SessionTimeline, words: Sequence[tuple[float, float]]
    ) -> list[list[tuple[TimelineSec, TimelineSec]]]:
        if self.placements is not None:
            return timeline.map_placements_word_spans(self.track_id, self.placements, words)
        return timeline.map_word_spans(self.track_id, words)


class LaneRecordings:
    def __init__(self, project: EpisodeProject) -> None:
        self._project = project
        self._lanes: dict[str, list[LaneRecording]] = {}
        self._by_row_key: dict[tuple[str, Any], LaneRecording] = {}
        self._clip_plays_lane = lane_player(project)
        self._played: dict[str, tuple[str | None, ...]] = {}

    def _source_ids(self, track_id: str) -> tuple[str | None, ...]:
        """The ``source_id`` spellings of the clips that play the lane's recordings."""
        if track_id not in self._played:
            self._played[track_id] = tuple(
                dict.fromkeys(
                    clip.source_id
                    for clip in self._project.clips
                    if self._clip_plays_lane(clip, track_id)
                )
            )
        return self._played[track_id]

    def lane(self, track_id: str) -> list[LaneRecording]:
        cached = self._lanes.get(track_id)
        if cached is None:
            # One recording can sit under several clip source_id spellings, and a clip
            # moved to another lane still plays this lane's recording, so group the
            # clips that play it by the transcript they resolve to.
            placements: dict[int, tuple[Transcript, set[str | None]]] = {}
            for source_id in self._source_ids(track_id):
                transcript = self._project.transcript_for_source(track_id, source_id)
                if transcript is not None:
                    placements.setdefault(id(transcript), (transcript, set()))[1].add(source_id)
            if len(placements) > 1:
                cached = [
                    LaneRecording(track_id, transcript, frozenset(named), frozenset(named))
                    for transcript, named in placements.values()
                ]
            else:
                transcript = self._project.transcript_for_track(track_id)
                _, named = placements.get(id(transcript), (transcript, set()))
                cached = [LaneRecording(track_id, transcript, clip_sources=frozenset(named))]
            self._lanes[track_id] = cached
        return cached

    def primary(self, track_id: str) -> LaneRecording:
        return self.lane(track_id)[0]

    def for_row(self, row: Mapping[str, Any]) -> LaneRecording:
        track_id = str(row.get("track_id", ""))
        source_id = row.get("source_id")
        cache_key = (track_id, source_id)
        cached = self._by_row_key.get(cache_key)
        if cached is not None:
            return cached
        transcript = self._project.transcript_for_source(track_id, source_id)
        lane = self.lane(track_id)
        if len(lane) == 1 and lane[0].transcript is transcript:
            rec = lane[0]
        elif (
            transcript is not None
            and transcript.source_id is None
            and not self._source_ids(track_id)
        ):
            rec = LaneRecording(track_id, transcript)
        else:
            placements = frozenset(
                played
                for played in self._source_ids(track_id)
                if transcript is not None
                and self._project.transcript_for_source(track_id, played) is transcript
            )
            rec = LaneRecording(track_id, transcript, placements, placements)
        self._by_row_key[cache_key] = rec
        return rec

    def for_source(self, track_id: str, source_id: str | None) -> LaneRecording:
        return self.for_row({"track_id": track_id, "source_id": source_id})
