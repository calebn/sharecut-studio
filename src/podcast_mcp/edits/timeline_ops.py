"""Core delete/trim timeline mutations and facade re-exports for ``edits/timeline_*``."""

from __future__ import annotations

from typing import Any, cast

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.comment_anchors import sync_comments_after_punch
from podcast_mcp.edits.comment_remap import (
    follow_trim,
    remap_review_anchors_for_cuts,
)
from podcast_mcp.edits.cut_speech import cut_speech_params
from podcast_mcp.edits.edit_log import archive_timeline_op, seam_source_by_track
from podcast_mcp.edits.envelope_ripple import capture_levels
from podcast_mcp.edits.inaudible_cuts import optimize_timeline_cut_range
from podcast_mcp.edits.overlay_sound_levels import sound_lanes, still_curves
from podcast_mcp.edits.paste_values import PasteRejectedError
from podcast_mcp.edits.pause_excess import played_pauses
from podcast_mcp.edits.reinsert import AnchorsHeld, capture_anchors, capture_seams
from podcast_mcp.edits.ripple import (
    RippledSpan,
    RippleRemoval,
    TrackExtent,
    TrimPlan,
    apply_trim_geometry,
    ripple_remove_clips,
    ripple_track_ids,
    segment_lanes,
)
from podcast_mcp.edits.seam_checks import silent_beside
from podcast_mcp.edits.timeline_clip_ops import (
    _AppliedFade,
    _checked_gain_db,
    _write_clip_fade,
    list_clips,
    move_clips,
    roll_clip_join,
    set_clip_fade,
    set_clip_gain,
    set_clips_fade,
    set_clips_gain,
    split_clip,
    split_clips_at,
)
from podcast_mcp.edits.timeline_room_tone import (
    LaneSample,
    LaneUnavailable,
    LaneWithoutPlayback,
    PauseEdgeFade,
    RoomTonePad,
    _edge_on_timeline,
    _pad_samples,
    _project_pad_lane,
    _tiled_fill_clips,
    bind_pause_effects,
    fill_with_room_tone,
    insert_bound_room_tone_pad,
    insert_room_tone_pad,
    mute_room_tone_fill,
    room_tone_pad,
)
from podcast_mcp.edits.timeline_segments import (
    _clips_from_paste,
    _moved_pieces,
    _moved_summary,
    _paste_source_limit,
    copy_segment,
    duplicate_segment,
    insert_gap,
    move_by_text,
    move_segment,
    paste_segment,
    phrase_on_timeline,
)
from podcast_mcp.engines.clips_ops import (
    clips_for_track,
    punch_timeline_range_from_clips,
    set_track_clips,
    update_timeline_duration,
)
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.transcript_sync import (
    apply_batch_transcript_removes,
    apply_source_transcript_removes,
    timeline_removes_by_transcript,
    words_follow_clips,
)
from podcast_mcp.models import (
    Clip,
    CutSpeech,
    EditMode,
    EpisodeProject,
    ReinsertClips,
)
from podcast_mcp.util.change_summary import change_summary
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError
from podcast_mcp.util.tracks import dialogue_track_ids

DEFAULT_SHORTEN_GAP_SEC = 0.35

__all__ = [
    "DEFAULT_SHORTEN_GAP_SEC",
    "LaneSample",
    "LaneUnavailable",
    "LaneWithoutPlayback",
    "PasteRejectedError",
    "PauseEdgeFade",
    "RoomTonePad",
    "_AppliedFade",
    "_checked_gain_db",
    "_clips_by_id",
    "_clips_from_paste",
    "_edge_on_timeline",
    "_moved_pieces",
    "_moved_summary",
    "_optimized_ripple_span",
    "_pad_samples",
    "_paste_source_limit",
    "_project_pad_lane",
    "_tiled_fill_clips",
    "_write_clip_fade",
    "_write_punch_delete",
    "_write_punch_delete_clips",
    "_write_punch_delete_range",
    "_write_ripple_delete",
    "_write_ripple_delete_clips",
    "_write_trim_clip_edge",
    "bind_pause_effects",
    "change_summary",
    "copy_segment",
    "duplicate_segment",
    "fill_with_room_tone",
    "insert_bound_room_tone_pad",
    "insert_gap",
    "insert_room_tone_pad",
    "list_clips",
    "move_by_text",
    "move_clips",
    "move_segment",
    "mute_room_tone_fill",
    "optimize_timeline_cut_range",
    "paste_segment",
    "phrase_on_timeline",
    "plan_delete_clips",
    "plan_ripple_delete",
    "plan_ripple_delete_text",
    "plan_shorten_word_gaps",
    "ripple_delete_range",
    "roll_clip_join",
    "room_tone_pad",
    "set_clip_fade",
    "set_clip_gain",
    "set_clips_fade",
    "set_clips_gain",
    "split_clip",
    "split_clips_at",
]


