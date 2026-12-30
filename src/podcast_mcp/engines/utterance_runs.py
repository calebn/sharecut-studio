"""Utterance grouping shared by ``merge_transcripts`` and the GUI view mapper (#758)."""

from __future__ import annotations

import threading
import weakref
from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import islice
from typing import Any

from podcast_mcp.engines.off_record import is_off_record, spoken_transcripts
from podcast_mcp.engines.session_timeline import (
    SessionTimeline,
    SourceSpanMapper,
    word_source_span,
)
from podcast_mcp.models import (
    CombinedTranscript,
    CombinedUtterance,
    EpisodeProject,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.transcript import CombinedUtterances, TranscriptWords
from podcast_mcp.models.words_revision import words_revision
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.intervals import HalfOpenIntervalIndex
from podcast_mcp.util.timebase import TimelineSec
from podcast_mcp.util.word_spacing import spaced

UTTERANCE_GAP_SEC = 0.8
"""A new combined utterance starts when a word begins more than this long after the previous one ends."""


def utterance_runs(
    words: Sequence[TranscriptWord], gap_threshold: float = UTTERANCE_GAP_SEC
) -> list[range]:
    """Split ``words`` (list order) into consecutive position ranges at every gap above ``gap_threshold``.

    Precondition: ``words`` is in ascending ``start`` order (``Transcript.words`` is
    chronological). Gaps are measured between list neighbours, and unsorted input is
    not detected. The ranges partition ``range(len(words))``: every position is in
    exactly one run.
    """
    runs: list[range] = []
    start = 0
    for position in range(1, len(words)):
        if words[position].start - words[position - 1].end > gap_threshold:
            runs.append(range(start, position))
            start = position
    if words:
        runs.append(range(start, len(words)))
    return runs


def shown_runs(words: Sequence[TranscriptWord]) -> list[list[int]]:
    """``utterance_runs`` without off-record positions, and without the runs that leaves empty."""
    return [
        shown
        for run in utterance_runs(words)
        if (shown := [i for i in run if not is_off_record(words[i])])
    ]


def utterance_speaker(project: EpisodeProject, track_id: str) -> str:
    """Speaker label a combined utterance on ``track_id`` carries (track speaker, else the track id)."""
    track = project.track_by_id(track_id)
    return (track.speaker if track else None) or track_id


def utterance_text(words: Sequence[TranscriptWord]) -> str:
    """Combined-utterance text for ``words``, as a person reads them."""
    return spaced([w.text for w in words]).strip()


@dataclass(frozen=True)
class TranscriptWordRun:
    """One kept-word (non-suppressed) run: a combined utterance's track, speaker, and words."""

    track_id: str
    speaker: str
    words: tuple[TranscriptWord, ...]
    source_id: str | None = None
    """The transcript's ``source_id``: which take on the lane the words come from."""


CombinedRow = tuple[str, str | None, str, float, float, str]
"""Immutable ``(track_id, source_id, speaker, start, end, text)`` row for combined views."""


@dataclass(frozen=True, slots=True)
class _MergedKey:
    revision: int
    transcripts: tuple[tuple[int, str, str | None], ...]
    tracks: tuple[tuple[str, str | None], ...]


@dataclass(frozen=True, slots=True)
class _MergedRows:
    rows: tuple[CombinedRow, ...]
    transcripts: tuple[weakref.ref[Transcript], ...]
    """The transcripts whose ids are in the key. Weak: every edit loads the project anew, and a
    strong reference kept every word of the last 16 loads in memory (#4461)."""

    def are_of(self, transcripts: Sequence[Transcript]) -> bool:
        """False when an id in the key now names another transcript."""
        return all(ref() is t for ref, t in zip(self.transcripts, transcripts, strict=True))


_MERGED_ROWS_CACHE: BoundedCache[_MergedKey, _MergedRows] = BoundedCache(4)


def _track_merged_spans(words: Sequence[TranscriptWord]) -> tuple[tuple[float, float, str], ...]:
    kept = [word for word in words if not word.suppressed]
    if not kept:
        return ()
    return tuple(
        (
            kept[run.start].start,
            kept[run.stop - 1].end,
            utterance_text([kept[i] for i in run]),
        )
        for run in utterance_runs(kept)
    )


def _memoized_track_spans(transcript: Transcript) -> tuple[tuple[float, float, str], ...]:
    return transcript.memoize_words(
        "utterance_runs.merged_spans",
        lambda: _track_merged_spans(transcript.words),
    )


def _compute_combined_rows(
    project: EpisodeProject, transcripts: Sequence[Transcript]
) -> tuple[CombinedRow, ...]:
    rows: list[CombinedRow] = []
    speakers = {tr.id: tr.speaker or tr.id for tr in project.tracks}
    for transcript in transcripts:
        if not transcript.words:
            continue
        speaker = speakers.get(transcript.track_id, transcript.track_id)
        spans = _memoized_track_spans(transcript)
        track_id = transcript.track_id
        source_id = transcript.source_id
        rows.extend((track_id, source_id, speaker, start, end, text) for start, end, text in spans)
    rows.sort(key=lambda row: row[3])
    return tuple(rows)


def combined_transcript_rows(project: EpisodeProject) -> tuple[CombinedRow, ...]:
    """Cached immutable combined rows across every track transcript, sorted by start.

    Reuses the cached tuple while the transcript objects, words revision, and track speaker
    labels are unchanged; falls back to fresh computation if any transcript holds a plain list.
    """
    transcripts = tuple(spoken_transcripts(project))
    if not transcripts:
        return ()
    if not all(isinstance(t.words, TranscriptWords) for t in transcripts):
        return _compute_combined_rows(project, transcripts)
    key = _MergedKey(
        revision=words_revision(),
        transcripts=tuple((id(t), t.track_id, t.source_id) for t in transcripts),
        tracks=tuple((tr.id, tr.speaker) for tr in project.tracks),
    )
    cached = _MERGED_ROWS_CACHE.get(key)
    if cached is not None and cached.are_of(transcripts):
        return cached.rows
    rows = _compute_combined_rows(project, transcripts)
    if words_revision() == key.revision:
        _MERGED_ROWS_CACHE.put(key, _MergedRows(rows, tuple(weakref.ref(t) for t in transcripts)))
    return rows


def merge_project_transcripts(project: EpisodeProject) -> CombinedTranscript:
    """Build ``CombinedTranscript`` from ``project.transcripts`` without loading ASR options."""
    rows = combined_transcript_rows(project)
    utterances = CombinedUtterances(
        [
            CombinedUtterance.model_construct(
                track_id=track_id,
                source_id=source_id,
                speaker=speaker,
                start=start,
                end=end,
                text=text,
            )
            for track_id, source_id, speaker, start, end, text in rows
        ]
    )
    return CombinedTranscript.model_construct(utterances=utterances)


def transcript_word_runs(project: EpisodeProject) -> list[TranscriptWordRun]:
    """Kept-word runs across every track transcript, sorted by first word start.

    The grouping ``merge_transcripts`` (combined-utterance text) and caption export
    (word-timed cue splitting) both need: per track, drop suppressed words, split into
    runs at ``utterance_runs`` gaps, sort the runs across tracks by start. Each caller
    projects the words differently, so the words themselves stay in the result.
    """
    out: list[TranscriptWordRun] = []
    for transcript in spoken_transcripts(project):
        if not transcript.words:
            continue
        speaker = utterance_speaker(project, transcript.track_id)
        kept = [word for word in transcript.words if not word.suppressed]
        for run in utterance_runs(kept):
            out.append(
                TranscriptWordRun(
                    track_id=transcript.track_id,
                    speaker=speaker,
                    words=tuple(kept[run.start : run.stop]),
                    source_id=transcript.source_id,
                )
            )
    out.sort(key=lambda r: r.words[0].start)
    return out


@dataclass(slots=True)
class _FrozenPlacementCache:
    known_tracks: frozenset[str]
    clipped_tracks: set[str] = field(default_factory=set)
    checked_extra: set[str] = field(default_factory=set)
    clipped_ready: bool = False
    placements: dict[tuple[str, str | None], frozenset[str | None] | None] = field(
        default_factory=dict
    )
    lock: threading.Lock = field(default_factory=threading.Lock)


_PLACEMENT_CACHE: weakref.WeakKeyDictionary[SessionTimeline, _FrozenPlacementCache] = (
    weakref.WeakKeyDictionary()
)
_PLACEMENT_CACHE_LOCK = threading.Lock()


def _frozen_placement_cache(timeline: SessionTimeline) -> _FrozenPlacementCache:
    with _PLACEMENT_CACHE_LOCK:
        entry = _PLACEMENT_CACHE.get(timeline)
        if entry is None:
            entry = _FrozenPlacementCache(
                known_tracks=frozenset(track.id for track in timeline.project.tracks),
            )
            _PLACEMENT_CACHE[timeline] = entry
        return entry


def _clipped_tracks(timeline: SessionTimeline) -> set[str]:
    remaining = {track.id for track in timeline.project.tracks}
    clipped: set[str] = set()
    if not remaining:
        return clipped
    plays = timeline.lane_player()
    candidates = tuple(remaining)
    for clip in timeline.project.clips:
        changed = False
        for tid in candidates:
            if plays(clip, tid):
                clipped.add(tid)
                remaining.discard(tid)
                changed = True
        if changed:
            if not remaining:
                break
            candidates = tuple(remaining)
    return clipped


def placement_ids(
    timeline: SessionTimeline, track_id: str, source_id: str | None
) -> frozenset[str | None] | None:
    """The source ids a recording is placed under, or ``None`` when its whole lane is unclipped."""
    if not getattr(timeline, "_frozen", False):
        selected = timeline.equivalent_source_ids(track_id, source_id)
        plays = timeline.lane_player()
        clipped = any(plays(clip, track_id) for clip in timeline.project.clips)
        return None if not clipped and None in selected else selected
    entry = _frozen_placement_cache(timeline)
    key = (track_id, source_id)
    with entry.lock:
        if key in entry.placements:
            return entry.placements[key]
        if not entry.clipped_ready:
            entry.clipped_tracks.update(_clipped_tracks(timeline))
            entry.clipped_ready = True
        if track_id not in entry.known_tracks and track_id not in entry.checked_extra:
            plays = timeline.lane_player()
            if any(plays(clip, track_id) for clip in timeline.project.clips):
                entry.clipped_tracks.add(track_id)
            entry.checked_extra.add(track_id)
        selected = timeline.equivalent_source_ids(track_id, source_id)
        clipped = track_id in entry.clipped_tracks
        result = None if not clipped and None in selected else selected
        entry.placements[key] = result
        return result


def recording_span_mapper(
    timeline: SessionTimeline, track_id: str, source_id: str | None
) -> SourceSpanMapper:
    placed = placement_ids(timeline, track_id, source_id)
    return timeline.source_span_mapper(track_id, source_ids=placed)


def require_clip_media(timeline: SessionTimeline) -> None:
    """Raise ``ValueError`` when a clip's source lies outside the workspace.

    Its words map to nothing, so an export that went on would leave them out in silence.
    """
    origin = timeline.clip_origin()
    for clip in timeline.project.clips:
        origin(clip)


def map_word_runs(
    timeline: SessionTimeline, runs: Sequence[TranscriptWordRun]
) -> list[list[list[tuple[TimelineSec, TimelineSec]]]]:
    """The timeline spans of each run's words, with the clips of each recording read once."""
    if runs:
        require_clip_media(timeline)
    recordings: dict[tuple[str, str | None], list[int]] = {}
    for position, run in enumerate(runs):
        recordings.setdefault((run.track_id, run.source_id), []).append(position)
    mapped: list[list[list[tuple[TimelineSec, TimelineSec]]]] = [[] for _ in runs]
    for (track_id, source_id), positions in recordings.items():
        words = [(word.start, word.end) for position in positions for word in runs[position].words]
        placed = placement_ids(timeline, track_id, source_id)
        spans = iter(
            timeline.map_word_spans(track_id, words)
            if placed is None
            else timeline.map_placements_word_spans(track_id, placed, words)
        )
        for position in positions:
            mapped[position] = list(islice(spans, len(runs[position].words)))
    return mapped


RowTextKey = tuple[float, float, str]


@dataclass(frozen=True, slots=True)
class TrackWordSummary:
    """Memoized per-track word intervals and flagged-word subsets for timeline mapping."""

    raw_intervals: HalfOpenIntervalIndex
    suppressed_indices: tuple[int, ...]
    ignored_indices: tuple[int, ...]
    ignored_intervals: HalfOpenIntervalIndex | None
    locked_indices: tuple[int, ...]
    locked_intervals: HalfOpenIntervalIndex | None
    struck_texts: tuple[tuple[RowTextKey, str], ...]
    boundary_by_start: Mapping[float, tuple[int, ...]]
    word_starts: tuple[float, ...] = ()
    word_ends: tuple[float, ...] = ()
    is_monotonic: bool = False
    has_zero_width: bool = False


EMPTY_WORD_SUMMARY = TrackWordSummary(
    raw_intervals=HalfOpenIntervalIndex((), (), (), ()),
    suppressed_indices=(),
    ignored_indices=(),
    ignored_intervals=None,
    locked_indices=(),
    locked_intervals=None,
    struck_texts=(),
    boundary_by_start={},
)


def word_in_source_window(word: Any, source_start: float, source_end: float) -> bool:
    """Whether ``word`` (source-media seconds) overlaps ``[source_start, source_end)``."""
    if word.end <= word.start:
        return source_start <= word.start < source_end
    return not (word.end <= source_start or word.start >= source_end)


def struck_run_texts(words: Sequence[Any]) -> dict[RowTextKey, str]:
    """Each run holding a struck (ignored) word mapped to its text without struck words (#3798)."""
    kept = [word for word in words if not getattr(word, "suppressed", False)]
    texts: dict[RowTextKey, str] = {}
    for run in utterance_runs(kept):
        run_words = kept[run.start : run.stop]
        if not any(getattr(word, "ignored", False) for word in run_words):
            continue
        key = (float(run_words[0].start), float(run_words[-1].end), utterance_text(run_words))
        texts[key] = utterance_text(
            [word for word in run_words if not getattr(word, "ignored", False)]
        )
    return texts


def build_track_word_summary(words: Sequence[Any]) -> TrackWordSummary:
    """Build immutable interval and flag indexes over one transcript's words."""
    if not words:
        return EMPTY_WORD_SUMMARY
    suppressed: list[int] = []
    ignored: list[int] = []
    locked: list[int] = []
    boundary_by_start: dict[float, list[int]] = {}
    prev_start = float("-inf")
    prev_end = float("-inf")
    is_monotonic = True
    has_zero_width = False
    word_ends: list[float] = []
    for i, w in enumerate(words):
        ws = w.start if type(w.start) is float else float(w.start)
        we = w.end if type(w.end) is float else float(w.end)
        if is_monotonic:
            if not (prev_start <= ws <= we and prev_end <= we):
                is_monotonic = False
            else:
                if we == ws:
                    has_zero_width = True
                prev_start = ws
                prev_end = we
                word_ends.append(we)
        if bool(getattr(w, "suppressed", False)):
            suppressed.append(i)
        elif we <= ws:
            boundary_by_start.setdefault(ws, []).append(i)
        if bool(getattr(w, "ignored", False)):
            ignored.append(i)
        if bool(getattr(w, "audibility_locked", False)):
            locked.append(i)
    ignored_tuple = tuple(ignored)
    locked_tuple = tuple(locked)
    raw_intervals = HalfOpenIntervalIndex.build(word_source_span(w.start, w.end) for w in words)
    return TrackWordSummary(
        raw_intervals=raw_intervals,
        suppressed_indices=tuple(suppressed),
        ignored_indices=ignored_tuple,
        ignored_intervals=(
            HalfOpenIntervalIndex.build(
                word_source_span(words[i].start, words[i].end) for i in ignored_tuple
            )
            if ignored_tuple
            else None
        ),
        locked_indices=locked_tuple,
        locked_intervals=(
            HalfOpenIntervalIndex.build(
                word_source_span(words[i].start, words[i].end) for i in locked_tuple
            )
            if locked_tuple
            else None
        ),
        struck_texts=tuple(struck_run_texts(words).items()) if ignored_tuple else (),
        boundary_by_start={k: tuple(v) for k, v in boundary_by_start.items()},
        word_starts=raw_intervals.starts if is_monotonic else (),
        word_ends=(
            (tuple(word_ends) if has_zero_width else raw_intervals.ends) if is_monotonic else ()
        ),
        is_monotonic=is_monotonic,
        has_zero_width=is_monotonic and has_zero_width,
    )


def track_word_summary(transcript: Transcript | None) -> TrackWordSummary:
    """Memoized :class:`TrackWordSummary` for ``transcript`` (invalidated on word edits)."""
    if transcript is None or not transcript.words:
        return EMPTY_WORD_SUMMARY
    return transcript.memoize_words(
        "gui.track_word_summary",
        lambda: build_track_word_summary(transcript.words),
    )


def subset_flagged_word_indices(
    words: Sequence[Any],
    flagged_indices: tuple[int, ...],
    flagged_intervals: HalfOpenIntervalIndex | None,
    source_start: float,
    source_end: float,
    attr: str,
    *,
    extra_indices: Sequence[int] = (),
    span: tuple[float, float] | None = None,
) -> list[int]:
    """Sorted word indices from a pre-filtered flagged subset overlapping ``[source_start, source_end)``."""
    if not flagged_indices or flagged_intervals is None:
        return []
    start, end = word_source_span(source_start, source_end) if span is None else span
    ordinals = flagged_intervals.overlapping_ordinals(start, end)
    if not ordinals and not extra_indices:
        return []
    selected = {
        flagged_indices[k]
        for k in ordinals
        if word_in_source_window(words[flagged_indices[k]], start, end)
    }
    if extra_indices:
        word_count = len(words)
        selected.update(
            index
            for index in extra_indices
            if index < word_count and bool(getattr(words[index], attr, False))
        )
    return sorted(selected) if selected else []


def row_base_ordinals(
    words: Sequence[Any],
    intervals: HalfOpenIntervalIndex,
    span_start: float,
    span_end: float,
    *,
    summary: TrackWordSummary | None = None,
) -> list[int]:
    """Sorted word ordinals overlapping ``[span_start, span_end)``."""
    if not words or span_end <= span_start:
        return []
    if summary is not None and summary.is_monotonic:
        lo = bisect_right(summary.word_ends, span_start)
        if summary.has_zero_width:
            starts = summary.word_starts
            while lo > 0 and starts[lo - 1] >= span_start:
                lo -= 1
        stop = bisect_left(summary.word_starts, span_end)
        return list(range(lo, stop)) if lo < stop else []
    found = [
        word_index
        for word_index in intervals.overlapping_ordinals(span_start, span_end)
        if word_in_source_window(words[word_index], span_start, span_end)
    ]
    if len(found) > 1:
        found.sort()
    return found


def covered_word_ordinals(
    words: Sequence[Any],
    intervals: HalfOpenIntervalIndex,
    source_start: float,
    source_end: float,
) -> set[int]:
    """Per-track word indices an utterance's own source window covers (#752).

    The one coverage predicate shared by the row's word listing, its
    ``ignored_word_indices`` and the edge-suppressed coverage check, so they
    cannot disagree. A zero-length window (``merge_transcripts`` emits one for a
    lone zero-duration word) is padded like a zero-length word
    (``word_source_span``), so it covers its own word and any word straddling it.
    """
    start, end = word_source_span(source_start, source_end)
    return {
        word_index
        for word_index in intervals.overlapping_ordinals(start, end)
        if word_in_source_window(words[word_index], start, end)
    }


def covered_text_without_ignored(
    words: Sequence[Any],
    intervals: HalfOpenIntervalIndex,
    source_start: float,
    source_end: float,
    text: str,
    *,
    has_ignored_word: bool,
    boundary: Sequence[int] | None = None,
    span: tuple[float, float] | None = None,
    base_ordinals: Sequence[int] | None = None,
) -> str | None:
    """Rebuild guest text for a stored row whose current run no longer matches."""
    if boundary is None:
        boundary = boundary_ordinals(words, intervals, source_end)
    if not has_ignored_word and not any(
        getattr(words[index], "ignored", False) for index in boundary
    ):
        return None

    ordered = row_word_ordinals(
        words,
        intervals,
        source_start,
        source_end,
        text,
        boundary,
        span=span,
        base_ordinals=base_ordinals,
    )
    return utterance_text(
        [words[index] for index in ordered if not getattr(words[index], "ignored", False)]
    )


def boundary_ordinals(
    words: Sequence[Any], intervals: HalfOpenIntervalIndex, source_end: float
) -> list[int]:
    point_start, point_end = word_source_span(source_end, source_end)
    found = [
        index
        for index in intervals.overlapping_ordinals(point_start, point_end)
        if words[index].start == source_end
        and words[index].end <= source_end
        and not getattr(words[index], "suppressed", False)
    ]
    if len(found) > 1:
        found.sort()
    return found


def row_word_ordinals(
    words: Sequence[Any],
    intervals: HalfOpenIntervalIndex,
    source_start: float,
    source_end: float,
    text: str,
    boundary: Sequence[int],
    *,
    span: tuple[float, float] | None = None,
    base_ordinals: Sequence[int] | None = None,
) -> list[int]:
    if base_ordinals is not None:
        ordered = [
            index for index in base_ordinals if not getattr(words[index], "suppressed", False)
        ]
    else:
        start, end = word_source_span(source_start, source_end) if span is None else span
        ordered = [
            index
            for index in intervals.overlapping_ordinals(start, end)
            if word_in_source_window(words[index], start, end)
            and not getattr(words[index], "suppressed", False)
        ]
        if len(ordered) > 1:
            ordered.sort()
    if not boundary:
        return ordered
    including_boundary = set(ordered)
    written = "".join(text.split())
    for index in boundary:
        if index in including_boundary:
            continue
        including_boundary.add(index)
        candidate = sorted(including_boundary)
        # An older project has a space between letters that read without one.
        if "".join(utterance_text([words[i] for i in candidate]).split()) == written:
            ordered = candidate
            break
    return ordered
