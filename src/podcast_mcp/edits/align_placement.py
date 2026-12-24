"""Where a plan puts a clip: its geometry and timing map."""

from __future__ import annotations

import collections
from typing import NamedTuple

from podcast_mcp.edits.align_clips import (
    DURATION_EPS_SEC,
    _base_shift,
    _co_timed,
    _linear_view,
    _reference_shift_at,
)
from podcast_mcp.edits.align_plan import (
    BLEED_LAG_KEPT_METHOD,
    BLEED_LAG_METHOD,
    REFERENCE_METHOD,
    ClipAlignPlan,
)
from podcast_mcp.edits.align_timing import _timed_range
from podcast_mcp.engines.alignment_key import ingest_alignment_entry
from podcast_mcp.engines.session_timeline import clip_media_key, slip_clip_to_shift
from podcast_mcp.models import Clip, EpisodeProject, Track
from podcast_mcp.models.clip_timing import ClipTiming


def offset_to_clip_geometry(
    offset_sec: float,
    *,
    media_duration: float,
) -> tuple[float, float, float]:
    """Return (source_start, source_end, timeline_start) for a whole-file clip."""
    if offset_sec >= 0:
        return 0.0, media_duration, offset_sec
    lead = -offset_sec
    if lead >= media_duration:
        lead = max(0.0, media_duration - 0.01)
    return lead, media_duration, 0.0


def _at_recorded_placement(
    project: EpisodeProject, track: Track, clip: Clip, *, allow_unconfirmed: bool = True
) -> bool:
    """Check the clip's recorded shift, with an option to exclude unconfirmed ingest entries."""
    entry = ingest_alignment_entry(project, track, clip)
    if entry is None or (
        not allow_unconfirmed and entry.align_method in ("unknown", "audio_rejected")
    ):
        return False
    return abs(_base_shift(clip) - entry.source_to_timeline_shift_sec) <= DURATION_EPS_SEC


def _is_whole_file_clip(
    project: EpisodeProject,
    track: Track,
    clip: Clip,
    media_readers: collections.Counter[str],
    media_dur: float,
) -> bool:
    """True when ``clip`` is the sole reader of its media on this lane and holds the whole file.

    A clip from the file head is whole. One at timeline 0 with a later source start is
    whole only at the lead-in placement ``meta.ingest_alignment`` records: a clip whose
    head was trimmed and rippled to timeline 0 has the same geometry.
    """
    if media_readers[clip_media_key(project, clip)] > 1:
        return False
    if clip.source_end < media_dur - DURATION_EPS_SEC:
        return False
    if clip.source_start <= DURATION_EPS_SEC:
        return True
    return clip.timeline_start <= DURATION_EPS_SEC and _at_recorded_placement(project, track, clip)


class _Placement(NamedTuple):
    geometry: tuple[float, float, float]
    timing: ClipTiming | None
    offset_sec: float
    timing_guard_kept: bool = False


def _timed_placement(
    clip: Clip, plan: ClipAlignPlan, ref_shift: float, media_dur: float, *, whole_source: bool
) -> _Placement | None:
    """Placement for a clip that carries or gets a timing map, with the steps that fit.

    A whole source placed at a positive shift keeps its physical end. Other placements
    keep the timeline window. A step outside the resulting range drops, and a step
    passed at the head folds into the shift.
    """
    view = _linear_view(clip)
    target = plan.offset_sec + ref_shift
    timing = plan.timing
    geometry: tuple[float, float, float] | None
    while True:
        keep_source_end = whole_source and target > 0
        # An earlier slip can pass a head step even when the physical tail stays.
        if keep_source_end and target >= _base_shift(view):
            geometry = offset_to_clip_geometry(target, media_duration=media_dur)
        else:
            geometry = slip_clip_to_shift(
                view, target, media_duration=0.0 if timing is not None else media_dur
            )
        if geometry is None:
            return None
        if timing is None:
            if keep_source_end:
                geometry = (geometry[0], media_dur, geometry[2])
            break
        placed = _timed_range(geometry, timing, media_dur, keep_source_end=keep_source_end)
        if placed is None:
            return None
        source_start, source_end, timeline_start, timing, head_delta = placed
        if not head_delta:
            geometry = (source_start, source_end, timeline_start)
            break
        target += head_delta
    stored = (clip.source_start, clip.source_end, clip.timeline_start)
    if clip.timing is not None and all(
        abs(a - b) <= 1e-9 for a, b in zip(geometry, stored, strict=True)
    ):
        geometry = stored
    return _Placement(geometry, timing, target - ref_shift)


def _planned_placement(
    project: EpisodeProject,
    track: Track,
    clip: Clip,
    plan: ClipAlignPlan,
    *,
    media_readers: collections.Counter[str],
    ref_clips: list[Clip],
    media_dur: float,
) -> _Placement | None:
    ref_shift = _reference_shift_at(clip, ref_clips)
    target = plan.offset_sec + ref_shift
    untimed = clip.timing is None and plan.timing is None
    timing_guard_kept = clip.timing is not None and plan.method != BLEED_LAG_METHOD
    if (
        plan.method in (REFERENCE_METHOD, "manual", BLEED_LAG_KEPT_METHOD)
        or timing_guard_kept
        or (
            plan.method == "hold"
            and (
                _co_timed(clip, ref_clips)
                or abs(clip.source_start) > 1e-9
                or abs(clip.timeline_start) > 1e-9
                or _at_recorded_placement(project, track, clip, allow_unconfirmed=False)
            )
        )
        or (
            untimed
            and abs(target) < 1e-9
            and (plan.method != BLEED_LAG_METHOD or abs(_base_shift(clip)) < 1e-9)
        )
    ):
        # An established hold keeps its placement. A first identity hold is
        # rebased onto the reference lead-in. Measured bleed can move back to zero.
        geometry = clip.source_start, clip.source_end, clip.timeline_start
        return _Placement(
            geometry, plan.timing, plan.offset_sec, timing_guard_kept=timing_guard_kept
        )
    whole_file = _is_whole_file_clip(project, track, clip, media_readers, media_dur)
    if not untimed:
        whole_source = (
            whole_file
            and media_dur > 0
            and clip.source_start <= 1e-9
            and abs(clip.source_end - media_dur) <= 1e-9
        )
        return _timed_placement(clip, plan, ref_shift, media_dur, whole_source=whole_source)
    planned: tuple[float, float, float] | None
    if whole_file:
        planned = offset_to_clip_geometry(target, media_duration=media_dur)
    else:
        planned = slip_clip_to_shift(clip, target, media_duration=media_dur)
    return None if planned is None else _Placement(planned, None, plan.offset_sec)


def _planned_geometry(
    project: EpisodeProject,
    track: Track,
    clip: Clip,
    plan: ClipAlignPlan,
    *,
    media_readers: collections.Counter[str],
    ref_clips: list[Clip],
    media_dur: float,
) -> tuple[float, float, float] | None:
    placement = _planned_placement(
        project,
        track,
        clip,
        plan,
        media_readers=media_readers,
        ref_clips=ref_clips,
        media_dur=media_dur,
    )
    return None if placement is None else placement.geometry
