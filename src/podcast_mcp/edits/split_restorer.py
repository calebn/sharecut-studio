"""Provably-exact individual undo restorer and pair builders for clip splits (#3114)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from podcast_mcp.edits.edit_log_archive import archive_decision
from podcast_mcp.engines.clips_ops import (
    clips_for_track,
    set_track_clips,
    update_timeline_duration,
)
from podcast_mcp.engines.mute_regions import merge_mute_regions
from podcast_mcp.models import (
    AppliedEditRecord,
    Clip,
    EditDecision,
    EpisodeProject,
    ReinsertClips,
    RejoinSplit,
    SplitClipPair,
    TrackSeam,
)

_SRC_EPS = 1e-6
_TL_EPS = 1e-4


@dataclass(frozen=True)
class SplitConflict:
    """Typed conflict returned when a ``RejoinSplit`` inverse can no longer apply cleanly."""

    code: str
    message: str
    track_id: str | None = None
    blocked_by: tuple[str, ...] = ()


def make_split_pair(original: Clip, before: Clip, after: Clip) -> SplitClipPair:
    """Capture the before/after clip identity and timing snapshot for one split clip."""
    raw_gap = float(after.timeline_start - before.timeline_end)
    expected_gap_sec = 0.0 if raw_gap < 1e-9 else raw_gap
    return SplitClipPair(
        track_id=original.track_id,
        original_clip_id=original.id,
        left_clip_id=before.id,
        right_clip_id=after.id,
        source_id=original.source_id,
        split_source_sec=float(before.source_end),
        expected_gap_sec=expected_gap_sec,
        original_timing=(
            original.timing.model_copy(deep=True) if original.timing is not None else None
        ),
    )


def build_rejoin_split(pairs: Sequence[SplitClipPair]) -> RejoinSplit | None:
    """Build a ``RejoinSplit`` inverse when *pairs* is non-empty, else ``None``."""
    return RejoinSplit(pairs=list(pairs)) if pairs else None


def split_piece(pair: SplitClipPair) -> dict[str, str]:
    """Return the summary piece mapping for a split pair."""
    return {
        "track_id": pair.track_id,
        "original_clip_id": pair.original_clip_id,
        "left_clip_id": pair.left_clip_id,
        "right_clip_id": pair.right_clip_id,
    }


def archive_split_decision(
    project: EpisodeProject,
    edit: EditDecision,
    split_report: Mapping[str, Any],
    split_pairs: Sequence[SplitClipPair],
) -> AppliedEditRecord:
    """Record an approved split decision with its ``RejoinSplit`` inverse."""
    at_time = float(edit.start)
    tids = list(edit.track_ids) if edit.track_ids else ([edit.track_id] if edit.track_id else [])
    affected = list(split_report.get("affected_tracks") or tids)
    return archive_decision(
        project,
        edit,
        operation="approve_split",
        timeline_start=at_time,
        timeline_end=at_time,
        track_ids=affected,
        params={
            "at_time": at_time,
            "track_ids": tids,
            "split_source_by_track": split_report.get("split_source_by_track") or {},
        },
        inverse=build_rejoin_split(split_pairs),
    )


def _seam_blocks_pair(seam: TrackSeam, pair: SplitClipPair, pair_halves: set[str]) -> bool:
    if any(c.id in pair_halves for c in seam.removed):
        return True
    if seam.track_id != pair.track_id:
        return False
    return any(
        c.source_id == pair.source_id
        and c.source_start - _SRC_EPS <= pair.split_source_sec <= c.source_end + _SRC_EPS
        for c in seam.removed
    )


def _blockers_for_pair(
    later: Sequence[AppliedEditRecord], pair: SplitClipPair, batch: frozenset[str]
) -> tuple[str, ...]:
    pair_halves = {pair.left_clip_id, pair.right_clip_id}
    blockers: list[str] = []
    for other in later:
        if other.id in batch:
            continue
        inv = other.inverse
        if isinstance(inv, RejoinSplit):
            if any(p.original_clip_id in pair_halves for p in inv.pairs):
                blockers.append(other.id)
        elif isinstance(inv, ReinsertClips) and any(
            _seam_blocks_pair(seam, pair, pair_halves) for seam in inv.tracks
        ):
            blockers.append(other.id)
    return tuple(blockers)


def _timing_matches(pair: SplitClipPair, left: Clip, right: Clip) -> bool:
    if pair.original_timing is None:
        return left.timing is None and right.timing is None
    return left.timing == pair.original_timing.sliced(
        left.source_start, left.source_end
    ) and right.timing == pair.original_timing.sliced(right.source_start, right.source_end)


def _pair_exact(project: EpisodeProject, pair: SplitClipPair, left: Clip, right: Clip) -> bool:
    if left.source_id != pair.source_id or right.source_id != pair.source_id:
        return False
    if abs(left.source_end - pair.split_source_sec) > _SRC_EPS:
        return False
    if abs(right.source_start - pair.split_source_sec) > _SRC_EPS:
        return False
    if abs((right.timeline_start - left.timeline_end) - pair.expected_gap_sec) > _TL_EPS:
        return False
    if (
        left.gain_db != right.gain_db
        or left.bleed_restore != right.bleed_restore
        or left.segment_ref != right.segment_ref
    ):
        return False
    if not _timing_matches(pair, left, right):
        return False
    return not any(
        c.id == pair.original_clip_id and c.id not in {left.id, right.id} for c in project.clips
    )


def plan_rejoin_split(
    project: EpisodeProject,
    record: AppliedEditRecord,
    inverse: RejoinSplit,
    batch: frozenset[str],
) -> SplitConflict | None:
    """Verify every split pair can be rejoined cleanly without losing post-split edits."""
    log = project.editorial.edit_log
    idx = next((i for i, r in enumerate(log) if r.id == record.id), -1)
    later = log[idx + 1 :] if idx >= 0 else []
    for pair in inverse.pairs:
        if project.track_by_id(pair.track_id) is None:
            return SplitConflict(
                code="track_missing",
                track_id=pair.track_id,
                message=f"Track {pair.track_id} is no longer in the project.",
            )
        clips = clips_for_track(project, pair.track_id)
        by_id = {c.id: i for i, c in enumerate(clips)}
        left_idx = by_id.get(pair.left_clip_id)
        right_idx = by_id.get(pair.right_clip_id)
        if left_idx is None or right_idx is None:
            blockers = _blockers_for_pair(later, pair, batch)
            return SplitConflict(
                code="split_clip_missing",
                track_id=pair.track_id,
                blocked_by=blockers,
                message=(
                    f"Later edits changed the split clips on {pair.track_id}. "
                    + (f"Restore {', '.join(blockers)} first." if blockers else "Use History Undo.")
                ),
            )
        if right_idx != left_idx + 1:
            blockers = _blockers_for_pair(later, pair, batch)
            return SplitConflict(
                code="split_not_adjacent",
                track_id=pair.track_id,
                blocked_by=blockers,
                message=(
                    f"Another clip sits between the split halves on {pair.track_id}. "
                    + (f"Restore {', '.join(blockers)} first." if blockers else "Use History Undo.")
                ),
            )
        left, right = clips[left_idx], clips[right_idx]
        if not _pair_exact(project, pair, left, right):
            return SplitConflict(
                code="split_changed",
                track_id=pair.track_id,
                message=(
                    f"One of the split clips on {pair.track_id} was edited after the split. "
                    "Use History Undo."
                ),
            )
    return None


def _merge_split_pair(pair: SplitClipPair, left: Clip, right: Clip) -> Clip:
    off_speaker = [r.model_copy(deep=True) for r in left.off_speaker_mute_regions] + [
        r.model_copy(deep=True) for r in right.off_speaker_mute_regions
    ]
    extra: dict[str, Any] = {}
    if off_speaker:
        extra["off_speaker_mute_regions"] = off_speaker
    if left.bleed_restore is not None:
        extra["bleed_restore"] = left.bleed_restore.model_copy(deep=True)
    return Clip(
        id=pair.original_clip_id,
        track_id=left.track_id,
        source_id=left.source_id,
        source_start=left.source_start,
        source_end=right.source_end,
        timeline_start=left.timeline_start,
        gain_db=left.gain_db,
        fade_in_ms=left.fade_in_ms,
        fade_in_curve=left.fade_in_curve,
        fade_out_ms=right.fade_out_ms,
        fade_out_curve=right.fade_out_curve,
        join_in_mode=left.join_in_mode,
        mute_regions=merge_mute_regions(
            [r.model_copy(deep=True) for r in left.mute_regions]
            + [r.model_copy(deep=True) for r in right.mute_regions]
        ),
        segment_ref=left.segment_ref.model_copy(deep=True)
        if left.segment_ref is not None
        else None,
        timing=(
            pair.original_timing.sliced(left.source_start, right.source_end)
            if pair.original_timing is not None
            else None
        ),
        **extra,
    )


def apply_rejoin_split(project: EpisodeProject, inverse: RejoinSplit) -> None:
    """Rejoin every split pair recorded in *inverse* and refresh timeline duration."""
    for pair in inverse.pairs:
        clips = clips_for_track(project, pair.track_id)
        by_id = {c.id: i for i, c in enumerate(clips)}
        left_idx = by_id[pair.left_clip_id]
        right_idx = by_id[pair.right_clip_id]
        merged = _merge_split_pair(pair, clips[left_idx], clips[right_idx])
        set_track_clips(
            project, pair.track_id, [*clips[:left_idx], merged, *clips[right_idx + 1 :]]
        )
    update_timeline_duration(project)
