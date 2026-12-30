from __future__ import annotations

import math
import re
from bisect import bisect_right

from podcast_mcp.engines.session_timeline import word_source_span
from podcast_mcp.models import EpisodeProject, StagedTake, Transcript, TranscriptWord
from podcast_mcp.models.transcript import TranscriptWords
from podcast_mcp.util.intervals import HalfOpenIntervalIndex, merge_intervals
from podcast_mcp.util.tracks import wordless_tracks

RECORD_SOURCE_ID = re.compile(r"^rec-([0-9a-f]{12})-\d+-")


def is_off_record(word: TranscriptWord) -> bool:
    return word.suppressed and not word.text


def _staged_end(project: EpisodeProject, take: StagedTake) -> float:
    source = project.source_by_id(take.source_id)
    length = source.duration_sec if source is not None else None
    untrimmed = length is not None and take.duration_s >= length - 1e-3
    return math.inf if untrimmed else take.duration_s


def _on_record_spans(
    project: EpisodeProject, transcript: Transcript, ids: frozenset[str | None]
) -> list[tuple[float, float]]:
    placed = [
        (start, end)
        for clip in project.clips
        if clip.source_id in ids
        and (clip.source_id is not None or clip.track_id == transcript.track_id)
        for start, end, _ in clip.virtual_pieces()
    ]
    staged = [
        (0.0, _staged_end(project, take))
        for suggestion in project.editorial.session_suggestions
        if suggestion.status == "pending"
        for take in suggestion.takes
        if take.source_id in ids
    ]
    return placed + staged


def _off_record_indices(
    transcript: Transcript, spans: tuple[tuple[float, float], ...]
) -> list[int]:
    ends = [hi for _, hi in spans]
    hidden: list[int] = []
    for index, word in enumerate(transcript.words):
        start, end = word_source_span(word.start, word.end)
        on_record = 0.0
        position = bisect_right(ends, start)
        while position < len(spans) and spans[position][0] < end:
            lo, hi = spans[position]
            on_record += min(hi, end) - max(lo, start)
            position += 1
        if on_record * 2 <= end - start:
            hidden.append(index)
    return hidden


def _masked(transcript: Transcript, spans: tuple[tuple[float, float], ...]) -> Transcript:
    hidden = _off_record_indices(transcript, spans)
    if not hidden:
        return transcript
    words = list(transcript.words)
    for index in hidden:
        words[index] = words[index].model_copy(update={"text": "", "suppressed": True})
    return transcript.model_copy(update={"words": TranscriptWords(words)})


def _build_boundary_word_index(
    transcript: Transcript,
) -> tuple[tuple[tuple[int, int, TranscriptWord], ...], HalfOpenIntervalIndex]:
    active_words = transcript.words
    if not transcript.archived_words:
        preview_words = [
            (index, index, word)
            for index, word in enumerate(active_words)
            if not (word.suppressed and not word.text)
        ]
    else:
        preview_words = [
            (index, ordinal, word)
            for index, (ordinal, word) in enumerate(transcript.active_words_with_ordinals())
            if not is_off_record(word)
        ]
        preview_words.extend(
            (len(active_words) + index, entry.ordinal, entry.word)
            for index, entry in enumerate(transcript.archived_words)
        )
    ordered = tuple(sorted(preview_words, key=lambda row: (row[2].start, row[1], row[0])))
    intervals = HalfOpenIntervalIndex.build(
        word_source_span(word.start, word.end) for _, _, word in ordered
    )
    return ordered, intervals


def boundary_word_index(
    transcript: Transcript,
) -> tuple[list[tuple[int, int, TranscriptWord]], HalfOpenIntervalIndex]:
    archived_inputs = tuple(
        (
            entry.ordinal,
            entry.word.text,
            float(entry.word.start),
            float(entry.word.end),
            bool(entry.word.suppressed),
        )
        for entry in transcript.archived_words
    )
    ordered, intervals = transcript.memoize_words(
        "off_record.boundary_word_index",
        lambda: _build_boundary_word_index(transcript),
        inputs=archived_inputs,
    )
    return list(ordered), intervals


def _recorded_ids(project: EpisodeProject, transcript: Transcript) -> frozenset[str | None] | None:
    if not any(RECORD_SOURCE_ID.match(source.id) for source in project.sources):
        return None
    ids = project.equivalent_source_ids(transcript.track_id, transcript.source_id)
    recorded = any(source_id and RECORD_SOURCE_ID.match(source_id) for source_id in ids)
    return ids if recorded else None


def hides_unplayed_words(project: EpisodeProject, transcript: Transcript) -> bool:
    """Whether readers get the transcript without the words that no clip plays.

    So it is for a recording made in a session, where they may be off the record. They have to
    stay in ``words`` for that.
    """
    return _recorded_ids(project, transcript) is not None


def heard_transcript(project: EpisodeProject, transcript: Transcript) -> Transcript:
    ids = _recorded_ids(project, transcript)
    if ids is None:
        return transcript
    spans = tuple(merge_intervals(_on_record_spans(project, transcript, ids), gap=1e-9))
    rest = tuple(
        id(getattr(transcript, name)) for name in Transcript.model_fields if name != "words"
    )
    heard = transcript.memoize_words(
        "off_record", lambda: _masked(transcript, spans), inputs=(spans, rest)
    )
    return transcript if heard.words is transcript.words else heard


def heard_transcripts(project: EpisodeProject) -> list[Transcript]:
    return [heard_transcript(project, transcript) for transcript in project.transcripts]


def spoken_transcripts(project: EpisodeProject) -> list[Transcript]:
    """``heard_transcripts`` of the voices: what the show says, without a song's lyrics."""
    wordless = wordless_tracks(project)
    return [heard_transcript(project, t) for t in project.transcripts if t.track_id not in wordless]


def heard_project(project: EpisodeProject) -> EpisodeProject:
    heard = heard_transcripts(project)
    if all(a is b for a, b in zip(heard, project.transcripts, strict=True)):
        return project
    section = project.transcript_data.model_copy(update={"per_track": heard})
    return project.model_copy(update={"transcript_data": section})
