"""The words of a transcript as the episode plays them, for captions and the readable transcript."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import accumulate, pairwise

from podcast_mcp.engines.session_timeline import (
    ZERO_LENGTH_WORD_PAD_SEC,
    SessionTimeline,
    source_span_on_timeline,
)
from podcast_mcp.engines.split_lanes import silent_spans, split_for_track
from podcast_mcp.engines.utterance_runs import (
    UTTERANCE_GAP_SEC,
    TranscriptWordRun,
    map_word_runs,
    transcript_word_runs,
)
from podcast_mcp.export.readable_placements import ReadablePlacements
from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.models.transcript import TranscriptWord
from podcast_mcp.util.intervals import (
    intersect_intervals,
    merge_intervals,
    subtract_intervals,
)

# Clips cut at one point can overlap by a rounding error; more than this is a repeat.
_BACKWARDS_SEC = 0.005
# Two pieces of one word further apart than this have something else between them.
_APART_SEC = 0.01
_EPS = 1e-6


@dataclass(frozen=True, slots=True)
class HeardWord:
    word: TranscriptWord
    start: float
    end: float


@dataclass(slots=True)
class WordPlay:
    """One time a word is heard: its pieces joined, with the source seconds they cover.

    ``clip`` plays its first piece; None on a lane without clips. ``whole`` is more than half.
    """

    index: int
    clip: Clip | None
    start: float
    end: float
    source_end: float
    heard: float
    whole: bool


HeardRun = tuple[TranscriptWordRun, list[HeardWord]]


def heard_word_runs(project: EpisodeProject) -> list[HeardRun]:
    """``placed_word_runs`` without the words that the mix leaves silent.

    Those are ignored words, and words with most of their time in a full mute or on a muted
    track. A run ends where they leave a pause that would end one.
    """
    timeline = SessionTimeline(project, frozen=True)
    silences = MixSilences(timeline)
    out: list[HeardRun] = []
    for run, words in placed_word_runs(timeline):
        left: list[HeardWord] = []
        dropped = False
        for word in words:
            if silences.covers(run.track_id, word):
                dropped = True
                continue
            if dropped and left and word.start - left[-1].end > UTTERANCE_GAP_SEC:
                out.append((run, left))
                left = []
            left.append(word)
            dropped = False
        if left:
            out.append((run, left))
    return out


def some_words_are_silent(project: EpisodeProject) -> bool:
    """Whether the mix may leave out a word that is on the timeline."""
    return (
        any(word.ignored for transcript in project.transcripts for word in transcript.words)
        or any(track.muted for track in project.tracks)
        or any(clip.mute_regions for clip in project.clips)
    )


class MixSilences:
    """Which words the mix leaves silent, with each track looked at once."""

    def __init__(self, timeline: SessionTimeline) -> None:
        self._timeline = timeline
        self._tracks: dict[str, _Silence] = {}

    def covers(self, track_id: str, word: HeardWord) -> bool:
        if word.word.ignored:
            return True
        if track_id not in self._tracks:
            self._tracks[track_id] = _Silence(self._timeline, track_id)
        return self._tracks[track_id].covers(word)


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


def placed_word_runs(timeline: SessionTimeline) -> list[HeardRun]:
    """Each run with its words at their timeline seconds, in the order they are heard.

    A part that was copied or moved plays its words again or in another order: on such a track a
    run comes back once for each stretch that plays forwards with nothing else of the track in
    between, so no caption spans from one copy to the next or over a part put in its middle.
    """
    runs = transcript_word_runs(timeline.project)
    shuffled = _shuffled_tracks(timeline)
    out: list[HeardRun] = []
    for run, mapped in zip(runs, map_word_runs(timeline, runs), strict=True):
        words = [
            HeardWord(word, float(spans[0][0]), float(spans[-1][1]))
            for word, spans in zip(run.words, mapped, strict=True)
            if spans
        ]
        if words and run.track_id not in shuffled:
            out.append((run, words))
    placements = ReadablePlacements(timeline)
    for track_id in sorted(shuffled):
        out.extend(_stretches([run for run in runs if run.track_id == track_id], placements))
    return out


def turns_play_in_pieces(project: EpisodeProject) -> bool:
    """Whether a turn can play twice, out of order, or with a pause that was put in it."""
    timeline = SessionTimeline(project, frozen=True)
    by_track = _bucket_played_clips(timeline)
    return any(
        not _in_order(clips)
        or any(clip.timing is not None for clip in clips)
        or any(_pause_added(a, b) for a, b in pairwise(clips))
        for transcript in project.transcripts
        if (
            clips := _transcript_played_clips(
                timeline, by_track, transcript.track_id, transcript.source_id
            )
        )
    )


def _pause_added(a: Clip, b: Clip) -> bool:
    added = (b.timeline_start - a.timeline_end) - (b.source_start - a.source_end)
    return added > _BACKWARDS_SEC


def _shuffled_tracks(timeline: SessionTimeline) -> set[str]:
    by_track = _bucket_played_clips(timeline)
    return {
        transcript.track_id
        for transcript in timeline.project.transcripts
        if not _in_order(
            _transcript_played_clips(timeline, by_track, transcript.track_id, transcript.source_id)
        )
    }


def _bucket_played_clips(timeline: SessionTimeline) -> dict[str, list[Clip]]:
    """Group every clip by each transcript track whose recording it plays, in timeline order."""
    track_ids = tuple(dict.fromkeys(tr.track_id for tr in timeline.project.transcripts))
    if not track_ids:
        return {}
    plays = timeline.lane_player()
    by_track: dict[str, list[Clip]] = {tid: [] for tid in track_ids}
    for clip in timeline.project.clips:
        for tid in track_ids:
            if plays(clip, tid):
                by_track[tid].append(clip)
    for clips in by_track.values():
        if len(clips) > 1:
            clips.sort(key=lambda clip: clip.timeline_start)
    return by_track


def _transcript_played_clips(
    timeline: SessionTimeline,
    by_track: dict[str, list[Clip]],
    track_id: str,
    source_id: str | None,
) -> list[Clip]:
    track_clips = by_track.get(track_id)
    if not track_clips:
        return []
    ids = timeline.equivalent_source_ids(track_id, source_id)
    return [c for c in track_clips if c.source_id in ids]


def _in_order(clips: list[Clip]) -> bool:
    return all(
        b.source_start >= a.source_end - _BACKWARDS_SEC
        and b.timeline_start >= a.timeline_end - _BACKWARDS_SEC
        for a, b in pairwise(clips)
    )


def _stretches(runs: list[TranscriptWordRun], placements: ReadablePlacements) -> Iterator[HeardRun]:
    plays = [
        (play, number)
        for number, run in enumerate(runs)
        for found in word_plays(run, placements)
        for play in _longest_if_cut_short(found)
    ]
    plays.sort(key=lambda item: (item[0].start, item[1], item[0].index))
    stretch: list[HeardWord] = []
    current, last = -1, -1
    for play, number in plays:
        if stretch and (number != current or play.index <= last):
            yield runs[current], stretch
            stretch = []
        current, last = number, play.index
        stretch.append(HeardWord(runs[number].words[play.index], play.start, play.end))
    if stretch:
        yield runs[current], stretch


def word_plays(run: TranscriptWordRun, placements: ReadablePlacements) -> list[list[WordPlay]]:
    """Each word's plays in timeline order, without a part of it beside a play of most of it.

    Of a word that is cut short everywhere, every part is here.
    """
    bounds = [(word.start, word.end) for word in run.words]
    extent = min(a for a, _ in bounds), max((a if a > b else b) for a, b in bounds)
    by_word: list[list[WordPlay]] = [[] for _ in bounds]
    near = list(placements.near(run.track_id, run.source_id, *extent))
    if len(near) > 1:
        near.sort(key=lambda clip: clip.timeline_start if clip else 0)
    starts: list[float] | None = None
    max_ends: list[float] | None = None
    if len(bounds) > 32 or (len(bounds) > 8 and len(near) > 1):
        cand_starts = [a for a, _ in bounds]
        if all(a <= b for a, b in pairwise(cand_starts)):
            starts = cand_starts
            max_ends = list(
                accumulate((max(b, a + ZERO_LENGTH_WORD_PAD_SEC) for a, b in bounds), max)
            )
    for clip in near:
        if clip is None:
            under = list(range(len(bounds)))
        elif starts is not None and max_ends is not None:
            lo = bisect_left(max_ends, clip.source_start - _EPS)
            hi = bisect_right(starts, clip.source_end + _EPS)
            under = [
                index
                for index in range(lo, hi)
                if max(bounds[index][1], bounds[index][0] + ZERO_LENGTH_WORD_PAD_SEC)
                >= clip.source_start - _EPS
            ]
        else:
            under = [
                index
                for index, (a, b) in enumerate(bounds)
                if a <= clip.source_end + _EPS
                and max(b, a + ZERO_LENGTH_WORD_PAD_SEC) >= clip.source_start - _EPS
            ]
        asked = [bounds[index] for index in under]
        mapped = (
            placements.timeline.map_word_spans(run.track_id, asked)
            if clip is None
            else SessionTimeline.map_clip_word_spans(clip, asked)
        )
        for index, spans in zip(under, mapped, strict=True):
            if not spans:
                continue
            start, end = float(spans[0][0]), float(spans[-1][1])
            low = max(bounds[index][0], clip.source_start) if clip else bounds[index][0]
            high = min(bounds[index][1], clip.source_end) if clip else bounds[index][1]
            heard = sum(float(b - a) for a, b in spans)
            if clip and bounds[index][0] >= clip.source_end - _EPS:
                heard = 0.0  # A word without length on a clip's end belongs to the next clip.
            plays = by_word[index]
            if (
                plays
                and low >= plays[-1].source_end - _EPS
                and plays[-1].start <= start < plays[-1].end + _APART_SEC
            ):
                plays[-1].end, plays[-1].source_end = max(end, plays[-1].end), high
                plays[-1].heard += heard
            else:
                plays.append(WordPlay(index, clip, start, end, high, heard, whole=False))
    for (a, b), plays in zip(bounds, by_word, strict=True):
        for play in plays:
            play.whole = play.heard * 2 > max(b - a, 0.0)
    return [[play for play in plays if play.whole] or plays for plays in by_word]


def _longest_if_cut_short(plays: list[WordPlay]) -> list[WordPlay]:
    """The plays of most of the word, or its longest part, so a caption shows a split word once."""
    if not plays or plays[0].whole:
        return plays
    return [max(plays, key=lambda play: play.heard)]
