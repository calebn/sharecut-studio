"""Which parts of a take go where, and whether the timeline already holds them."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from typing import Any, Literal, NamedTuple

from podcast_mcp.edits.record_placement import ClipSpan
from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.services.record.landing_math import (
    clip_timeline_s,
    on_record_spans,
    record_source_prefix,
)
from podcast_mcp.services.record.state import TakeState


def clip_overlaps_window(clip: Any, timeline_s: float, duration_s: float) -> bool:
    clip_dur = max(0.0, float(clip.source_end) - float(clip.source_start))
    clip_end = float(clip.timeline_start) + clip_dur
    return (
        float(clip.timeline_start) < timeline_s + duration_s - 1e-3 and clip_end > timeline_s + 1e-3
    )


def overlaps_spans(clip: Any, spans: Sequence[ClipSpan]) -> bool:
    return any(clip_overlaps_window(clip, s.timeline_start, s.duration_s) for s in spans)


def clip_spans_for(
    takes: Sequence[TakeState], take_index: int, join_offset_ms: int, take_offset_s: float
) -> Callable[[float], list[ClipSpan]]:
    take = next((row for row in takes if row.take_index == take_index), None)

    def spans(duration_s: float) -> list[ClipSpan]:
        return [
            ClipSpan(
                span.source_start_s,
                span.source_end_s,
                clip_timeline_s(take_offset_s, span.recording_ms),
            )
            for span in on_record_spans(take, join_offset_ms, duration_s)
        ]

    return spans


def clip_holds(clip: Clip, span: ClipSpan, track_id: str) -> bool:
    return (
        clip.track_id == track_id
        and abs(float(clip.source_start) - span.source_start) <= 1e-3
        and abs(float(clip.source_end) - span.source_end) <= 1e-3
        and abs(float(clip.timeline_start) - span.timeline_start) <= 1e-3
    )


class ArrivedFile(NamedTuple):
    """A copied file that asks for its place: whose it is, and which bytes it has."""

    session_id: str
    take_index: int
    participant_id: str
    source_id: str
    same_bytes: bool
    was_land_failed: bool
    duration_s: float
    spans_for: Callable[[float], Sequence[ClipSpan]]


def detect_partial_conflict(
    project: EpisodeProject,
    file: ArrivedFile,
    *,
    target_track_id: str,
    existing_clip_ids: Collection[str] | None = None,
) -> Literal["none", "duplicate", "partial_already_placed"]:
    source_id, spans_for, duration_s = file.source_id, file.spans_for, file.duration_s
    pool = (
        project.clips
        if existing_clip_ids is None
        else [c for c in project.clips if c.id in existing_clip_ids]
    )
    same_source_clips = sorted(
        (c for c in pool if c.source_id == source_id), key=lambda c: float(c.source_start)
    )
    if same_source_clips:
        src = project.source_by_id(source_id)
        registered_s = src.duration_sec if src is not None else None
        spans = spans_for(registered_s if registered_s is not None else duration_s)
        edited = len(same_source_clips) != len(spans) or not all(
            clip_holds(clip, span, target_track_id)
            for clip, span in zip(same_source_clips, spans, strict=False)
        )
        if file.same_bytes:
            if not file.was_land_failed and not edited:
                return "duplicate"
            return "partial_already_placed" if edited else "none"
        if edited:
            return "partial_already_placed"
        if (
            src is not None
            and src.duration_sec is not None
            and abs(float(src.duration_sec) - duration_s) > 0.05
        ):
            return "partial_already_placed"
        return "none"
    prefix_tp = f"{record_source_prefix(file.session_id)}{file.take_index}-{file.participant_id}-"
    spans = spans_for(duration_s)
    for clip in pool:
        if (clip.source_id or "").startswith(prefix_tp) and overlaps_spans(clip, spans):
            return "partial_already_placed"
    return "none"
