"""The replacement pad a ripple cut opens, and where it opens."""

from __future__ import annotations

import math
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any, NamedTuple

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import cut_effects, pad_binding
from podcast_mcp.edits import pending_ops as _pending_ops
from podcast_mcp.edits.cut_inspect import _ACTIVE_SESSION_TIMELINE
from podcast_mcp.edits.cut_placement import (
    CutScopeHold,
    inspect_source_remove_placement,
    pending_pad_source_spans,
)
from podcast_mcp.edits.cut_quality import recommend_post_pad_fade_in_ms
from podcast_mcp.edits.decisions import pre_pad_fade_out_ms
from podcast_mcp.edits.filler_pacing import filler_pad_mode
from podcast_mcp.edits.join_modes import automatic_fade_ms
from podcast_mcp.edits.reinsert import PadEdges, edge_fade, pad_record, writes_pad
from podcast_mcp.edits.ripple import (
    RippleRemoval,
    TrackExtent,
    ripple_remove_clips,
    ripple_track_ids,
)
from podcast_mcp.edits.tighten_reasons import is_pause_reason
from podcast_mcp.edits.timeline_ops import (
    LaneSample,
    insert_bound_room_tone_pad,
    insert_gap,
    room_tone_pad,
)
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.pcm_cache import TrackRmsCache
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.track_media import full_span_clip
from podcast_mcp.models import BoundPadLane, Clip, ClipJoinMode, EditDecision, EpisodeProject
from podcast_mcp.util.tracks import dialogue_track_ids

_PAD_EDGE_MATCH_SEC = 0.05


def implicit_full_span_clips(project: EpisodeProject, track_ids: Iterable[str]) -> list[Clip]:
    """The whole-recording clip of each of ``track_ids`` that plays with no clip of its own."""
    implicit = []
    for tid in track_ids:
        track = project.track_by_id(tid)
        if (
            track
            and track.media
            and not track.timeline_empty
            and not any(c.track_id == tid for c in project.clips)
            and track.media.duration_sec is not None
            and math.isfinite(track.media.duration_sec)
            and track.media.duration_sec > 0
        ):
            implicit.append(full_span_clip(tid, track.media.duration_sec))
    return implicit


def _nearest_ripple_join_time(project: EpisodeProject, near_sec: float) -> float:
    best: float | None = None
    best_dist = float("inf")
    for tid in dialogue_track_ids(project):
        clips = clips_for_track(project, tid)
        for i in range(len(clips) - 1):
            left, right = clips[i], clips[i + 1]
            if abs(left.timeline_end - right.timeline_start) > 1e-3:
                continue
            dist = abs(left.timeline_end - near_sec)
            if dist < best_dist:
                best_dist = dist
                best = left.timeline_end
    return best if best is not None and best_dist < 0.1 else near_sec


def pad_start_for(
    project: EpisodeProject, edit: EditDecision, tl_start: float, *, exact_seam: bool = False
) -> float:
    """Where ``edit``'s pad opens: the cut's own seam, or the nearest ripple join to it."""
    if exact_seam or is_pause_reason(edit.reason):
        return tl_start
    return _nearest_ripple_join_time(project, tl_start)


def lay_pad_for_binding(
    working: EpisodeProject,
    edit: EditDecision,
    promised: dict[str, list[tuple[float, float]]],
    *,
    gone: Collection[str] = (),
    defaults: EffectiveConfig,
) -> dict[str, BoundPadLane]:
    """Ripple ``edit`` out of ``working`` and open its pad; the lanes of the pick made.

    ``gone`` names the pending cuts that count as laid though ``working`` still plays them.
    The words stay as they are: no pick reads them, and ``working`` is thrown away.
    """
    placed = inspect_source_remove_placement(
        working, edit, timeline=SessionTimeline(working, frozen=True)
    )
    gap = edit.replace_gap_sec
    if isinstance(placed, CutScopeHold) or gap is None:
        return {}
    talk = ripple_track_ids(working)
    removal = RippleRemoval.of(
        [TrackExtent(_pending_ops.require_track_id(edit), float(placed[0]), float(placed[1]))]
    )
    tracks = ripple_track_ids(working, removal.edited_track_ids)
    working.clips.extend(implicit_full_span_clips(working, tracks))
    ripple_remove_clips(working, removal.spans, tracks, defaults=defaults)
    plan = room_tone_pad(
        working,
        pad_start_for(working, edit, removal.spans[0][0]),
        gap,
        avoid=pending_pad_source_spans(working, edit, gone=gone),
        also_taken=promised,
        bound=pad_binding.usable_lanes(edit),
        defaults=defaults,
    )
    insert_bound_room_tone_pad(working, plan, defaults=defaults, tracks=talk)
    return {
        lane.track_id: pad_binding.bound_lane(working, lane.track_id, lane.selection, lane.seam)
        for lane in plan.lanes
        if isinstance(lane, LaneSample)
    }


