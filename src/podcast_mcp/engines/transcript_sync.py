"""Keep per-track transcripts consistent with clip edits.

Invariant: ``TranscriptWord.start/end`` are ALWAYS source-media seconds.
Edits archive words whose source material was removed; surviving words are never
shifted or remapped. Consumers that need timeline positions map through
``podcast_mcp.engines.session_timeline.SessionTimeline`` at read time.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.ranges import SPAN_EPS_S, clamp_spans, overlaps_remove_range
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
    TranscriptWord,
)
from podcast_mcp.models.words_revision import set_words
from podcast_mcp.util.intervals import merge_intervals

MergeWord = tuple[float, float, str, bool]
MergeTranscript = tuple[str, str | None, str, tuple[MergeWord, ...]]


@dataclass(frozen=True, slots=True)
class CombinedInputsKey:
    """Immutable values read by the combined merge, not a global dirty flag."""

    transcripts: tuple[MergeTranscript, ...]


def _merge_word_values(transcript: Transcript) -> tuple[MergeWord, ...]:
    return transcript.memoize_words(
        "combined.semantic_inputs",
        lambda: tuple((w.start, w.end, w.text, w.suppressed) for w in transcript.words),
    )


def combined_inputs_key(project: EpisodeProject) -> CombinedInputsKey:
    speakers = {track.id: track.speaker or track.id for track in project.tracks}
    return CombinedInputsKey(
        transcripts=tuple(
            (
                t.track_id,
                t.source_id,
                speakers.get(t.track_id, t.track_id),
                _merge_word_values(t),
            )
            for t in project.transcripts
        ),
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
        or (not project.transcripts and not key_before.transcripts)
        or combined_inputs_key(project) == key_before
    ):
        return
    merged = merge_transcripts_via_engine(
        project, defaults=defaults, engine_cls=TranscriptionEngine
    )
    if merged != project.combined_transcript:
        project.combined_transcript = merged


def _heard_spans(project: EpisodeProject, transcript: Transcript) -> list[tuple[float, float]]:
    """The parts of the transcript's recording that its clips play."""
    return merge_intervals(
        [
            (start, end)
            for clip in project.clips
            if clip.track_id == transcript.track_id
            and project.transcript_for_source(clip.track_id, clip.source_id) is transcript
            for start, end, _ in clip.virtual_pieces()
        ],
        gap=1e-9,
    )


def _mostly_heard(word: TranscriptWord, heard: list[tuple[float, float]]) -> bool:
    """Whether more than half of ``word`` plays."""
    start, end = word_source_span(word.start, word.end)
    return 2 * sum(hi - lo for lo, hi in clamp_spans(heard, start, end)) > end - start


def apply_source_transcript_removes(
    project: EpisodeProject,
    removes_by_track: dict[str, list[tuple[float, float]]]
    | dict[TranscriptKey, list[tuple[float, float]]],
    *,
    edited_track_ids: Collection[str] | None = None,
) -> None:
    """Archive words overlapping source-time removes; keep surviving times unchanged.

    With ``edited_track_ids``, the tracks whose speech the cut means to remove, a word of
    any other track that only lost an edge is still heard. It stays while more than half of
    it plays on the project's clips, which are already cut.
    """
    if not removes_by_track:
        return
    for key, ranges in removes_by_track.items():
        track_id, source_id = (key, None) if isinstance(key, str) else key
        tr = project.transcript_for_source(track_id, source_id)
        if not tr or not ranges:
            continue
        sorted_removes = sorted(ranges, key=lambda r: r[0])
        bystander = edited_track_ids is not None and track_id not in edited_track_ids
        heard = _heard_spans(project, tr) if bystander else []
        kept = []
        for ordinal, word in tr.active_words_with_ordinals():
            if overlaps_remove_range(word.start, word.end, sorted_removes) and not (
                bystander and _mostly_heard(word, heard)
            ):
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


def archived_words_now_heard(
    project: EpisodeProject, track_ids: set[str]
) -> set[tuple[TranscriptKey, int]]:
    """The archived words, by transcript and ordinal, of which more than half plays."""
    return {
        ((tr.track_id, tr.source_id), entry.ordinal)
        for tr in project.transcripts
        if tr.track_id in track_ids and tr.archived_words
        for heard in [_heard_spans(project, tr)]
        for entry in tr.archived_words
        if _mostly_heard(entry.word, heard)
    }


def restore_archived_words(
    project: EpisodeProject,
    track_ids: set[str],
    *,
    heard_before: set[tuple[TranscriptKey, int]] | None = None,
) -> None:
    """Restore archived words only when their entire source span is playable again.

    With ``heard_before``, the :func:`archived_words_now_heard` from before a cut's audio
    came back, a word that is only now heard returns too. An earlier cut took its edge.
    """
    back: set[tuple[TranscriptKey, int]] = set()
    if heard_before is not None:
        back = archived_words_now_heard(project, track_ids) - heard_before
    for transcript in project.transcripts:
        if transcript.track_id not in track_ids or not transcript.archived_words:
            continue
        coverage = _heard_spans(project, transcript)
        restored: list[ArchivedTranscriptWord] = []
        remaining: list[ArchivedTranscriptWord] = []
        for archived in transcript.archived_words:
            word = archived.word
            word_start, word_end = word_source_span(word.start, word.end)
            if ((transcript.track_id, transcript.source_id), archived.ordinal) in back or any(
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
    *,
    edited_track_ids: Collection[str] | None = None,
) -> None:
    """Archive the words under timeline ``removes`` of each lane's pre-edit clips.

    Word times stay in source media coordinates. ``edited_track_ids`` as in
    :func:`apply_source_transcript_removes`.
    """
    removes_by_track: dict[TranscriptKey, list[tuple[float, float]]] = {}
    for clips in clips_by_track.values():
        for key, ranges in timeline_removes_by_transcript(project, clips, removes).items():
            removes_by_track.setdefault(key, []).extend(ranges)
    apply_source_transcript_removes(project, removes_by_track, edited_track_ids=edited_track_ids)
