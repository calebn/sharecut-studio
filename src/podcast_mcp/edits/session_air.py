"""A session's rooms and sounds, read once and asked for in session time (#1055).

A session ripple removes the same window of session time from every dialogue track, so
whether a window holds air is a question about every track at that time, the trim's own
included. Each track's lane puts its recordings on the session clock wherever ingest,
alignment or an earlier edit left them (``Placement``): holes, joins, offsets, replayed
stretches and clips from extra source recordings. A track is read through its own
placements and no other: a peer's sound is never mapped through the trim track's lane.

What a recording's levels say does not depend on who asks. Its room is read once, from the
frames where nobody in the session is speaking (``edits/room_model.py``); its speech level
from the frames inside its own transcript words; its sounds over the whole recording, in
two bands (the speech band, and a low band for the tonal tails and beats it cannot see).
:meth:`SessionAir.sounds_in` then lays the sounds of every placement under a window on the
session clock.
"""

from __future__ import annotations

import logging
import math
import threading
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterator, Mapping
from functools import cached_property, partial
from itertools import accumulate
from pathlib import Path

import numpy as np

from podcast_mcp.edits.audio_cache import BandLevels, TrackAudioCache, composited_window_reader
from podcast_mcp.edits.inaudible_cuts import CutWordIndex
from podcast_mcp.edits.room_model import (
    BREATH_BELOW_SPEECH_DB,
    SMOOTH_SEC,
    Sound,
    find_sounds,
    is_one_sound,
    least_spread,
    local_spread,
    merge_sounds,
    read_recording_room,
    read_unwatched_room,
    smoothed,
)
from podcast_mcp.edits.session_air_index import LaneGroups, SpanIndexes, placed_spans
from podcast_mcp.edits.session_air_types import GeometricPause as GeometricPause
from podcast_mcp.edits.session_air_types import MeasuredPause as MeasuredPause
from podcast_mcp.edits.session_air_types import PauseActivity as PauseActivity
from podcast_mcp.edits.session_air_types import PauseAirSkip as PauseAirSkip
from podcast_mcp.edits.session_air_types import SessionSound as SessionSound
from podcast_mcp.edits.session_air_types import _Reading
from podcast_mcp.edits.session_corridor import CollarVerdict, OriginalCorridor, archived_spans
from podcast_mcp.edits.session_speaking import Speaking, frames_in
from podcast_mcp.edits.sound_window import (
    WINDOW_PAD_SEC,
    BandStats,
    DenseLevels,
    sounds_near,
    window_around,
)
from podcast_mcp.edits.split_words import split_word_spans
from podcast_mcp.edits.word_neighbours import WordNeighbours
from podcast_mcp.edits.word_onset import VoiceEdges, settled_voice_edges
from podcast_mcp.engines.align import load_mono_window
from podcast_mcp.engines.gate_fill import current_gate_fill_path
from podcast_mcp.engines.lane_window import (
    CLOCK_EPS_SEC,
    Placement,
    carried_placements,
    lane_placements,
    primary_media,
)
from podcast_mcp.engines.level_profile import LEVEL_FRAME_SEC, speech_level_db
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject, Track, Transcript
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dsp import (
    DIGITAL_SILENCE_DB,
    LOW_BAND,
    SPEECH_BAND,
    BandShape,
    frame_band_filtered_db,
)
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.tracks import dialogue_track_ids

log = logging.getLogger(__name__)

# Words are padded by this much when the frames where nobody speaks are picked out: an
# ASR word ends a little before its voice does.
WORD_PAD_SEC = 0.05
_BANDS: tuple[BandShape, ...] = (SPEECH_BAND, LOW_BAND)