class _PadWrite(NamedTuple):
    samples: list[dict[str, Any]]
    pad: PadEdges | None


def _apply_replace_gap_pad(
    project: EpisodeProject,
    edit: EditDecision,
    tl_start: float,
    *,
    exact_seam: bool = False,
    jumps: Mapping[str, TrackRmsCache] | None = None,
    effects: list[cut_effects.PadEffect],
    defaults: EffectiveConfig,
    removed_ripple: tuple[float, float, Sequence[str]] | None = None,
    talk: list[str] | None = None,
) -> _PadWrite:
    gap = edit.replace_gap_sec
    if gap is None or not writes_pad(edit):
        return _PadWrite([], None)
    pad_start_sec = pad_start_for(project, edit, tl_start, exact_seam=exact_seam)
    before_ids = {clip.id for clip in project.clips}
    if filler_pad_mode(defaults=defaults) == "room_tone":
        removed_spans = ((removed_ripple[0], removed_ripple[1]),) if removed_ripple else ()
        plan = room_tone_pad(
            project,
            pad_start_sec,
            gap,
            avoid=pending_pad_source_spans(
                project,
                edit,
                timeline=_ACTIVE_SESSION_TIMELINE.get(),
                removed_timeline_spans=removed_spans,
                rippled_tracks=removed_ripple[2] if removed_ripple else (),
            ),
            bound=pad_binding.usable_lanes(edit),
            defaults=defaults,
        )
        report = insert_bound_room_tone_pad(project, plan, defaults=defaults, tracks=talk)
        effect = cut_effects.PadEffect(
            edit.id,
            plan,
            frozenset(clip.id for clip in project.clips if clip.id not in before_ids),
        )
        effects.append(effect)
        cut_effects.native_pad_origins().update((clip_id, effect) for clip_id in effect.clip_ids)
        samples = report["pad_samples"]
    else:
        insert_gap(project, pad_start_sec, gap, defaults=defaults, shift_anchors=True, tracks=talk)
        samples = []
    pad_end_sec = pad_start_sec + gap
    dialogue_order = {tid: idx for idx, tid in enumerate(dialogue_track_ids(project))}
    fills: list[str] = []
    left_edge: list[Clip] = []
    right_edge: list[Clip] = []
    for clip in project.clips:
        c_start = clip.timeline_start
        c_end = clip.timeline_end
        if (
            clip.id not in before_ids
            and c_start >= pad_start_sec - 1e-6
            and c_end <= pad_end_sec + 1e-6
        ):
            fills.append(clip.id)
        if clip.track_id in dialogue_order:
            if abs(c_end - pad_start_sec) <= _PAD_EDGE_MATCH_SEC:
                left_edge.append(clip)
            if abs(c_start - pad_end_sec) <= _PAD_EDGE_MATCH_SEC:
                right_edge.append(clip)
    left_edge.sort(key=lambda c: (dialogue_order[c.track_id], c.timeline_start))
    right_edge.sort(key=lambda c: (dialogue_order[c.track_id], c.timeline_start))
    recorded = PadEdges(
        pad_record(sec=gap, offset_from_seam=pad_start_sec - tl_start, room_tone_clip_ids=fills),
        [*(edge_fade(c, "out") for c in left_edge), *(edge_fade(c, "in") for c in right_edge)],
    )
    left_pad_fade_out_ms = pre_pad_fade_out_ms(defaults)
    for clip in left_edge:
        clip.fade_out_ms = automatic_fade_ms(
            project, clip.fade_out_ms, left_pad_fade_out_ms, defaults
        )
    for clip in right_edge:
        right_pad_fade_in_ms = recommend_post_pad_fade_in_ms(
            project,
            clip.track_id,
            clip.source_start,
            next_burst_sec=edit.next_burst_sec,
            defaults=defaults,
            jump=(jumps or {}).get(clip.track_id),
        )
        if right_pad_fade_in_ms > 0:
            clip.fade_in_ms = automatic_fade_ms(
                project, clip.fade_in_ms, right_pad_fade_in_ms, defaults
            )
            clip.join_in_mode = ClipJoinMode.FADE
    return _PadWrite(samples, recorded)