def _optimized_ripple_span(
    project: EpisodeProject,
    timeline_start: float,
    timeline_end: float,
    use_inaudible_opt: bool | None,
    *,
    defaults: EffectiveConfig,
    timeline: SessionTimeline | None = None,
) -> tuple[float, float]:
    """The median of each dialogue track's inaudible-optimized bounds for one cut."""
    opts = [
        optimize_timeline_cut_range(
            project,
            tid,
            timeline_start,
            timeline_end,
            force_enabled=use_inaudible_opt,
            timeline=timeline,
            defaults=defaults,
        )
        for tid in dialogue_track_ids(project)
    ]
    if not opts:
        return timeline_start, timeline_end
    starts, ends = sorted(o.start for o in opts), sorted(o.end for o in opts)
    mid = len(opts) // 2
    return (starts[0], ends[-1]) if ends[mid] <= starts[mid] else (starts[mid], ends[mid])


def plan_ripple_delete(
    project: EpisodeProject,
    timeline_start: float,
    timeline_end: float,
    *,
    edited_track_ids: list[str] | tuple[str, ...] = (),
    use_inaudible_opt: bool | None = None,
    timeline: SessionTimeline | None = None,
    defaults: EffectiveConfig,
) -> RippleRemoval:
    """The span :func:`_write_ripple_delete` removes after inaudible optimization.

    ``edited_track_ids`` name whose speech the cut means to remove; the speech guard
    protects every other track's speech in the span.
    """
    if timeline_end <= timeline_start:
        raise CodedValueError(
            "timeline_end must be after timeline_start. Pick a timeline_end later than timeline_start.",
            code="range_end_before_start",
        )
    s, e = _optimized_ripple_span(
        project,
        timeline_start,
        timeline_end,
        use_inaudible_opt,
        defaults=defaults,
        timeline=timeline,
    )
    return RippleRemoval.of(
        [TrackExtent(tid, s, e) for tid in dict.fromkeys(edited_track_ids)], unselected=[(s, e)]
    )