class _Recording:
    """One media file played by one track's lane."""

    def __init__(
        self,
        air: SessionAir,
        track_id: str,
        source_id: str | None,
        media: Path | None,
        placements: list[Placement],
    ) -> None:
        self._air = air
        self.track_id = track_id
        self.source_id = source_id
        self.media = media
        self.placements = placements
        self._lock = threading.Lock()
        self._done = False
        self._reading: _Reading | PauseAirSkip | None = None
        self._levels: DenseLevels | None = None
        self._sounds: dict[
            tuple[float, float], tuple[_Reading, list[tuple[float, float, bool]]]
        ] = {}
        self._corridors: dict[tuple[float, float], OriginalCorridor | None] = {}
        self._anchors: dict[tuple[float, float], VoiceEdges] = {}

    def words(self) -> CutWordIndex:
        return self._air.word_index(self.track_id, self.source_id, self.media)

    def live_word_spans(self, *, audible: bool = False) -> list[tuple[float, float]]:
        if audible:
            transcript = self._air.transcript_of(self.track_id, self.source_id, self.media)
            if transcript is not None:
                return [
                    (float(word.start), float(word.end))
                    for word in transcript.words
                    if not word.suppressed and not word.ignored and word.end > word.start
                ]
        return list(self.words().live_spans)

    @cached_property
    def neighbours(self) -> WordNeighbours:
        return WordNeighbours([*self.words().live_spans, *self._split_words()])

    def _split_words(self, *, cut: bool = False) -> list[tuple[float, float]]:
        return split_word_spans(self._air._project, self.track_id, self.source_id, cut=cut)

    def spoken_spans(self) -> list[tuple[float, float]]:
        transcript = self._air._project.transcript_for_source(self.track_id, self.source_id)
        return self.live_word_spans() + archived_spans(transcript)

    def voice_anchors(self, start: float, end: float) -> VoiceEdges:
        cache, dense = self._air.recording_cache(self.media), self._dense()
        if cache is None or dense is None:
            return VoiceEdges(None, None, None)
        if (key := (start, end)) not in self._anchors:
            grid = dense.anchor / self._air.sample_rate
            edges = settled_voice_edges(cache, grid, *self.neighbours.walk_limits(*key), *key)
            self._anchors[key] = edges
        return self._anchors[key]

    def _original_samples(self, lo: float, hi: float) -> tuple[int, np.ndarray] | None:
        cache = self._air.recording_cache(self.media)
        if (
            cache is None
            or cache.waveform.timeline_offset_sec != 0.0
            or not math.isfinite(lo)
            or not math.isfinite(hi)
        ):
            return None
        rate = self._air.sample_rate
        frame = round(rate * LEVEL_FRAME_SEC)
        if frame < 1 or abs(frame - rate * LEVEL_FRAME_SEC) > CLOCK_EPS_SEC:
            return None
        first = round(lo * rate)
        count = math.floor((hi - lo) / LEVEL_FRAME_SEC + CLOCK_EPS_SEC / LEVEL_FRAME_SEC)
        if first < 0 or count < 1 or first + count * frame > cache.waveform.samples.size:
            return None
        samples = cache.waveform.samples[first : first + count * frame]
        if (
            samples.ndim != 1
            or samples.dtype != np.float32
            or not np.all(np.isfinite(samples))
            or np.any(np.abs(samples) >= 32766 / 32768)
        ):
            return None
        return first, samples

    def _corridor(
        self, reading: _Reading, release: float | None, onset: float | None
    ) -> OriginalCorridor | None:
        if release is None or onset is None:
            return None
        key = (release, onset)
        if key not in self._corridors:
            self._corridors[key] = self._make_corridor(reading, release, onset)
        return self._corridors[key]

    def _make_corridor(
        self, reading: _Reading, release: float, onset: float
    ) -> OriginalCorridor | None:
        original = self._original_samples(release, onset)
        dense = self._dense()
        if original is None or dense is None or len(reading.bands) != len(_BANDS):
            return None
        first, samples = original
        rate = self._air.sample_rate
        frame = round(rate * LEVEL_FRAME_SEC)
        if samples.size < round(SMOOTH_SEC / LEVEL_FRAME_SEC) * frame:
            return None
        smooth_bands: list[np.ndarray] = []
        for band in _BANDS:
            levels = (
                frame_band_filtered_db(samples, rate, frame, band, floor_db=DIGITAL_SILENCE_DB)
                .astype(np.float32)
                .astype(np.float64)
            )
            smooth = smoothed(levels)
            if not np.all(np.isfinite(smooth)):
                return None
            smooth.flags.writeable = False
            smooth_bands.append(smooth)
        bands = reading.bands

        def reach_of(lo_frame: int, hi_frame: int) -> tuple[np.ndarray, ...] | None:
            starts = first + np.arange(lo_frame, hi_frame) * frame
            lo_sec, hi_sec = starts[0] / rate, (starts[-1] + frame) / rate
            reaches: list[np.ndarray] = []
            for stats in bands:
                window = window_around(dense, stats, lo_sec, hi_sec, WINDOW_PAD_SEC, dense.anchor)
                if window is None:
                    return None
                at = np.rint((starts - window.origin) / window.step).astype(np.int64)
                if at[0] < 0 or at[-1] >= window.reach.size:
                    return None
                reach = window.reach[at]
                if not np.all(np.isfinite(reach)):
                    return None
                reaches.append(reach)
            return tuple(reaches)

        return OriginalCorridor(first / rate, tuple(smooth_bands), reach_of)

    def content_span(
        self, reading: _Reading, lo: float, hi: float, *, placement: Placement, proposing: bool
    ) -> tuple[float, float]:
        index = self.words()
        words = index.live_word_spans(lo, hi)
        if not words:
            return lo, hi
        if (
            not self._air._unique_guard(self, placement, lo, hi)
            or self._original_samples(lo, hi) is None
        ):
            return lo, hi
        first_word = min(words, key=lambda word: word[0])
        last_word = max(words, key=lambda word: word[1])
        first, last = self.voice_anchors(*first_word), self.voice_anchors(*last_word)
        start, end = lo, hi
        if first.onset is not None:
            start = min(lo, first.onset)
            previous = self.neighbours.ending_before(first_word[0])
            before = None if previous is None else self.voice_anchors(*previous).release
            leading = self._corridor(reading, before, first.onset)
            if (
                lo < first.onset < hi
                and leading is not None
                and leading.collar(lo, first.onset, proposing=proposing) is CollarVerdict.QUIET
            ):
                start = first.onset
        if last.release is not None:
            end = max(hi, last.release)
            following = self.neighbours.starting_after(last_word[1])
            after = None if following is None else self.voice_anchors(*following).onset
            for edge in dict.fromkeys((last.release, last.release_guard)):
                trailing = self._corridor(reading, edge, after)
                if (
                    edge is not None
                    and lo < edge < hi
                    and trailing is not None
                    and trailing.collar(edge, hi, proposing=proposing) is CollarVerdict.QUIET
                ):
                    end = edge
                    break
        return start, end

    def reading(self) -> _Reading | PauseAirSkip:
        with self._lock:
            if not self._done:
                self._reading = self._read()
                self._done = True
        assert self._reading is not None
        return self._reading

    def _band_levels(self, band: BandShape) -> BandLevels | None:
        return self._air.band_levels(self.track_id, self.media, band)

    def _stats(
        self, band: BandShape, levels: np.ndarray, spans: list[tuple[float, float]]
    ) -> BandStats | PauseAirSkip:
        in_words = frames_in(spans, levels.size)
        padded = frames_in([(a - WORD_PAD_SEC, b + WORD_PAD_SEC) for a, b in spans], levels.size)
        level_speech = speech_level_db(levels[in_words])
        bands = self._band_levels(band)
        smooth, floor = (
            bands.smoothed_and_floor(levels) if bands is not None else (smoothed(levels), None)
        )
        least = least_spread(self._air.sample_rate, band)
        sound_speech = level_speech if level_speech is not None else speech_level_db(levels)
        if level_speech is not None:
            silent = self._air.session_silent_frames(self, levels.size)
            read = read_recording_room(
                smooth, silent, ~padded, least, level_speech - BREATH_BELOW_SPEECH_DB[1]
            )
        else:
            read = read_unwatched_room(smooth, least, sound_speech)
        if read is None:
            return PauseAirSkip.NO_ROOM
        room, _basis = read
        whole = is_one_sound(
            smooth, room, sound_speech, BREATH_BELOW_SPEECH_DB, band is SPEECH_BAND
        )
        spread = local_spread(smooth, room, least, floor=floor)
        return BandStats(band, room, level_speech, sound_speech, least, levels, spread, whole)

    def _read(self) -> _Reading | PauseAirSkip:
        spans = self.spoken_spans() + self._split_words(cut=True)
        sounds: list[Sound] = []
        observations: list[BandStats] = []
        for band in _BANDS:
            bands = self._band_levels(band)
            if bands is None or (levels := bands.all_levels()) is None:
                return PauseAirSkip.NO_ROOM
            stats = self._stats(band, levels, spans)
            if isinstance(stats, PauseAirSkip):
                return stats
            observations.append(stats)
            if stats.whole:
                sounds.append(Sound(0, levels.size, False))
            else:
                smooth, floor = bands.smoothed_and_floor(levels)
                sounds += find_sounds(
                    levels,
                    stats.room,
                    stats.sound_speech,
                    stats.least,
                    gate_on_speech=band is SPEECH_BAND,
                    smooth=smooth,
                    floor=floor,
                )
        return _Reading(observations[0].level_speech, merge_sounds(sounds), tuple(observations))

    def release(self) -> None:
        """Let go of the dense levels now, not when the recording is collected."""
        with self._lock:
            if self._levels is not None:
                self._levels.release()
                self._levels = None
            self._sounds.clear()
            self._corridors.clear()

    def _dense(self) -> DenseLevels | None:
        cache = self._air.recording_cache(self.media)
        if cache is None or cache.waveform.timeline_offset_sec != 0.0:
            return None
        with self._lock:
            if self._levels is None or self._levels.samples is not cache.waveform.samples:
                self._levels = DenseLevels.shared(
                    cache.waveform.samples, self._air.sample_rate, _BANDS
                )
            return self._levels

    def sounds_between(
        self, reading: _Reading, lo: float, hi: float
    ) -> list[tuple[float, float, bool]]:
        """:meth:`_Reading.between`, read every millisecond from the recording's own anchor."""
        dense = self._dense()
        if dense is None:
            return reading.between(lo, hi)
        key = (lo, hi)
        kept = self._sounds.get(key)
        if kept is not None and kept[0] is reading:
            return kept[1]
        found = sounds_near(dense, reading.bands, lo, hi, dense.anchor)
        result = reading.between(lo, hi) if found is None else found
        self._sounds[key] = (reading, result)
        return result


