"""Register one copied keeper on the project read under the lock."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any

from podcast_mcp.edits.insert_anchor import capture_insert_anchor, capture_range_anchors
from podcast_mcp.edits.record_placement import (
    ClipSpan,
    TakeSource,
    add_recovered_clips,
    place_take_clips,
    upsert_source,
)
from podcast_mcp.edits.session_suggestions import (
    ensure_session_suggestion,
    session_suggestion_for,
    session_suggestion_id,
    upsert_staged_take,
)
from podcast_mcp.engines.track_ids import slug_track_id
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    InsertAnchor,
    RecordSessionRecord,
    SessionSuggestion,
    StagedTake,
)
from podcast_mcp.services.record.landing_errors import (
    RecordLandingError,
    SessionSuggestionClosedError,
)
from podcast_mcp.services.record.landing_math import (
    clip_timeline_s,
    on_record_spans,
    record_session_number,
    record_source_prefix,
    session_numbered,
)
from podcast_mcp.services.record.landing_plan import PlacedMedia
from podcast_mcp.services.record.landing_rollback import PriorRegistration, capture_prior
from podcast_mcp.services.record.state import (
    InsertTarget,
    ReplaceTarget,
    SessionTarget,
    TakeState,
)
from podcast_mcp.services.record.track_match import TrackMatch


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


def unique_recovered_source_id(project: EpisodeProject, base_source_id: str) -> str:
    if project.source_by_id(base_source_id) is None:
        return base_source_id
    candidate = f"{base_source_id}-recovered"
    suffix = 2
    while project.source_by_id(candidate) is not None:
        candidate = f"{base_source_id}-recovered-{suffix}"
        suffix += 1
    return candidate


def non_overlapping_track(
    project: EpisodeProject,
    base_track_id: str,
    base_label: str,
    *,
    spans: Sequence[ClipSpan],
) -> tuple[str, str]:
    def overlaps(tid: str) -> bool:
        return any(c.track_id == tid and overlaps_spans(c, spans) for c in project.clips)

    if not overlaps(base_track_id):
        return base_track_id, base_label
    candidate = f"{base_track_id}_recovered"
    label = f"{base_label} (recovered)"
    suffix = 2
    while overlaps(candidate):
        candidate = f"{base_track_id}_recovered_{suffix}"
        label = f"{base_label} (recovered {suffix})"
        suffix += 1
    return candidate, label


def track_for(matches: Mapping[str, TrackMatch], item: Mapping[str, Any]) -> tuple[str, str]:
    """The track id and label a copied item lands on: matched by name, else a fresh track."""
    pid = str(item["participant_id"])
    match = matches.get(pid)
    if match is None:
        return slug_track_id(pid), str(item["label"])
    return match.track_id, match.track_label


def closed_message(suggestion: SessionSuggestion) -> str:
    return (
        f"Session {suggestion.session_number} was {suggestion.status}, so it takes no more "
        "recordings. Record again as a new session."
    )


def number_session(project: EpisodeProject, session_id: str, target: SessionTarget) -> int:
    """The session's number, stored in ``record_sessions`` the first time it is asked for."""
    number = record_session_number(project, session_id)
    if not session_numbered(project, session_id):
        project.editorial.record_sessions.append(
            RecordSessionRecord(session_id=session_id, number=number, target_kind=target.kind)
        )
    return number


def proposed_suggestion(
    project: EpisodeProject, session_id: str, number: int, target: SessionTarget
) -> SessionSuggestion:
    suggestion_id = session_suggestion_id(session_id)
    if isinstance(target, InsertTarget):
        return SessionSuggestion(
            id=suggestion_id,
            kind="insert",
            session_id=session_id,
            session_number=number,
            at_sec=target.at_sec,
            anchor=capture_insert_anchor(project, target.at_sec),
        )
    if isinstance(target, ReplaceTarget):
        anchor, end_anchor = capture_range_anchors(
            project, target.from_sec, target.to_sec, list(target.track_ids)
        )
        return SessionSuggestion(
            id=suggestion_id,
            kind="replace",
            session_id=session_id,
            session_number=number,
            from_sec=target.from_sec,
            to_sec=target.to_sec,
            track_ids=list(target.track_ids),
            anchor=anchor,
            end_anchor=end_anchor,
        )
    raise RecordLandingError(f"a {target.kind} session cannot be staged")


