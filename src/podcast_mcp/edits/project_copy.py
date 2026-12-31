from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from typing import Any, TypeVar

from pydantic import BaseModel

from podcast_mcp.engines.clips_ops import shell_copy_clip
from podcast_mcp.models import Clip, EpisodeProject, SourceRecording
from podcast_mcp.models.editorial import EditorialSection, ReviewSection
from podcast_mcp.models.episode import ProjectMeta
from podcast_mcp.models.timeline import TimelineSection
from podcast_mcp.models.transcript import TranscriptsSection, TranscriptWords

_M = TypeVar("_M", bound=BaseModel)


def _replaced(model: _M, **fields: Any) -> _M:
    """A shallow copy with ``fields`` swapped in, leaving ``model_fields_set`` as it was.

    ``model_copy(update=...)`` marks every updated field as set, which changes
    ``exclude_unset`` dumps; a deep copy does not.
    """
    copied = model.model_copy()
    copied.__dict__.update(fields)
    return copied


def _shared(section: Any) -> Any:
    return section


def with_clips(project: EpisodeProject, clips: list[Clip]) -> EpisodeProject:
    """``project`` as it is with these ``clips`` only, for reading."""
    return _replaced(project, timeline=_replaced(project.timeline, clips=clips))


def _sources_copy(sources: list[SourceRecording]) -> list[SourceRecording]:
    return list(sources)


def _meta_copy(meta: ProjectMeta) -> ProjectMeta:
    alignment = meta.ingest_alignment
    return _replaced(meta, ingest_alignment=None if alignment is None else dict(alignment))


def timeline_copy(timeline: TimelineSection) -> TimelineSection:
    return _replaced(
        timeline,
        tracks=[track.model_copy(deep=True) for track in timeline.tracks],
        clips=[shell_copy_clip(clip) for clip in timeline.clips],
    )


def _editorial_copy(editorial: EditorialSection) -> EditorialSection:
    return _replaced(
        editorial,
        # shallow copies: _apply_auto_removes rewrites the decisions it applied after the cut
        edit_decisions=[decision.model_copy() for decision in editorial.edit_decisions],
        edit_log=list(editorial.edit_log),
        chapters=list(editorial.chapters),
        deliver_skip=list(editorial.deliver_skip),
    )


def _transcripts_copy(section: TranscriptsSection) -> TranscriptsSection:
    return _replaced(
        section,
        per_track=[
            _replaced(
                transcript,
                words=(
                    transcript.words.copy_preserving_memo()
                    if isinstance(transcript.words, TranscriptWords)
                    else copy.copy(transcript.words)
                ),
                archived_words=list(transcript.archived_words),
            )
            for transcript in section.per_track
        ],
    )


def _review_copy(review: ReviewSection) -> ReviewSection:
    return _replaced(review, comments=list(review.comments))


# Every project field needs a row; tests/test_cut_copy.py checks the table against the model.
SECTION_COPIES: Mapping[str, Callable[[Any], Any]] = {
    "version": _shared,
    "meta": _meta_copy,  # a manual clip's split adds ingest_alignment entries
    "sources": _sources_copy,  # a long room-tone fill registers its synthesised source
    "timeline": timeline_copy,  # clips and tracks are edited in place
    "editorial": _editorial_copy,  # edit_log appends, chapters are replaced
    "transcript_data": _transcripts_copy,  # words are replaced, archived words appended
    "mix": _shared,  # a ripple swaps in a new section, it never writes this one
    "render": _shared,
    "social": _shared,
    "feed": _shared,
    "review": _review_copy,  # comments are replaced; versions are never written
    "history": _shared,
    "document_sync": _shared,
    "storage": _shared,
    "setup": _shared,  # writers replace it
}


def cut_copy(project: EpisodeProject) -> EpisodeProject:
    """A private copy of ``project`` for one cut that copies only what a cut writes.

    Sections a cut never writes, and the word and archive-entry objects (a cut archives
    and rebuilds words but never changes one), are shared with ``project``. Precondition:
    nothing writes a word of ``project`` in place while the copy or any copy of it is in
    use, because the words are shared with every one of them.
    """
    return _replaced(
        project,
        **{
            name: SECTION_COPIES[name](getattr(project, name))
            for name in type(project).model_fields
        },
    )


def adopt_cut_copy(
    target: EpisodeProject, made: EpisodeProject, *, share_made: bool = False
) -> None:
    """Put a finished :func:`cut_copy` into ``target`` in place, so holders of ``target`` see it.

    ``project.merge.adopt_project_state`` for a cut: changed sections are copied the way
    ``cut_copy`` copies them, not deeply, since the two already share their words. A caller
    may keep reading ``made`` and the cut's report, but must not write to its words, nor to
    the lists and dicts inside the report: ``target``'s edit log may hold the same ones. When
    ``share_made`` is true, the caller is discarding ``made``, so sections created by
    ``cut_copy`` can be moved onto ``target`` without another full copy.
    """
    for name in type(target).model_fields:
        value = getattr(made, name)
        current = getattr(target, name)
        if current is not value and current != value:
            setattr(target, name, value if share_made else SECTION_COPIES[name](value))
    target._timeline_moves = made._timeline_moves
