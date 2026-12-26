"""Interleaved timed word timeline and window word placement for audition_context."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from heapq import nsmallest
from typing import Any, NamedTuple

from podcast_mcp.engines.off_record import heard_transcript
from podcast_mcp.engines.session_timeline import (
    SessionTimeline,
    TimelineSourceSpan,
    clip_source_to_timeline_shift,
)
from podcast_mcp.models import EpisodeProject, TranscriptWord
from podcast_mcp.util.intervals import HalfOpenIntervalIndex
from podcast_mcp.util.timebase import SourceSec, TimelineSec

MAX_WORD_TIMELINE_ENTRIES = 256


class PlacedWord(NamedTuple):
    start: float
    end: float
    word: TranscriptWord
    word_aligner: str | None


def word_boundary_pieces(
    project: EpisodeProject, timeline: SessionTimeline, track_id: str
) -> Iterator[tuple[str | None, TimelineSourceSpan]]:
    """The selected recording and paired clocks of each lane placement."""
    pieces = timeline.lane_clip_spans(track_id)
    if pieces:
        for piece in pieces:
            yield piece.clip.source_id, piece
        return

    track = project.track_by_id(track_id)
    if track and not track.timeline_empty and track.media and track.media.duration_sec:
        duration = track.media.duration_sec
        yield (
            None,
            TimelineSourceSpan(
                timeline_start=TimelineSec(0.0),
                timeline_end=TimelineSec(duration),
                source_start=SourceSec(0.0),
                source_end=SourceSec(duration),
            ),
        )


def placed_words_in_window(
    project: EpisodeProject,
    timeline: SessionTimeline,
    track_id: str,
    start: float,
    end: float,
) -> Iterator[PlacedWord]:
    """Yield non-ignored transcript words overlapping ``[start, end)`` on the timeline clock."""
    transcripts = {
        source_id: heard_transcript(project, transcript)
        for source_id, transcript in project.selected_source_transcripts(track_id)
    }
    indexes: dict[str | None, HalfOpenIntervalIndex] = {}
    for source_id, piece in word_boundary_pieces(project, timeline, track_id):
        shift = clip_source_to_timeline_shift(piece)
        left = max(piece.source_start, start - shift)
        right = min(piece.source_end, end - shift)
        transcript = transcripts.get(source_id)
        if transcript is None or right <= left:
            continue
        if source_id not in indexes:
            indexes[source_id] = HalfOpenIntervalIndex.build(
                (word.start, word.end) for word in transcript.words
            )
        for ordinal in indexes[source_id].overlapping_ordinals(left, right):
            word = transcript.words[ordinal]
            if word.ignored:
                continue
            a = max(start, max(left, word.start) + shift)
            b = min(end, min(right, word.end) + shift)
            if b > a:
                yield PlacedWord(a, b, word, transcript.word_aligner)


def once_each(placed: Sequence[PlacedWord]) -> Iterator[PlacedWord]:
    """The placed words, without the second piece of a word that plays on across a clip edge."""
    before: PlacedWord | None = None
    for entry in placed:
        if before is None or entry.word is not before.word or entry.start > before.end + 1e-3:
            yield entry
        before = entry


def _iter_track_placed_words(
    project: EpisodeProject,
    timeline: SessionTimeline,
    track_ids: Sequence[str],
    start: float,
    end: float,
    rendered_words: Mapping[str, Sequence[PlacedWord]] | None,
) -> Iterator[tuple[int, str, PlacedWord]]:
    for track_rank, track_id in enumerate(track_ids):
        source_words: Iterator[PlacedWord] | Sequence[PlacedWord]
        if rendered_words is not None and track_id in rendered_words:
            source_words = rendered_words[track_id]
        else:
            source_words = placed_words_in_window(project, timeline, track_id, start, end)
        for placed in source_words:
            yield track_rank, track_id, placed


def _word_timeline_entry(
    track_id: str,
    placed: PlacedWord,
    *,
    gap_before_sec: float | None,
) -> dict[str, Any]:
    word = placed.word
    entry: dict[str, Any] = {
        "track_id": track_id,
        "text": word.text,
        "start": placed.start,
        "end": placed.end,
    }
    if gap_before_sec is not None:
        entry["gap_before_sec"] = gap_before_sec
    if word.confidence is not None:
        entry["confidence"] = round(word.confidence, 4)
    if word.segment_avg_logprob is not None:
        entry["segment_avg_logprob"] = round(word.segment_avg_logprob, 4)
    if word.segment_no_speech_prob is not None:
        entry["segment_no_speech_prob"] = round(word.segment_no_speech_prob, 4)
    if word.suspect_hallucination:
        entry["suspect_hallucination"] = True
    if word.overlong:
        entry["overlong"] = True
    if word.suppressed:
        entry["suppressed"] = True
        entry["suppressed_reason"] = word.audibility_status or "suppressed"
    if word.dominant_track and (word.suppressed or word.audibility_status == "bleed"):
        entry["dominant_track"] = word.dominant_track
    return entry


def build_word_timeline(
    project: EpisodeProject,
    timeline: SessionTimeline,
    track_ids: Sequence[str],
    start: float,
    end: float,
    *,
    rendered_words: Mapping[str, Sequence[PlacedWord]] | None = None,
    max_entries: int = MAX_WORD_TIMELINE_ENTRIES,
) -> dict[str, Any]:
    """Build a bounded, chronologically interleaved multi-track word timeline.

    Surfaces timeline-clock word bounds, ASR uncertainty metadata, suppressed bleed tokens
    (tagged with reason and dominant owning track), and positive inter-word gaps between
    audible speech without distorting gaps from suppressed bleed copies.
    """
    ordered = nsmallest(
        max_entries + 1,
        _iter_track_placed_words(project, timeline, track_ids, start, end, rendered_words),
        key=lambda item: (item[2].start, item[2].end, item[0], item[2].word.text),
    )
    truncated = len(ordered) > max_entries
    entries: list[dict[str, Any]] = []
    prev_audible_end: float | None = None
    for _, track_id, placed in ordered[:max_entries]:
        gap_before_sec: float | None = None
        if not placed.word.suppressed:
            if prev_audible_end is not None:
                rounded_gap = round(placed.start - prev_audible_end, 4)
                if rounded_gap > 0.0:
                    gap_before_sec = rounded_gap
            prev_audible_end = (
                max(prev_audible_end, placed.end) if prev_audible_end is not None else placed.end
            )
        entries.append(_word_timeline_entry(track_id, placed, gap_before_sec=gap_before_sec))
    return {
        "clock": "timeline",
        "unit": "sec",
        "truncated": truncated,
        "entries": entries,
    }
