"""Lazy service-facade re-exports of domain projection helpers for view assembly (#6492)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from podcast_mcp.util.lazy_exports import resolve_export

if TYPE_CHECKING:
    from podcast_mcp.edits.comments import comments_for_view
    from podcast_mcp.edits.range_target import range_media_seal
    from podcast_mcp.edits.speaker_split import split_for_track, split_lane_audio_sec
    from podcast_mcp.edits.timeline_span import map_source_span_fields, timeline_span_dicts
    from podcast_mcp.edits.transcript_search import combined_transcript_dict
    from podcast_mcp.engines.clips_ops import clips_for_track
    from podcast_mcp.engines.play_audit import premix_hash_path, premix_path, stem_hash_path
    from podcast_mcp.engines.session_timeline import (
        SessionTimeline,
        SourceSpanMapper,
        word_source_span,
    )
    from podcast_mcp.engines.timeline_render import timeline_duration_sec
    from podcast_mcp.engines.utterance_runs import (
        TrackWordSummary,
        covered_word_ordinals,
        shown_runs,
        track_word_summary,
        utterance_speaker,
        utterance_text,
        word_in_source_window,
    )

__all__ = [
    "SessionTimeline",
    "SourceSpanMapper",
    "TrackWordSummary",
    "clips_for_track",
    "combined_transcript_dict",
    "comments_for_view",
    "covered_word_ordinals",
    "map_source_span_fields",
    "premix_hash_path",
    "premix_path",
    "range_media_seal",
    "shown_runs",
    "split_for_track",
    "split_lane_audio_sec",
    "stem_hash_path",
    "timeline_duration_sec",
    "timeline_span_dicts",
    "track_word_summary",
    "utterance_speaker",
    "utterance_text",
    "word_in_source_window",
    "word_source_span",
]

_MODULE_BY_NAME: dict[str, str] = {
    "SessionTimeline": "engines.session_timeline",
    "SourceSpanMapper": "engines.session_timeline",
    "TrackWordSummary": "engines.utterance_runs",
    "clips_for_track": "engines.clips_ops",
    "combined_transcript_dict": "edits.transcript_search",
    "comments_for_view": "edits.comments",
    "covered_word_ordinals": "engines.utterance_runs",
    "map_source_span_fields": "edits.timeline_span",
    "premix_hash_path": "engines.play_audit",
    "premix_path": "engines.play_audit",
    "range_media_seal": "edits.range_target",
    "shown_runs": "engines.utterance_runs",
    "split_for_track": "edits.speaker_split",
    "split_lane_audio_sec": "edits.speaker_split",
    "stem_hash_path": "engines.play_audit",
    "timeline_duration_sec": "engines.timeline_render",
    "timeline_span_dicts": "edits.timeline_span",
    "track_word_summary": "engines.utterance_runs",
    "utterance_speaker": "engines.utterance_runs",
    "utterance_text": "engines.utterance_runs",
    "word_in_source_window": "engines.utterance_runs",
    "word_source_span": "engines.session_timeline",
}


def __getattr__(name: str) -> object:
    return resolve_export(name, package="podcast_mcp", namespace=globals(), modules=_MODULE_BY_NAME)