def _write_ripple_delete(
    project: EpisodeProject,
    removal: RippleRemoval,
    *,
    record_log: bool = True,
    params: dict[str, Any] | None = None,
    cut_speech: CutSpeech | None = None,
    defaults: EffectiveConfig,
    remap_anchors: bool = True,
    restorable: bool = True,
    spans_out: list[RippledSpan] | None = None,
    pad_follows: bool = False,
) -> dict[str, Any]:
    """Ripple-remove ``removal`` on every :func:`ripple_track_ids` track.

    Spans apply latest first, each with its transcript archive, comment remap and
    (with ``record_log``) one applied-edit record carrying its :class:`ReinsertClips`
    inverse. ``spans_out`` receives every span in timeline order with the same inverse,
    so a caller that archives on its own (``record_log=False``) writes one record per
    span. The returned change summary echoes the first span's ``timeline_start``/
    ``timeline_end`` and ``per_track_source`` (``{track_id: [pre, post]}`` seam clocks
    from :func:`seam_source_by_track`). Add the key to any schema or typed output built
    over it. ``remap_anchors=False`` leaves comments and chapters where they are; that
    caller owns the anchors, so the cut has no inverse unless ``restorable`` and
    ``remap_anchors`` both hold. The combined transcript is left to the commit hook
    (``ws.mutate`` or a pipeline step).
    """
    tracks = ripple_track_ids(project, removal.edited_track_ids)
    spoken = dialogue_track_ids(project)
    done: list[RippledSpan] = []
    for start, end in reversed(removal.spans):
        bounds = [(start, end)]
        held = AnchorsHeld.of(project)
        segments = segment_lanes(project)
        beside = {tid: tid in tracks for tid in segments}
        beds = [tid for tid in tracks if tid not in spoken and not segments.get(tid)]
        levels = capture_levels(project, start, end, {*tracks, *sound_lanes(project)})
        still = still_curves(project, tracks)
        clips_before = ripple_remove_clips(project, bounds, tracks, defaults=defaults)
        apply_batch_transcript_removes(
            project, bounds, clips_before, edited_track_ids=removal.named_in(start, end)
        )
        collapse = not pad_follows or start != removal.spans[0][0]
        if remap_anchors:
            remap_review_anchors_for_cuts(project, bounds, collapse=collapse, track_ids=tracks)
        per_track_source = seam_source_by_track(clips_before, start, end)
        inverse = None
        if restorable and remap_anchors:
            seams, edges = capture_seams(clips_before, project, start, end, defaults=defaults)
            inverse = ReinsertClips(
                duration_sec=end - start,
                tracks=seams,
                anchors=capture_anchors(project, held, start, end, collapse=collapse),
                edges=edges,
                levels=levels,
                still_curves=still,
            )
        done.append(
            RippledSpan(
                start,
                end,
                per_track_source,
                inverse,
                tuple(held.chapters),
                beside,
                silent_beside(clips_before, beds, start, end),
            )
        )
        if record_log:
            archive_timeline_op(
                project,
                operation="ripple_delete",
                track_ids=tracks,
                timeline_start=start,
                timeline_end=end,
                params={
                    **(params or {}),
                    **done[-1].params(),
                    **cut_speech_params(cut_speech),
                },
                inverse=inverse,
            )
    update_timeline_duration(project)
    spans = done[::-1]
    first = spans[0]
    if spans_out is not None:
        spans_out.extend(spans)
    return change_summary(
        project,
        operation="ripple_delete",
        affected_tracks=tracks,
        **{
            **(params or {}),
            "timeline_start": first.start,
            "timeline_end": first.end,
            "span_count": len(spans),
            "per_track_source": first.per_track_source,
            **cut_speech_params(cut_speech),
        },
    )


def ripple_delete_range(
    project: EpisodeProject,
    removal: RippleRemoval,
    *,
    record_log: bool = True,
    params: dict[str, Any] | None = None,
    cut_speech: CutSpeech | None = None,
    defaults: EffectiveConfig,
    remap_anchors: bool = False,
) -> dict[str, Any]:
    """Ripple-remove ``removal`` for a caller that remaps comments and rebuilds on its own."""
    return _write_ripple_delete(
        project,
        removal,
        record_log=record_log,
        params=params,
        cut_speech=cut_speech,
        defaults=defaults,
        remap_anchors=remap_anchors,
    )


