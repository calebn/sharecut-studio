from __future__ import annotations

import hashlib
import math
import re

from podcast_mcp.engines.session_timeline import word_source_span
from podcast_mcp.models import EpisodeProject, StagedTake, Transcript, TranscriptWord
from podcast_mcp.models.transcript import TranscriptWords
from podcast_mcp.util.intervals import HalfOpenIntervalIndex, merge_intervals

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


def _off_record_indices(project: EpisodeProject, transcript: Transcript) -> list[int]:
    ids = project.equivalent_source_ids(transcript.track_id, transcript.source_id)
    if not any(source_id and RECORD_SOURCE_ID.match(source_id) for source_id in ids):
        return []
    spans = merge_intervals(_on_record_spans(project, transcript, ids), gap=1e-9)
    hidden: list[int] = []
    for index, word in enumerate(transcript.words):
        start, end = word_source_span(word.start, word.end)
        on_record = sum(max(0.0, min(hi, end) - max(lo, start)) for lo, hi in spans)
        if on_record * 2 <= end - start:
            hidden.append(index)
    return hidden


def _masked(transcript: Transcript, hidden: list[int]) -> Transcript:
    words = list(transcript.words)
    for index in hidden:
        words[index] = words[index].model_copy(update={"text": "", "suppressed": True})
    return transcript.model_copy(update={"words": TranscriptWords(words)})


def boundary_word_index(
    transcript: Transcript,
) -> tuple[list[tuple[int, int, TranscriptWord]], HalfOpenIntervalIndex]:
    active_words = transcript.words
    preview_words: list[tuple[int, int, TranscriptWord]] = [
        (index, ordinal, word)
        for index, (ordinal, word) in enumerate(transcript.active_words_with_ordinals())
        if not is_off_record(word)
    ]
    preview_words.extend(
        (len(active_words) + index, entry.ordinal, entry.word)
        for index, entry in enumerate(transcript.archived_words)
    )
    ordered = sorted(preview_words, key=lambda row: (row[2].start, row[1], row[0]))
    intervals = HalfOpenIntervalIndex.build(
        word_source_span(word.start, word.end) for _, _, word in ordered
    )
    return ordered, intervals


def heard_transcript(project: EpisodeProject, transcript: Transcript) -> Transcript:
    if not any(RECORD_SOURCE_ID.match(source.id) for source in project.sources):
        return transcript
    hidden = _off_record_indices(project, transcript)
    if not hidden:
        return transcript
    digest = hashlib.sha256(repr(hidden).encode()).hexdigest()
    return transcript.memoize_words(f"off_record:{digest}", lambda: _masked(transcript, hidden))


def heard_transcripts(project: EpisodeProject) -> list[Transcript]:
    return [heard_transcript(project, transcript) for transcript in project.transcripts]


def heard_project(project: EpisodeProject) -> EpisodeProject:
    heard = heard_transcripts(project)
    if all(a is b for a, b in zip(heard, project.transcripts, strict=True)):
        return project
    section = project.transcript_data.model_copy(update={"per_track": heard})
    return project.model_copy(update={"transcript_data": section})
