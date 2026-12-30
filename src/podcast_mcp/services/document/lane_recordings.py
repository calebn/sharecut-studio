"""Which recordings a lane plays, and where their words are, for the transcript views."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from podcast_mcp.engines.clip_origin import lane_player
from podcast_mcp.engines.heard_audio import Span, heard_pieces, merge_spans
from podcast_mcp.engines.main_play import main_line
from podcast_mcp.engines.session_timeline import (
    ZERO_LENGTH_WORD_PAD_SEC,
    SessionTimeline,
    SourceSpanMapper,
)
from podcast_mcp.models import Clip, EpisodeProject, Transcript, TranscriptWord
from podcast_mcp.util.timebase import TimelineSec


@dataclass(frozen=True, slots=True)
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
        transcript = self.transcript
        return (self.track_id, None if transcript is None else transcript.source_id)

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

    def span_clock_key(self, timeline: SessionTimeline) -> tuple[Any, ...]:
        """Hashable key for the clip-mapping spans :meth:`span_mappers` reads."""
        played = timeline.clock_spans(self.track_id, self.placements)
        line = self._main_line(timeline)
        main = None if line is None else line.clock_spans(self.track_id, self.placements)
        return (
            None if played is None else tuple(played),
            line is not None,
            None if main is None else tuple(main),
        )

    def clock_spans(
        self, timeline: SessionTimeline
    ) -> tuple[list[tuple[float, float, float, float]] | None, ...]:
        """``(played, main)``: the numbers :meth:`map_words` maps through. ``main`` is None
        where no separate main line exists, and when the main line is the identity both are
        None."""
        played = timeline.clock_spans(self.track_id, self.placements)
        line = self._main_line(timeline)
        if line is None:
            return played, None
        main = line.clock_spans(self.track_id, self.placements)
        identity_main_wins = main is None
        return (None, None) if identity_main_wins else (played, main)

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
        self._pieces: list[tuple[Clip, Span]] | None = None
        self._heard: dict[
            tuple[str, frozenset[str | None] | None],
            tuple[tuple[float, ...], tuple[float, ...]] | None,
        ] = {}
        self._heard_by_id: dict[
            int,
            tuple[LaneRecording, tuple[tuple[float, ...], tuple[float, ...]] | None],
        ] = {}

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
        raw_track = row.get("track_id")
        track_id = (
            raw_track if type(raw_track) is str else ("" if raw_track is None else str(raw_track))
        )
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

    def _heard_spans(
        self, track_id: str, placements: frozenset[str | None] | None
    ) -> tuple[tuple[float, ...], tuple[float, ...]] | None:
        if not self._source_ids(track_id):
            track = self._project.track_by_id(track_id)
            if track is not None and (track.muted or track.timeline_empty):
                return (), ()
            return None
        if self._pieces is None:
            self._pieces = list(heard_pieces(self._project))
        spans = merge_spans(
            span
            for clip, span in self._pieces
            if self._clip_plays_lane(clip, track_id)
            and (placements is None or clip.source_id in placements)
        )
        if not spans:
            return (), ()
        starts: list[float] = []
        ends: list[float] = []
        for a, b in spans:
            starts.append(a)
            ends.append(b)
        return tuple(starts), tuple(ends)

    def heard_spans(
        self, recording: LaneRecording
    ) -> tuple[tuple[float, ...], tuple[float, ...]] | None:
        return self._spans_of(recording)

    def unheard(
        self, recording: LaneRecording, words: Sequence[TranscriptWord], indices: Sequence[int]
    ) -> list[int]:
        """The *indices* of *words* the timeline does not play (:meth:`hears`, one row at once)."""
        if not indices:
            return []
        found = self._spans_of(recording)
        if found is None:
            return []
        starts, ends = found
        n = len(starts)
        if n:
            min_start = math.inf
            max_end = -math.inf
            for index in indices:
                w = words[index]
                ws = w.start if type(w.start) is float else float(w.start)
                we = w.end if type(w.end) is float else float(w.end)
                if ws < min_start:
                    min_start = ws
                pe = we if we > ws else ws + ZERO_LENGTH_WORD_PAD_SEC
                if pe > max_end:
                    max_end = pe
            at = bisect_right(ends, min_start)
            if at < n and starts[at] <= min_start and max_end <= ends[at]:
                return []
        out: list[int] = []
        for index in indices:
            low, high = words[index].start, words[index].end
            at = bisect_right(ends, low)
            inside_one_span = at < n and starts[at] <= low < high <= ends[at]
            if not inside_one_span and not self.hears_in_spans(starts, ends, low, high):
                out.append(index)
        return out

    def _spans_of(
        self, recording: LaneRecording
    ) -> tuple[tuple[float, ...], tuple[float, ...]] | None:
        entry = self._heard_by_id.get(id(recording))
        if entry is not None and entry[0] is recording:
            return entry[1]
        key = (recording.track_id, recording.placements)
        if key in self._heard:
            found = self._heard[key]
        else:
            found = self._heard_spans(*key)
            self._heard[key] = found
        self._heard_by_id[id(recording)] = (recording, found)
        return found

    @staticmethod
    def hears_in_spans(
        starts: tuple[float, ...],
        ends: tuple[float, ...],
        start: float,
        end: float,
        *,
        whole: bool = False,
    ) -> bool:
        low = start if type(start) is float else float(start)
        raw_end = end if type(end) is float else float(end)
        high = raw_end if raw_end > low else low + ZERO_LENGTH_WORD_PAD_SEC
        n = len(starts)
        i = bisect_right(ends, low)
        if i >= n or starts[i] >= high:
            return whole and high - low <= 1e-6
        if starts[i] <= low and ends[i] >= high:
            return True
        covered = 0.0
        while i < n and starts[i] < high:
            a = starts[i]
            b = ends[i]
            covered += (high if b > high else b) - (low if a < low else a)
            i += 1
        if whole:
            return covered >= high - low - 1e-6
        return covered * 2.0 > high - low

    def hears(
        self, recording: LaneRecording, start: float, end: float, *, whole: bool = False
    ) -> bool:
        found = self._spans_of(recording)
        if found is None:
            return True
        return self.hears_in_spans(found[0], found[1], start, end, whole=whole)

    def heard_only(self) -> EpisodeProject:
        kept = []
        for transcript in self._project.transcripts:
            recording = self.for_source(transcript.track_id, transcript.source_id)
            words = [w for w in transcript.words if self.hears(recording, w.start, w.end)]
            kept.append(transcript.model_copy(update={"words": words, "archived_words": []}))
        section = self._project.transcript_data.model_copy(update={"per_track": kept})
        return self._project.model_copy(update={"transcript_data": section})

    def mark_unheard(self, rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for row in rows:
            row = dict(row)
            unsure = row.get("unsure_words")
            if unsure:
                row["unsure_words"] = [self._marked(entry) for entry in unsure]
            out.append(row)
        return out

    def _marked(self, entry: Mapping[str, Any]) -> Mapping[str, Any]:
        track_id, source_id = entry["track_id"], entry["source_id"]
        transcript = self._project.transcript_for_source(track_id, source_id)
        if transcript is None:
            return entry
        word = transcript.words[entry["word_index"]]
        if self.hears(self.for_source(track_id, source_id), word.start, word.end):
            return entry
        return {**entry, "unheard": True}
