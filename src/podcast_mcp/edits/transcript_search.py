"""Transcript text search and the timeline span each match maps to (below the cut writers)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines import TranscriptionEngine
from podcast_mcp.engines.main_play import main_play
from podcast_mcp.engines.off_record import heard_transcripts
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.transcript_sync import merge_transcripts_via_engine
from podcast_mcp.engines.utterance_runs import combined_transcript_rows, placement_ids
from podcast_mcp.models import (
    CombinedTranscript,
    EpisodeProject,
    TranscriptWord,
)
from podcast_mcp.util.text import normalize_text


@dataclass
class TranscriptMatch:
    track_id: str
    source_id: str | None
    start: float
    end: float
    text: str
    speaker: str | None = None
    utterance_index: int | None = None
    word_start_index: int | None = None
    word_end_index: int | None = None
    timeline_start: float | None = None
    timeline_end: float | None = None


def timeline_span_for_source(
    timeline: SessionTimeline,
    track_id: str,
    source_id: str | None,
    src_start: float,
    src_end: float,
) -> tuple[float | None, float | None]:
    """The one place that plays most of the span, so an edit there never takes in another."""
    bounds = main_play(
        timeline,
        track_id,
        src_start,
        src_end,
        source_ids=placement_ids(timeline, track_id, source_id),
    )
    return (None, None) if bounds is None else bounds


def _with_timeline_spans(timeline: SessionTimeline, match: TranscriptMatch) -> TranscriptMatch:
    tl_start, tl_end = timeline_span_for_source(
        timeline, match.track_id, match.source_id, match.start, match.end
    )
    if match.timeline_start is None:
        match.timeline_start = tl_start
    if match.timeline_end is None:
        match.timeline_end = tl_end
    return match


def combined_transcript_dict(project: EpisodeProject) -> dict[str, list[dict[str, object]]]:
    """Combined transcript as a plain dict, avoiding ``CombinedUtterance`` allocation overhead."""
    return {
        "utterances": [
            {
                "track_id": track_id,
                "source_id": source_id,
                "speaker": speaker,
                "start": start,
                "end": end,
                "text": text,
            }
            for track_id, source_id, speaker, start, end, text in combined_transcript_rows(project)
        ]
    }


def derive_combined_transcript(
    project: EpisodeProject, *, defaults: EffectiveConfig
) -> CombinedTranscript:
    """Read current per-source text without initializing or repairing the stored artifact."""
    if not project.transcripts and project.combined_transcript is not None:
        return project.combined_transcript
    return merge_transcripts_via_engine(project, defaults=defaults, engine_cls=TranscriptionEngine)


def search_transcript(
    project: EpisodeProject,
    query: str,
    *,
    track_id: str | None = None,
    speaker: str | None = None,
    fuzzy: bool = True,
    include_suppressed: bool = False,
    defaults: EffectiveConfig,
) -> list[TranscriptMatch]:
    q = normalize_text(query)
    if not q:
        return []

    def heard(words: Sequence[TranscriptWord]) -> str:
        chunk = " ".join(w.text for w in words)
        return normalize_text(chunk) if fuzzy else chunk

    matches: list[TranscriptMatch] = []
    combined = derive_combined_transcript(project, defaults=defaults)
    timeline = SessionTimeline(project, frozen=True)
    for idx, utt in enumerate(combined.utterances):
        if track_id and utt.track_id != track_id:
            continue
        if speaker and normalize_text(utt.speaker) != normalize_text(speaker):
            continue
        hay = normalize_text(utt.text) if fuzzy else utt.text
        if q in hay:
            matches.append(
                _with_timeline_spans(
                    timeline,
                    TranscriptMatch(
                        track_id=utt.track_id,
                        source_id=utt.source_id,
                        start=utt.start,
                        end=utt.end,
                        text=utt.text,
                        speaker=utt.speaker,
                        utterance_index=idx,
                    ),
                )
            )

    for transcript in heard_transcripts(project):
        if track_id and transcript.track_id != track_id:
            continue
        words = transcript.words
        if not words:
            continue
        tr = project.track_by_id(transcript.track_id)
        sp = tr.speaker if tr else transcript.track_id
        if speaker and sp and normalize_text(sp) != normalize_text(speaker):
            continue
        window = 16
        for i in range(len(words)):
            if not include_suppressed and words[i].suppressed:
                continue
            for j in range(i, min(len(words), i + window)):
                if not include_suppressed and any(w.suppressed for w in words[i : j + 1]):
                    continue
                if q in heard(words[i : j + 1]):
                    # The window opens up to 15 words early: keep only the words that match.
                    first = next(k for k in range(j, i - 1, -1) if q in heard(words[k : j + 1]))
                    matches.append(
                        _with_timeline_spans(
                            timeline,
                            TranscriptMatch(
                                track_id=transcript.track_id,
                                source_id=transcript.source_id,
                                start=words[first].start,
                                end=words[j].end,
                                text=" ".join(w.text for w in words[first : j + 1]),
                                speaker=sp,
                                word_start_index=first,
                                word_end_index=j,
                            ),
                        )
                    )
                    break
            else:
                continue
            break
    return matches