class SessionAir:
    """The rooms and sounds of every dialogue recording in a project, read once, lazily.

    Built once per proposal run and shared by every candidate (and thread): what a
    recording's levels say is read on first use under a lock and kept. ``audio_caches``
    are the run's decoded tracks, ``word_indexes`` their transcripts' word indexes; a
    recording without either is read from its file.
    """

    def __init__(
        self,
        project: EpisodeProject,
        *,
        audio_caches: Mapping[str, TrackAudioCache] | None = None,
        word_indexes: Mapping[str, CutWordIndex] | None = None,
        sample_rate: int = 16000,
        timeline: SessionTimeline | None = None,
    ) -> None:
        self._project = project
        self._caches = audio_caches or {}
        self._word_indexes = word_indexes or {}
        self.sample_rate = sample_rate
        self.timeline = timeline
        self._lock = threading.RLock()
        self._levels: dict[tuple[str, Path | None, str], BandLevels | None] = {}
        self._words: dict[tuple[str, str | None, Path | None], CutWordIndex] = {}
        self._speaking: dict[float, Speaking] = {}
        self._calibration_speaking: Speaking | None = None
        self._lanes: dict[str, list[tuple[Placement, _Recording]]] = {}
        self._lane_bounds: dict[str, tuple[list[float], list[float]]] = {}
        self._origin_by_media: dict[Path, str | None] = {}
        self._primaries: dict[str, Path | None] = {}
        self._transcripts: dict[tuple[str, str | None, Path | None], Transcript | None] = {}
        self._live_indexes = SpanIndexes(sort=False)
        dialogue_ids = dialogue_track_ids(project)
        recordings: dict[tuple[str, int], _Recording] = {}
        for track in project.tracks:
            if track.id not in dialogue_ids:
                continue
            groups, sorted_lane = self._group_lane(track)
            for index, recording in enumerate(groups):
                recordings[(track.id, index)] = recording
            self._lanes[track.id] = sorted_lane
            starts = [pair[0].tl_start for pair in sorted_lane]
            max_ends = list(accumulate((pair[0].tl_end for pair in sorted_lane), max))
            self._lane_bounds[track.id] = (starts, max_ends)
        self._recordings = recordings

    def _group_lane(
        self, track: Track
    ) -> tuple[list[_Recording], list[tuple[Placement, _Recording]]]:
        """A lane's recordings, and the placements it carries each on the session clock."""
        lane = LaneGroups(lambda p: _Recording(self, track.id, p.source_id, p.media, []))
        for placement in lane_placements(self._project, track):
            lane.place(placement)
        order = {id(group): index for index, group in enumerate(lane.groups)}
        found = [
            (p.tl_start, order[id(group)], pos, p, group)
            for pos, p in enumerate(carried_placements(self._project, track))
            if (group := lane.find(p)) is not None
        ]
        found.sort(key=lambda item: item[:3])
        return lane.groups, [(p, group) for _, _, _, p, group in found]

    def word_index(self, track_id: str, source_id: str | None, media: Path | None) -> CutWordIndex:
        """The words of the recording ``track_id`` plays from ``media``.

        The track's own transcript covers its primary media; another recording has the
        transcript of that source (:meth:`EpisodeProject.transcript_for_source`), or none.
        """
        key = (track_id, source_id, media)
        with self._lock:
            if key not in self._words:
                self._words[key] = self._build_words(track_id, source_id, media)
            return self._words[key]

    def _build_words(
        self, track_id: str, source_id: str | None, media: Path | None
    ) -> CutWordIndex:
        transcript = self.transcript_of(track_id, source_id, media)
        own = source_id is None and self._project.transcript_for_track(track_id) is transcript
        if own and (cached := self._word_indexes.get(track_id)) is not None:
            return cached
        return CutWordIndex.from_transcript(transcript, track_id)

    def transcript_of(
        self, track_id: str, source_id: str | None, media: Path | None
    ) -> Transcript | None:
        """The recording's own transcript, else that of the track that recorded ``media``."""
        key = (track_id, source_id, media)
        with self._lock:
            if key not in self._transcripts:
                self._transcripts[key] = self._find_transcript(track_id, source_id, media)
            return self._transcripts[key]

    def _find_transcript(
        self, track_id: str, source_id: str | None, media: Path | None
    ) -> Transcript | None:
        transcript = self._project.transcript_for_source(track_id, source_id)
        if transcript is not None or source_id is None:
            return transcript
        origins = [
            track.id
            for track in self._project.tracks
            if media is not None and self._is_primary(track, media)
        ]
        if len(origins) > 1:
            raise CodedValueError(
                "selected source has ambiguous primary transcript ownership. Regenerate the transcript for that source.",
                code="transcript_source_ambiguous",
            )
        return self._project.transcript_for_source(origins[0], None) if origins else None

    def _is_primary(self, track: Track, media: Path) -> bool:
        """Whether ``media`` is the recording ``track`` itself carries (resolved once per track)."""
        with self._lock:
            if track.id not in self._primaries:
                self._primaries[track.id] = primary_media(self._project, track)
            primary = self._primaries[track.id]
        return primary is not None and same_recording(media, primary)

    def _origin_track(self, media: Path | None) -> str | None:
        if media is None:
            return None
        with self._lock:
            if media in self._origin_by_media:
                return self._origin_by_media[media]
        found = next(
            (track.id for track in self._project.tracks if self._is_primary(track, media)),
            None,
        )
        with self._lock:
            return self._origin_by_media.setdefault(media, found)

    def recording_cache(self, media: Path | None) -> TrackAudioCache | None:
        """The run's decode of this actual primary recording, including parked placements."""
        origin = self._origin_track(media)
        cache = self._caches.get(origin) if origin is not None else None
        return (
            cache
            if cache is not None and int(cache.waveform.sample_rate) == self.sample_rate
            else None
        )

    def band_levels(self, track_id: str, media: Path | None, band: BandShape) -> BandLevels | None:
        """The levels of ``media`` through ``band``: the run's decode of the track's own
        media when it has one, else the file read afresh."""
        key = (track_id, media, "low" if band is LOW_BAND else "speech")
        with self._lock:
            if key not in self._levels:
                self._levels[key] = self._make_levels(media, band)
            return self._levels[key]

    def _make_levels(self, media: Path | None, band: BandShape) -> BandLevels | None:
        cache = self.recording_cache(media)
        if cache is not None:
            return cache.low_band_levels if band is LOW_BAND else cache.band_levels
        if media is None:
            return None
        origin = self._origin_track(media)
        track = self._project.track_by_id(origin) if origin is not None else None
        fill = current_gate_fill_path(self._project, track) if track is not None else None
        return BandLevels(_file_reader(media, self.sample_rate, fill), self.sample_rate, band)

    def _speaking_union(self, pad: float = WORD_PAD_SEC) -> Speaking:
        with self._lock:
            if pad not in self._speaking:
                self._speaking[pad] = self._build_speaking(pad)
            return self._speaking[pad]

    def placed_word_spans(self) -> Iterator[tuple[float, float, str]]:
        """Audible transcript words on each recording's current playback lane clock."""
        return self._placed_word_spans(audible=True)

    def _placed_word_spans(self, *, audible: bool) -> Iterator[tuple[float, float, str]]:
        # Recordings that resolve to one transcript share one index, built once per call.
        indexes = SpanIndexes(sort=True)
        for recording in self._recordings.values():
            build: Callable[[], list[tuple[float, float]]]
            if audible:
                transcript = self.transcript_of(
                    recording.track_id, recording.source_id, recording.media
                )
                anchor: tuple[object, ...] = (
                    recording.words() if transcript is None else transcript,
                )
                build = partial(recording.live_word_spans, audible=True)
            else:
                transcript = self._project.transcript_for_source(
                    recording.track_id, recording.source_id
                )
                anchor, build = (recording.words(), transcript), recording.spoken_spans
            index = indexes.get(anchor, build)
            for placement in recording.placements if index.spans else ():
                yield from placed_spans(placement, index, audible=audible)

    def _build_speaking(self, pad: float) -> Speaking:
        return Speaking([(lo - pad, hi + pad) for lo, hi, _track in self.placed_word_spans()])

    def release(self) -> None:
        """Let go of every recording's dense levels, for a run that is done with the air."""
        for recording in self._recordings.values():
            recording.release()

    def silence_around(self, lo: float, hi: float) -> float | None:
        """How long nobody speaks around session ``[lo, hi)``: from the end of the last live
        word of any dialogue recording before it to the start of the first after it. The
        pause a listener hears a trim in it shorten. ``None`` when a word overlaps it or
        none follows."""
        return self._speaking_union(0.0).gap_around(lo, hi)

    def speaking(self) -> Speaking:
        """Every live word of any dialogue recording on the session clock, unpadded."""
        return self._speaking_union(0.0)

    def session_silent_frames(self, recording: _Recording, frames: int) -> np.ndarray:
        """Which of the first ``frames`` frames of ``recording`` are played while nobody speaks.

        A frame is on the session clock at every placement of the recording that covers
        it; it is silent only if nobody speaks at any of them. A frame no placement plays
        is not in the session at all.
        """
        with self._lock:
            if self._calibration_speaking is None:
                self._calibration_speaking = Speaking(
                    [
                        (lo - WORD_PAD_SEC, hi + WORD_PAD_SEC)
                        for lo, hi, _track in self._placed_word_spans(audible=False)
                    ]
                )
            speaking = self._calibration_speaking
        images = np.zeros(frames, dtype=np.int32)
        quiet = np.zeros(frames, dtype=np.int32)
        placements = (
            p
            for lane in self._lanes.values()
            for p, other in lane
            if recording.media is not None
            and other.media is not None
            and same_recording(recording.media, other.media)
        )
        for p in placements:
            hi_src = min(p.src_end, frames * LEVEL_FRAME_SEC)
            first = max(0, math.ceil(p.src_start / LEVEL_FRAME_SEC - 0.5))
            last = min(frames, math.ceil(hi_src / LEVEL_FRAME_SEC - 0.5))
            if last <= first:
                continue
            centres = p.tl_start + ((np.arange(first, last) + 0.5) * LEVEL_FRAME_SEC - p.src_start)
            images[first:last] += 1
            quiet[first:last] += ~speaking.covers(centres)
        return (images > 0) & (quiet == images)

    def _lane(self, track_id: str) -> list[tuple[Placement, _Recording]]:
        return self._lanes.get(track_id, [])

    def _lane_overlapping(
        self, track_id: str, lo: float, hi: float
    ) -> Iterator[tuple[Placement, _Recording]]:
        lane = self._lanes.get(track_id)
        if not lane:
            return
        starts, max_ends = self._lane_bounds[track_id]
        hi_idx = bisect_left(starts, hi)
        lo_idx = bisect_right(max_ends, lo, 0, hi_idx)
        for pair in lane[lo_idx:hi_idx]:
            if pair[0].tl_end > lo:
                yield pair

    def _unique_guard(
        self, recording: _Recording, placement: Placement, lo: float, hi: float
    ) -> bool:
        if (
            recording.media is None
            or lo < placement.src_start - CLOCK_EPS_SEC
            or hi > placement.src_end + CLOCK_EPS_SEC
        ):
            return False
        images = [
            placed
            for lane in self._lanes.values()
            for placed, other in lane
            if other.media is not None
            and same_recording(other.media, recording.media)
            and max(lo, placed.src_start) < min(hi, placed.src_end)
        ]
        return len(images) == 1 and images[0] is placement

    def sounds_in(
        self, lo: float, hi: float, *, needs_speech: str | None = None
    ) -> list[SessionSound] | PauseAirSkip:
        """Every dialogue track's sounds under the session window ``[lo, hi)``.

        A track is read through its own placements: the stretch of each recording that
        plays under the window, at the seconds that back it. Where a lane plays nothing
        the track has no audio and no sound. A sound a placement's edge cuts reaches one
        frame past the edge, so an edge at the join is inside it, not beside it.
        :attr:`PauseAirSkip.NO_ROOM` when any recording under the window cannot be read or has
        no room to read, or when track ``needs_speech`` plays one with no speech level (a
        track a trim is cut from must have something to protect).
        """
        dt = LEVEL_FRAME_SEC
        out: list[SessionSound] = []
        for tid in self._lanes:
            for placement, recording in self._lane_overlapping(tid, lo - dt, hi + dt):
                reading = recording.reading()
                if isinstance(reading, PauseAirSkip):
                    return reading
                if tid == needs_speech and reading.speech_db is None:
                    return PauseAirSkip.NO_ROOM
                _extract_sounds_in_placement(placement, recording, reading, lo, hi, dt, out)
        return out

    def pause_observation(
        self, lo: float, hi: float, *, acoustic: bool, proposing: bool = False
    ) -> GeometricPause | MeasuredPause | PauseAirSkip:
        """Observe content for pause retention and effects without changing guarded sounds.

        Acoustic collars require the same recording's measured kept voice and absence
        of elevated room activity in both bands. Incomplete or clipped evidence keeps
        the guard. Geometric mode reads no room and protects kept voices independently.
        """
        out: list[PauseActivity] = []
        dt = LEVEL_FRAME_SEC
        for tid in self._lanes:
            for placement, recording in self._lane_overlapping(tid, lo - dt, hi + dt):
                if not acoustic:
                    live = self._live_indexes.get((recording.words(),), recording.live_word_spans)
                    for a, b in live.window(placement.src_start, placement.src_end):
                        if a >= placement.src_end or b <= placement.src_start:
                            continue
                        voice = recording.voice_anchors(a, b)
                        s_edge = placement.src_start if voice.onset is None else voice.onset
                        e_edge = placement.src_end if voice.release is None else voice.release
                        start, end = placement.to_session(s_edge), placement.to_session(e_edge)
                        if start < hi and end > lo:
                            out.append(
                                PauseActivity(
                                    placement.track_id,
                                    placement.source_id,
                                    placement.media,
                                    start,
                                    end,
                                )
                            )
                    continue
                reading = recording.reading()
                if isinstance(reading, PauseAirSkip):
                    return reading
                src_lo = placement.to_source(max(lo - dt, placement.tl_start))
                src_hi = placement.to_source(min(hi + dt, placement.tl_end))
                for a, b, _removable in recording.sounds_between(reading, src_lo, src_hi):
                    if min(b, placement.src_end) <= max(a, placement.src_start):
                        continue
                    clipped_lo, clipped_hi = (
                        a < placement.src_start - CLOCK_EPS_SEC,
                        b > placement.src_end + CLOCK_EPS_SEC,
                    )
                    start, end = (
                        (a, b)
                        if clipped_lo and clipped_hi
                        else recording.content_span(
                            reading,
                            placement.src_start if clipped_lo else a,
                            placement.src_end if clipped_hi else b,
                            placement=placement,
                            proposing=proposing,
                        )
                    )
                    out.append(
                        PauseActivity(
                            placement.track_id,
                            placement.source_id,
                            placement.media,
                            placement.tl_start - dt
                            if clipped_lo
                            else placement.to_session(a if clipped_lo else start),
                            placement.tl_end + dt
                            if clipped_hi
                            else placement.to_session(b if clipped_hi else end),
                        )
                    )
        return MeasuredPause(tuple(out)) if acoustic else GeometricPause(tuple(out))


def _extract_sounds_in_placement(
    placement: Placement,
    recording: _Recording,
    reading: _Reading,
    lo: float,
    hi: float,
    dt: float,
    out: list[SessionSound],
) -> None:
    src_lo = placement.to_source(max(lo - dt, placement.tl_start))
    src_hi = placement.to_source(min(hi + dt, placement.tl_end))
    for a, b, removable in recording.sounds_between(reading, src_lo, src_hi):
        start, end = placement.to_session(a), placement.to_session(b)
        if min(end, placement.tl_end) <= max(start, placement.tl_start):
            continue
        cut_lo = start < placement.tl_start - CLOCK_EPS_SEC
        cut_hi = end > placement.tl_end + CLOCK_EPS_SEC
        out.append(
            SessionSound(
                placement.tl_start - dt if cut_lo else start,
                placement.tl_end + dt if cut_hi else end,
                removable,
            )
        )


def _file_reader(
    media: Path, sample_rate: int, fill_path: Path | None = None
) -> Callable[[float, float], np.ndarray]:
    return composited_window_reader(media, sample_rate, fill_path, read=load_mono_window)