def stage_keeper(
    project: EpisodeProject,
    item: Mapping[str, Any],
    placed: PlacedMedia,
    *,
    track_id: str,
    session_id: str,
    target: SessionTarget,
    landed_before: bool,
    history_params: dict[str, Any],
    refuse_anchor: Callable[[EpisodeProject, InsertAnchor | None], None],
) -> None:
    source_id = str(item["source_id"])
    rel = str(item["rel"])
    prior = capture_prior(project, track_id=track_id, source_id=source_id, rel=rel, room_tone=False)
    upsert_source(
        project,
        source_id=source_id,
        rel=rel,
        speaker=str(item["label"]),
        duration_s=float(item["duration_s"]),
        sample_rate=int(item["sample_rate"]),
        channels=int(item["channels"]),
        clipping_regions=item["clipping"],
        clipping_truncated=bool(item["clipping_truncated"]),
    )
    number = number_session(project, session_id, target)
    history_params.update(session_number=number, session_first=not landed_before)
    suggestion = session_suggestion_for(project, session_id)
    if suggestion is None:
        proposed = proposed_suggestion(project, session_id, number, target)
        refuse_anchor(project, proposed.anchor)
        suggestion = ensure_session_suggestion(project, proposed)
    elif suggestion.status != "pending":
        raise SessionSuggestionClosedError(closed_message(suggestion))
    on_record_s = item["spans"][0].duration_s
    upsert_staged_take(
        suggestion,
        StagedTake(
            take_index=int(item["take_index"]),
            track_id=track_id,
            track_label=str(item["label"]),
            segment_index=int(item["segment_index"]),
            source_id=source_id,
            offset_s=float(item["staged_offset_s"]),
            duration_s=on_record_s,
        ),
    )
    placed.accepted.append({**item, "prior": prior})
    placed.staged.append(
        {
            "suggestion_id": suggestion.id,
            "track_id": track_id,
            "source_id": source_id,
            "participant_id": item["participant_id"],
            "take_index": item["take_index"],
            "segment_index": item["segment_index"],
            "offset_s": float(item["staged_offset_s"]),
            "duration_s": on_record_s,
            "raw_path": rel,
        }
    )


def _take_source(item: Mapping[str, Any], source_id: str) -> TakeSource:
    return TakeSource(
        source_id=source_id,
        rel=str(item["rel"]),
        duration_s=float(item["duration_s"]),
        sample_rate=int(item["sample_rate"]),
        channels=int(item["channels"]),
        clipping_regions=item["clipping"],
        clipping_truncated=bool(item["clipping_truncated"]),
    )


def _record_placed_clip(
    placed: PlacedMedia,
    item: Mapping[str, Any],
    clips: Sequence[Clip],
    *,
    track_id: str,
    source_id: str,
    prior: PriorRegistration,
) -> None:
    placed.touched.add(track_id)
    placed.accepted.append({**item, "source_id": source_id, "prior": prior})
    placed.clips.extend(
        {
            "clip_id": clip.id,
            "track_id": track_id,
            "source_id": source_id,
            "participant_id": item["participant_id"],
            "take_index": item["take_index"],
            "segment_index": item["segment_index"],
            "timeline_start": clip.timeline_start,
            "duration_s": clip.source_end - clip.source_start,
            "raw_path": str(item["rel"]),
        }
        for clip in clips
    )


def add_recovered_keeper(
    project: EpisodeProject,
    item: Mapping[str, Any],
    placed: PlacedMedia,
    *,
    track_id: str,
) -> None:
    rel = str(item["rel"])
    dest_source_id = unique_recovered_source_id(project, str(item["source_id"]))
    dest_track_id, dest_label = non_overlapping_track(
        project,
        track_id,
        str(item["label"]),
        spans=item["spans"],
    )
    prior = capture_prior(
        project,
        track_id=dest_track_id,
        source_id=dest_source_id,
        rel=rel,
        room_tone=False,
    )
    clips = add_recovered_clips(
        project,
        track_id=dest_track_id,
        label=dest_label,
        source=_take_source(item, dest_source_id),
        spans=item["spans"],
    )
    _record_placed_clip(
        placed, item, clips, track_id=dest_track_id, source_id=dest_source_id, prior=prior
    )


def remove_replaced_clips(
    project: EpisodeProject,
    item: Mapping[str, Any],
    placed: PlacedMedia,
    *,
    session_id: str,
    initial_clip_ids: Collection[str],
) -> set[str]:
    source_id = str(item["source_id"])
    replaced_rels: set[str] = set()
    prefix_tp = (
        f"{record_source_prefix(session_id)}{int(item['take_index'])}-{item['participant_id']}-"
    )
    removed_clips = [
        c
        for c in project.clips
        if c.id in initial_clip_ids
        and (c.source_id or "").startswith(prefix_tp)
        and (c.source_id == source_id or overlaps_spans(c, item["spans"]))
    ]
    if removed_clips:
        removed_ids = {c.id for c in removed_clips}
        placed.touched.update(c.track_id for c in removed_clips)
        project.clips = [c for c in project.clips if c.id not in removed_ids]
        still_used = {c.source_id for c in project.clips if c.source_id}
        removed_source_ids = {
            c.source_id for c in removed_clips if c.source_id and c.source_id not in still_used
        }
        for src in project.sources:
            if src.id in removed_source_ids:
                replaced_rels.add(src.path)
        project.sources = [
            s for s in project.sources if s.id not in removed_source_ids or s.id == source_id
        ]
    return replaced_rels


def place_keeper(
    project: EpisodeProject,
    item: Mapping[str, Any],
    placed: PlacedMedia,
    *,
    track_id: str,
    replaced_rels: Collection[str],
) -> None:
    source_id = str(item["source_id"])
    rel = str(item["rel"])
    prior = capture_prior(project, track_id=track_id, source_id=source_id, rel=rel, room_tone=False)
    previous_rel = prior.source.path if prior.source is not None else None
    track_now = project.track_by_id(track_id)
    if (
        previous_rel is None
        and track_now is not None
        and track_now.media is not None
        and track_now.media.path in replaced_rels
    ):
        previous_rel = track_now.media.path
    clips = place_take_clips(
        project,
        track_id=track_id,
        label=str(item["label"]),
        source=_take_source(item, source_id),
        spans=item["spans"],
        previous_rel=previous_rel,
    )
    _record_placed_clip(placed, item, clips, track_id=track_id, source_id=source_id, prior=prior)