def _write_punch_delete(
    project: EpisodeProject,
    track_id: str,
    timeline_start: float,
    timeline_end: float,
    *,
    record_log: bool = True,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Remove audio on one track only; leave a silence hole (no peer ripple).

    Like :func:`_write_ripple_delete`, the returned summary echoes the held
    ``timeline_start``/``timeline_end`` and ``per_track_source`` (seam clocks)
    even with ``record_log=False``.
    """
    clips_before = clips_for_track(project, track_id)
    updated = punch_timeline_range_from_clips(
        clips_before, timeline_start, timeline_end, defaults=defaults
    )
    set_track_clips(project, track_id, updated)

    removes_by_transcript = timeline_removes_by_transcript(
        project, clips_before, [(timeline_start, timeline_end)]
    )
    if removes_by_transcript:
        apply_source_transcript_removes(project, removes_by_transcript, edited_track_ids=[track_id])
    sync_comments_after_punch(project, timeline_start)
    update_timeline_duration(project)
    per_track_source = seam_source_by_track({track_id: clips_before}, timeline_start, timeline_end)
    if record_log:
        archive_timeline_op(
            project,
            operation="punch_delete",
            track_ids=[track_id],
            timeline_start=timeline_start,
            timeline_end=timeline_end,
            params={
                "use_inaudible_opt": False,
                "scope": "track",
                "per_track_source": per_track_source,
            },
        )
    return change_summary(
        project,
        operation="punch_delete",
        affected_tracks=[track_id],
        timeline_start=timeline_start,
        timeline_end=timeline_end,
        use_inaudible_opt=False,
        per_track_source=per_track_source,
    )


def plan_ripple_delete_text(
    project: EpisodeProject,
    query: str,
    *,
    at: float | None = None,
    use_inaudible_opt: bool | None = None,
    defaults: EffectiveConfig,
) -> RippleRemoval:
    """The ripple removal for one place where ``query`` is said, its speaker edited."""
    m = phrase_on_timeline(project, query, label="transcript", at=at)
    return plan_ripple_delete(
        project,
        cast(float, m.timeline_start),
        cast(float, m.timeline_end),
        edited_track_ids=[m.track_id],
        use_inaudible_opt=use_inaudible_opt,
        defaults=defaults,
    )


def _clips_by_id(project: EpisodeProject, clip_ids: list[str]) -> list[Clip]:
    if not clip_ids:
        raise CodedValueError(
            "clip_ids required. Pass at least one clip id.", code="clip_ids_required"
        )
    by_id = {c.id: c for c in project.clips}
    missing = [cid for cid in clip_ids if cid not in by_id]
    if missing:
        raise CodedKeyError(f"unknown clip_id(s): {missing}", code="clip_not_found")
    return [by_id[cid] for cid in clip_ids]


def plan_delete_clips(project: EpisodeProject, clip_ids: list[str]) -> RippleRemoval:
    """What a ripple delete of ``clip_ids`` removes; each clip selects only its own extent."""
    return RippleRemoval.of(
        TrackExtent(c.track_id, c.timeline_start, c.timeline_end)
        for c in _clips_by_id(project, clip_ids)
    )


def _write_ripple_delete_clips(
    project: EpisodeProject,
    clip_ids: list[str],
    removal: RippleRemoval,
    *,
    record_log: bool = True,
    cut_speech: CutSpeech | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Ripple-delete the selected clips' spans on every :func:`ripple_track_ids` track."""
    track_ids = sorted({c.track_id for c in _clips_by_id(project, clip_ids)})
    report = _write_ripple_delete(
        project,
        removal,
        record_log=False,
        cut_speech=cut_speech,
        defaults=defaults,
        restorable=False,
    )
    if record_log:
        archive_timeline_op(
            project,
            operation="ripple_delete_clips",
            track_ids=track_ids,
            params={
                "clip_ids": list(clip_ids),
                "mode": EditMode.RIPPLE.value,
                "cut_spans": {
                    tid: [list(r) for r in removal.spans] for tid in report["affected_tracks"]
                },
                **cut_speech_params(cut_speech),
            },
        )
    return change_summary(
        project,
        operation="ripple_delete_clips",
        affected_tracks=report["affected_tracks"],
        clip_ids=list(clip_ids),
        mode=EditMode.RIPPLE.value,
        **cut_speech_params(cut_speech),
    )


def _write_punch_delete_clips(
    project: EpisodeProject,
    clip_ids: list[str],
    *,
    record_log: bool = True,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Delete the selected clips and leave silence in their place; nothing else moves."""
    clips = _clips_by_id(project, clip_ids)
    track_ids = sorted({c.track_id for c in clips})
    # Snapshot ranges before mutating (clip ids change under punch).
    jobs = [(c.track_id, c.timeline_start, c.timeline_end) for c in clips]
    punched: dict[str, list[list[float]]] = {}
    for track_id, start, end in sorted(jobs, key=lambda j: j[1], reverse=True):
        _write_punch_delete(project, track_id, start, end, record_log=False, defaults=defaults)
        punched.setdefault(track_id, []).append([start, end])
    if record_log:
        archive_timeline_op(
            project,
            operation="delete_clips",
            track_ids=track_ids,
            params={"clip_ids": list(clip_ids), "mode": EditMode.GAP.value, "cut_spans": punched},
        )
    return change_summary(
        project,
        operation="delete_clips",
        affected_tracks=track_ids,
        clip_ids=list(clip_ids),
        mode=EditMode.GAP.value,
    )


def _write_punch_delete_range(
    project: EpisodeProject,
    timeline_start: float,
    timeline_end: float,
    track_ids: list[str],
    *,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Leave silence over ``[timeline_start, timeline_end)`` on ``track_ids``; nothing moves."""
    if timeline_end <= timeline_start:
        raise CodedValueError(
            "timeline_end must be after timeline_start. Pick a timeline_end later than timeline_start.",
            code="range_end_before_start",
        )
    if not track_ids:
        raise CodedValueError(
            "track_ids required. Pass at least one track id.", code="track_ids_empty"
        )
    for tid in track_ids:
        _write_punch_delete(project, tid, timeline_start, timeline_end, defaults=defaults)
    return change_summary(
        project,
        operation="punch_delete",
        affected_tracks=list(track_ids),
        timeline_start=timeline_start,
        timeline_end=timeline_end,
        mode=EditMode.GAP.value,
    )


def _write_trim_clip_edge(
    project: EpisodeProject,
    plan: TrimPlan,
    *,
    cut_speech: CutSpeech | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Apply a :func:`~podcast_mcp.edits.ripple.plan_trim` plan on an unpublished candidate.

    A rippling trim moves every scope track alike; a gap trim moves only the grabbed edge.
    """
    clip = next(c for c in project.clips if c.id == plan.clip_id)
    previous = (clip.source_start, clip.source_end, clip.timeline_start, clip.timeline_end)
    with words_follow_clips(project, {move.track_id for move in plan.moves}):
        clips_before = apply_trim_geometry(project, plan, defaults=defaults)
    if plan.removal is not None:
        apply_batch_transcript_removes(
            project,
            list(plan.removal.spans),
            clips_before,
            edited_track_ids=plan.removal.edited_track_ids,
        )
    follow_trim(project, plan)
    clip = next(c for c in project.clips if c.id == plan.clip_id)
    clip_ids = [move.clip_id for move in plan.moves]
    archive_timeline_op(
        project,
        operation="trim_clip_edge",
        track_ids=plan.track_ids,
        source_start=clip.source_start,
        source_end=clip.source_end,
        timeline_start=clip.timeline_start,
        timeline_end=clip.timeline_end,
        params={
            "edge": plan.edge,
            "mode": plan.mode.value,
            "clip_ids": clip_ids,
            "previous_source_start": previous[0],
            "previous_source_end": previous[1],
            "previous_timeline_start": previous[2],
            "previous_timeline_end": previous[3],
            **cut_speech_params(cut_speech),
        },
    )
    return change_summary(
        project,
        operation="trim_clip_edge",
        affected_tracks=plan.track_ids,
        clip_id=plan.clip_id,
        edge=plan.edge,
        source_sec=plan.moves[0].source_sec,
        mode=plan.mode.value,
        clip_ids=clip_ids,
        **cut_speech_params(cut_speech),
    )


def plan_shorten_word_gaps(
    project: EpisodeProject,
    max_gap_sec: float = DEFAULT_SHORTEN_GAP_SEC,
    *,
    use_inaudible_opt: bool | None = None,
    defaults: EffectiveConfig,
) -> RippleRemoval | None:
    """Pause excess beyond ``max_gap_sec`` between each track's words, or ``None``.

    Each span is edited by the track whose pause it shortens; another track talking in that
    pause is the speech the guard protects.
    """
    st = SessionTimeline(project, frozen=True)
    spans: list[TrackExtent] = []
    for lane, s, e in played_pauses(st, max_gap_sec):
        start, end = _optimized_ripple_span(project, s, e, use_inaudible_opt, defaults=defaults)
        spans.append(TrackExtent(lane, start, end))
    return RippleRemoval.of(spans) if spans else None
