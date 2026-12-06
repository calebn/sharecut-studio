"""Keep per-track transcripts consistent with clip edits.

Invariant: ``TranscriptWord.start/end`` are ALWAYS source-media seconds.
Edits archive words whose source material was removed; surviving words are never
shifted or remapped. Consumers that need timeline positions map through
``podcast_mcp.engines.session_timeline.SessionTimeline`` at read time.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.ranges import SPAN_EPS_S, overlaps_remove_range
from podcast_mcp.engines.session_timeline import (
    map_timeline_spans_over_clips,
    word_source_span,
)
from podcast_mcp.engines.transcribe import TranscriptionEngine
from podcast_mcp.engines.utterance_runs import merge_project_transcripts
from podcast_mcp.models import (
    ArchivedTranscriptWord,
    Clip,
    CombinedTranscript,
    EpisodeProject,
    Transcript,
    TranscriptKey,
)
from podcast_mcp.models.words_revision import set_words, words_revision
from podcast_mcp.util.intervals import merge_intervals


@dataclass(frozen=True, slots=True)
class CombinedInputsKey:
    """Identity of the inputs ``merge_transcripts`` reads.

    Covers the words revision, each transcript's object identity with its track_id and source_id,
    and each track's id and speaker, in order. Word and archive edits are seen only through the
    words revision (``set_word``, ``set_words``, in-place word assignment); a plain-list ``words``
    rewritten with ``model_copy(update=)`` is not. ``held`` keeps the transcript objects alive so
    their ids cannot be reused while the key exists; it is excluded from equality and hashing.
    """

    revision: int
    transcripts: tuple[tuple[int, str, str | None], ...]
    tracks: tuple[tuple[str, str | None], ...]
    held: tuple[Transcript, ...] = field(compare=False, repr=False)


def combined_inputs_key(project: EpisodeProject) -> CombinedInputsKey:
    return CombinedInputsKey(
        revision=words_revision(),
        transcripts=tuple((id(t), t.track_id, t.source_id) for t in project.transcripts),
        tracks=tuple((tr.id, tr.speaker) for tr in project.tracks),
        held=tuple(project.transcripts),
    )


_DEFAULT_TRANSCRIPTION_ENGINE = TranscriptionEngine
_DEFAULT_MERGE_TRANSCRIPTS = TranscriptionEngine.merge_transcripts


def merge_transcripts_via_engine(
    project: EpisodeProject,
    *,
    defaults: EffectiveConfig,
    engine_cls: type[TranscriptionEngine] = TranscriptionEngine,
) -> CombinedTranscript:
    """Merge transcripts directly unless ``engine_cls`` or its merge hook is patched."""
    if (
        engine_cls is _DEFAULT_TRANSCRIPTION_ENGINE
        and engine_cls.merge_transcripts is _DEFAULT_MERGE_TRANSCRIPTS
    ):
        return merge_project_transcripts(project)
    return engine_cls(defaults=defaults).merge_transcripts(project)


def rebuild_combined(project: EpisodeProject, *, defaults: EffectiveConfig) -> None:
    project.combined_transcript = merge_transcripts_via_engine(
        project, defaults=defaults, engine_cls=TranscriptionEngine
    )


def rebuild_combined_if_inputs_moved(
    project: EpisodeProject, key_before: CombinedInputsKey, *, defaults: EffectiveConfig
) -> None:
    if (
        project.combined_transcript is None
        or not project.transcripts
        or combined_inputs_key(project) == key_before
    ):
        return
    merged = merge_transcripts_via_engine(
        project, defaults=defaults, engine_cls=TranscriptionEngine
    )
    if merged != project.combined_transcript:
        project.combined_transcript = merged


def apply_source_transcript_removes(
    project: EpisodeProject,
    removes_by_track: dict[str, list[tuple[float, float]]]
    | dict[TranscriptKey, list[tuple[float, float]]],
) -> None:
    """Archive words overlapping source-time removes; keep surviving times unchanged."""
    if not removes_by_track:
        return
    for key, ranges in removes_by_track.items():
        track_id, source_id = (key, None) if isinstance(key, str) else key
        tr = project.transcript_for_source(track_id, source_id)
        if not tr or not ranges:
            continue
        sorted_removes = sorted(ranges, key=lambda r: r[0])
        kept = []
        for ordinal, word in tr.active_words_with_ordinals():
            if overlaps_remove_range(word.start, word.end, sorted_removes):
                tr.archived_words.append(ArchivedTranscriptWord(ordinal=ordinal, word=word))
            else:
                kept.append(word)
        set_words(tr, kept)


def timeline_removes_to_source_ranges(
    clips: list[Clip],
    timeline_removes: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    """Map session timeline remove ranges to source-media ranges for one track."""
    if not clips:
        return []
    return [(float(s), float(e)) for s, e in map_timeline_spans_over_clips(clips, timeline_removes)]


def timeline_removes_by_transcript(
    project: EpisodeProject,
    clips: list[Clip],
    timeline_removes: list[tuple[float, float]],
) -> dict[TranscriptKey, list[tuple[float, float]]]:
    """Map removed clip material to the transcript for each recording."""
    ranges: dict[TranscriptKey, list[tuple[float, float]]] = {}
    for clip in clips:
        transcript = project.transcript_for_source(clip.track_id, clip.source_id)
        if transcript is None:
            continue
        key = (transcript.track_id, transcript.source_id)
        for timeline_span in timeline_removes:
            spans = map_timeline_spans_over_clips([clip], [timeline_span], merge_gap=SPAN_EPS_S)
            if spans:
                ranges.setdefault(key, []).extend(
                    (float(start), float(end)) for start, end in spans
                )
    return ranges


def restore_archived_words(project: EpisodeProject, track_ids: set[str]) -> None:
    """Restore archived words only when their entire source span is playable again."""
    for transcript in project.transcripts:
        if transcript.track_id not in track_ids or not transcript.archived_words:
            continue
        coverage = merge_intervals(
            [
                (start, end)
                for clip in project.clips
                if clip.track_id == transcript.track_id
                and project.transcript_for_source(clip.track_id, clip.source_id) is transcript
                for start, end, _ in clip.virtual_pieces()
            ],
            gap=1e-9,
        )
        restored: list[ArchivedTranscriptWord] = []
        remaining: list[ArchivedTranscriptWord] = []
        for archived in transcript.archived_words:
            word = archived.word
            word_start, word_end = word_source_span(word.start, word.end)
            if any(
                start <= word_start + 1e-9 and end >= word_end - 1e-9 for start, end in coverage
            ):
                restored.append(archived)
            else:
                remaining.append(archived)
        if restored:
            set_words(
                transcript,
                [
                    word
                    for _, word in sorted(
                        [
                            *transcript.active_words_with_ordinals(),
                            *((entry.ordinal, entry.word) for entry in restored),
                        ],
                        key=lambda item: (item[1].start, item[0]),
                    )
                ],
            )
            transcript.archived_words = remaining


def apply_batch_transcript_removes(
    project: EpisodeProject,
    removes: list[tuple[float, float]],
    clips_by_track: Mapping[str, list[Clip]],
) -> None:
    """Archive the words under timeline ``removes`` of each lane's pre-edit clips.

    Word times stay in source media coordinates.
    """
    removes_by_track: dict[TranscriptKey, list[tuple[float, float]]] = {}
    for clips in clips_by_track.values():
        for key, ranges in timeline_removes_by_transcript(project, clips, removes).items():
            removes_by_track.setdefault(key, []).extend(ranges)
    apply_source_transcript_removes(project, removes_by_track)
