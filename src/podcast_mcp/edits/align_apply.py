"""Applies alignment plans to clips and ``meta.ingest_alignment``."""

from __future__ import annotations

import collections
import logging
from collections.abc import Iterable

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.align_artifact import reference_clips
from podcast_mcp.edits.align_clips import (
    DURATION_EPS_SEC,
    _base_shift,
    _reference_shift_at,
    _unstepped,
    beside_reference,
    ingest_alignment_meta_key,
)
from podcast_mcp.edits.align_placement import _Placement, _planned_placement
from podcast_mcp.edits.align_plan import (
    BLEED_LAG_KEPT_METHOD,
    BLEED_LAG_METHOD,
    REFERENCE_METHOD,
    UNSURE_METHODS,
    AlignResult,
    ClipAlignPlan,
    _list_preview,
    guessed,
)
from podcast_mcp.edits.align_settle import cut_lanes
from podcast_mcp.edits.align_speech import _weighted_median
from podcast_mcp.engines.session_timeline import clip_media_key
from podcast_mcp.engines.source_overlaps import same_source_timeline_overlaps
from podcast_mcp.engines.track_media import clip_media_duration, refresh_timeline_duration
from podcast_mcp.models import Clip, EpisodeProject, SpeakerIngestAlignment, Track, TrackRole
from podcast_mcp.models.clip_timing import ClipTiming

log = logging.getLogger(__name__)


_Staged = tuple[Clip, ClipAlignPlan, _Placement | None]


def _lane_moves(staged: list[_Staged], beside: dict[str, float]) -> dict[str | None, float]:
    """By source: how far its clips move, for most of the time they play *beside* the reference.

    A clip that Line up only puts back after a drag is not how the lane moves.
    """
    moves: dict[str | None, tuple[list[float], list[float]]] = {}
    for clip, _plan, placed in staged:
        if placed is not None and clip.id in beside:
            source_start, _source_end, timeline_start = placed.geometry
            by, weights = moves.setdefault(clip.source_id, ([], []))
            by.append((timeline_start - source_start) - (clip.timeline_start - clip.source_start))
            weights.append(beside[clip.id])
    return {source_id: _weighted_median(*found) for source_id, found in moves.items()}


def _stand_in(clip: Clip, plan: ClipAlignPlan, move: float) -> list[Clip]:
    """A reference clip that *plan* moves *clip* by *move* against."""
    start = clip.timeline_start - (_base_shift(clip) + move - plan.offset_sec)
    length = clip.timeline_end - clip.timeline_start
    span = {"source_start": start, "source_end": start + length, "timing": None}
    return [clip.model_copy(update=span)]


def _staged(
    project: EpisodeProject,
    track: Track,
    clips: list[Clip],
    by_key: dict[tuple[str, str], ClipAlignPlan],
    ref_clips: list[Clip],
    in_a_cut: bool,
) -> tuple[list[_Staged], str | None]:
    """Where each planned clip of a track goes, and why the track can't move if it can't."""
    media_readers = collections.Counter(clip_media_key(project, c) for c in clips)
    # A clip where the reference has none moves with its lane, so the others go first.
    # Against an unrelated reference clip, it would lose the cuts between.
    overlaps = [(c.id, *beside_reference(c, ref_clips)) for c in clips]
    beside = {clip_id: overlap for clip_id, ref, overlap in overlaps if ref is not None}
    moves: dict[str | None, float] | None = None
    staged: list[_Staged] = []
    skip: str | None = None
    for clip in sorted(clips, key=lambda c: c.id not in beside):
        plan = by_key.get((track.id, clip.id))
        if plan is None:
            continue
        media_dur = clip_media_duration(project, track, clip)
        if plan.method in UNSURE_METHODS and in_a_cut:
            here = clip.source_start, clip.source_end, clip.timeline_start
            staged.append((clip, plan, _Placement(here, plan.timing, plan.offset_sec)))
            continue
        references = [ref_clips]
        # A lag was measured at the clip itself, against the reference as it is.
        if clip.id not in beside and plan.method != BLEED_LAG_METHOD:
            moves = _lane_moves(staged, beside) if moves is None else moves
            if clip.source_id in moves:
                references.insert(0, _stand_in(clip, plan, moves[clip.source_id]))
        placements = (
            _planned_placement(
                project,
                track,
                clip,
                plan,
                media_readers=media_readers,
                ref_clips=refs,
                media_dur=media_dur,
            )
            for refs in references
        )
        placed = next((found for found in placements if found is not None), None)
        if placed is None and skip is None:
            skip = (
                f"clip {clip.id!r} would leave its source file after the "
                f"{plan.offset_sec:+.1f}s shift"
            )
        staged.append((clip, plan, placed))
    return staged, skip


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
        reference_clips(project, result.reference_track_id) if result.reference_track_id else []
    )
    # Plans are file-time offsets against the reference file; each clip is rebased onto
    # the reference clip it overlaps most (an ingest lead-in keeps reference file L at 0).
    ref_clips = [c.model_copy() for c in ref_clips]
    cut = cut_lanes(project)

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

        staged, skip = _staged(project, track, clips, by_key, ref_clips, track.id in cut)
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
                # Beside a room recording a clip stays because of its place, not of the guess.
                kept = plan.room_offset_sec is not None and guessed(plan.method)
                align_meta[key] = SpeakerIngestAlignment.from_source_to_timeline_shift(
                    shift, align_method="hold" if kept else plan.method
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
