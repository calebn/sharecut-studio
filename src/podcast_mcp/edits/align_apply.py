"""Applies alignment plans to clips and ``meta.ingest_alignment``."""

from __future__ import annotations

import collections
import logging
from collections.abc import Iterable

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.align_clips import (
    DURATION_EPS_SEC,
    _base_shift,
    _reference_shift_at,
    _unstepped,
    ingest_alignment_meta_key,
)
from podcast_mcp.edits.align_placement import _Placement, _planned_placement
from podcast_mcp.edits.align_plan import (
    BLEED_LAG_KEPT_METHOD,
    BLEED_LAG_METHOD,
    REFERENCE_METHOD,
    AlignResult,
    ClipAlignPlan,
    _list_preview,
)
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.session_timeline import clip_media_key, same_source_timeline_overlaps
from podcast_mcp.engines.track_media import clip_media_duration, refresh_timeline_duration
from podcast_mcp.models import Clip, EpisodeProject, SpeakerIngestAlignment, TrackRole
from podcast_mcp.models.clip_timing import ClipTiming

log = logging.getLogger(__name__)


def apply_alignment_plans(
    project: EpisodeProject, result: AlignResult, *, defaults: EffectiveConfig
) -> int:
    """Mutate clips + meta.ingest_alignment. Returns number of clips updated."""
    result._retained_timed_clips = frozenset()
    if result.skipped_reason or not result.plans:
        return 0
    by_key = {(p.track_id, p.clip_id): p for p in result.plans}
    updated = 0
    retained_timed_clips: set[tuple[str, str]] = set()
    align_meta: dict[str, SpeakerIngestAlignment] = dict(project.meta.ingest_alignment or {})

    ref_clips = (
        clips_for_track(project, result.reference_track_id) if result.reference_track_id else []
    )
    # Plans are file-time offsets against the reference file; each clip is rebased onto
    # the reference clip it overlaps most (an ingest lead-in keeps reference file L at 0).
    ref_clips = [c.model_copy() for c in ref_clips]

    for track in project.tracks:
        if track.role != TrackRole.DIALOGUE:
            continue
        clips = [c for c in project.clips if c.track_id == track.id]
        if not clips and track.media and not track.timeline_empty:
            dur = float(track.media.duration_sec or 0.0)
            clip = Clip(
                id=f"clip_{track.id}",
                track_id=track.id,
                source_start=0.0,
                source_end=dur,
                timeline_start=0.0,
            )
            project.clips.append(clip)
            clips = [clip]

        media_readers = collections.Counter(clip_media_key(project, c) for c in clips)
        staged: list[tuple[Clip, ClipAlignPlan, _Placement | None]] = []
        skip: str | None = None
        for clip in clips:
            plan = by_key.get((track.id, clip.id))
            if plan is None:
                continue
            media_dur = clip_media_duration(project, track, clip)
            placed = _planned_placement(
                project,
                track,
                clip,
                plan,
                media_readers=media_readers,
                ref_clips=ref_clips,
                media_dur=media_dur,
            )
            if placed is None and skip is None:
                skip = (
                    f"clip {clip.id!r} would leave its source file after the "
                    f"{plan.offset_sec:+.1f}s shift"
                )
            staged.append((clip, plan, placed))

        if not staged:
            continue

        if skip is None:
            snap = snapshot_clip_geometry(project, clips)
            stacks_before = {
                tuple(sorted(zip(s.track_ids, s.clip_ids, strict=True)))
                for s in same_source_timeline_overlaps(project)
            }
            for clip, plan, placed in staged:
                assert placed is not None
                clip.source_start, clip.source_end, clip.timeline_start = placed.geometry
                if plan.method == BLEED_LAG_METHOD:
                    clip.timing = (
                        placed.timing.model_copy(deep=True) if placed.timing is not None else None
                    )
            new_stacks = [
                s
                for s in same_source_timeline_overlaps(project)
                if tuple(sorted(zip(s.track_ids, s.clip_ids, strict=True))) not in stacks_before
            ]
            if new_stacks:
                restore_clip_geometry(project, snap)
                pairs = [f"{s.clip_ids[0]!r}/{s.clip_ids[1]!r}" for s in new_stacks]
                skip = f"clip pairs would stack on the same source: {_list_preview(pairs)}"

        if skip:
            log.warning("align_tracks: skipping %s: %s", track.id, skip)
            for _clip, plan, _geom in staged:
                plan.skipped_reason = f"{skip}; track left unchanged"
            continue

        for clip, plan, placed in staged:
            assert placed is not None
            plan.timing, plan.offset_sec = placed.timing, placed.offset_sec
            updated += 1
            if plan.method == "manual":
                continue  # keep the manifest's pinned meta entry
            key = ingest_alignment_meta_key(project, track, clip, multi_clip=len(clips) > 1)
            shift = _base_shift(clip)
            recorded = align_meta.get(key)
            # A clip already at its recorded placement keeps the method that put it there,
            # so a re-run that moves nothing changes nothing.
            carries_bleed_lag = (
                recorded is not None
                and recorded.align_method == BLEED_LAG_METHOD
                and plan.method in (BLEED_LAG_KEPT_METHOD, "hold")
                and not plan.skipped_reason
                and plan.candidate_offset_sec is None
                and (plan.method == BLEED_LAG_KEPT_METHOD or _unstepped(clip))
            )
            at_record = (
                recorded is not None
                and abs(recorded.source_to_timeline_shift_sec - shift) <= DURATION_EPS_SEC
            )
            if carries_bleed_lag:
                if plan.method == "hold":
                    plan.offset_sec = shift - _reference_shift_at(clip, ref_clips)
                plan.timing = clip.timing.model_copy(deep=True) if clip.timing else None
                plan.method = BLEED_LAG_METHOD
            if not at_record:
                align_meta[key] = SpeakerIngestAlignment.from_source_to_timeline_shift(
                    shift, align_method=plan.method
                )
            if placed.timing_guard_kept and plan.method not in (REFERENCE_METHOD, BLEED_LAG_METHOD):
                retained_timed_clips.add((track.id, clip.id))

    project.meta.ingest_alignment = align_meta or None
    refresh_timeline_duration(project)
    result._retained_timed_clips = frozenset(retained_timed_clips)
    return updated


ClipGeometry = tuple[str, str, float, float, float, ClipTiming | None]


def snapshot_clip_geometry(
    project: EpisodeProject, clips: Iterable[Clip] | None = None
) -> list[ClipGeometry]:
    source = clips if clips is not None else project.clips
    return [
        (
            c.track_id,
            c.id,
            c.source_start,
            c.source_end,
            c.timeline_start,
            c.timing.model_copy(deep=True) if c.timing is not None else None,
        )
        for c in source
    ]


def restore_clip_geometry(project: EpisodeProject, snap: list[ClipGeometry]) -> None:
    by_id = {(c.track_id, c.id): c for c in project.clips}
    for track_id, cid, source_start, source_end, timeline_start, timing in snap:
        clip = by_id.get((track_id, cid))
        if clip is None:
            continue
        clip.source_start = source_start
        clip.source_end = source_end
        clip.timeline_start = timeline_start
        clip.timing = timing
