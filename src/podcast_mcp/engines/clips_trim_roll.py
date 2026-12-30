"""Clip edge trim limits, roll join limits/application, and step-stop geometry."""

from __future__ import annotations

import hashlib
import hmac
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from podcast_mcp.engines import mute_regions
from podcast_mcp.engines.clips_ranges import update_timeline_duration
from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.models import Clip, EditMode, EpisodeProject
from podcast_mcp.models.clip_timing import MIN_STEP_GAP_SEC
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.contracts import contract_constant
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.tracks import recording_audio_path
from podcast_mcp.util.workspace_paths import workspace_relpath

_MIN_CLIP_SPAN_SEC: float = contract_constant("trim-edge-limits.json", "min_clip_span_sec")


def _validate_edge(edge: str) -> None:
    if edge not in ("in", "out"):
        raise CodedValueError(
            f"edge must be 'in' or 'out', got {edge!r}. Pass \"in\" or \"out\".",
            code="edge_invalid",
        )


def clip_index(track_clips: Sequence[Clip], clip_id: str) -> int:
    """Index of ``clip_id`` in ``track_clips``; ``ValueError`` when it is not there."""
    idx = next((i for i, c in enumerate(track_clips) if c.id == clip_id), None)
    if idx is None:
        raise CodedValueError(f"unknown clip_id: {clip_id!r}", code="clip_not_found")
    return idx


def previous_clip(track_clips: Sequence[Clip], clip_id: str) -> Clip | None:
    """Clip before ``clip_id`` in ``track_clips`` (None for the first); ``ValueError`` if absent."""
    idx = clip_index(track_clips, clip_id)
    return track_clips[idx - 1] if idx > 0 else None


def recording_key(project: EpisodeProject, clip: Clip, *, secret: bytes) -> str | None:
    """Opaque identity of the recording ``clip`` plays; ``None`` when it has none.

    Keys are workspace-scoped, with ``rec_`` followed by 16 lowercase hex digits.
    Clips playing the same file share a key. The key names no recording file.
    """
    try:
        path = workspace_relpath(
            project,
            recording_audio_path(project, clip.track_id, clip.source_id, from_project=True),
        )
    except (CodedError, ValueError):
        return None
    workspace = project.workspace_path().expanduser().resolve()
    message = f"podcast-mcp:recording-key:v1\0{workspace}\0{path}".encode()
    return f"rec_{hmac.new(secret, message, hashlib.sha256).hexdigest()[:16]}"


def same_clip_recording(project: EpisodeProject, first: Clip, second: Clip) -> bool:
    if first.track_id == second.track_id and first.source_id == second.source_id:
        return True
    return same_recording(
        recording_audio_path(project, first.track_id, first.source_id, from_project=True),
        recording_audio_path(project, second.track_id, second.source_id, from_project=True),
    )


def first_step_clearance(clip: Clip) -> float:
    """Latest source second the in edge may take without reaching the first timing step."""
    if clip.timing is None or not clip.timing.steps:
        return math.inf
    return max(clip.source_start, clip.timing.steps[0].at - MIN_STEP_GAP_SEC)


def last_step_clearance(clip: Clip) -> float:
    """Earliest source second the out edge may take after the last timing step and its skip."""
    if clip.timing is None or not clip.timing.steps:
        return -math.inf
    last = clip.timing.steps[-1]
    return min(clip.source_end, last.at + max(0.0, -last.delta_sec) + MIN_STEP_GAP_SEC)


@dataclass(frozen=True, slots=True)
class StepStop:
    """A timing correction that held an edge or join short of what was asked."""

    clip_id: str
    edge: Literal["in", "out"]
    step_at_sec: float
    stopped_at_sec: float


def step_limit_stop(
    clip: Clip, edge: Literal["in", "out"], requested: float, applied_limit: float
) -> StepStop | None:
    """The correction that held a trim at ``applied_limit``, if one did.

    Reads the clamp, not the neighbours: the request went past the limit it was held
    to, and that limit is the correction's clearance. A tie with another bound reports
    the correction, which does bind.
    """
    if clip.timing is None or not clip.timing.steps:
        return None
    if edge == "in":
        if requested > applied_limit + SPAN_EPS_S and (
            first_step_clearance(clip) <= applied_limit + SPAN_EPS_S
        ):
            return StepStop(clip.id, "in", clip.timing.steps[0].at, applied_limit)
        return None
    if requested < applied_limit - SPAN_EPS_S and (
        last_step_clearance(clip) >= applied_limit - SPAN_EPS_S
    ):
        return StepStop(clip.id, "out", clip.timing.steps[-1].at, applied_limit)
    return None


def no_legal_range_message(clip: Clip) -> str:
    """Why an edge cannot move at all; names the correction only on a corrected clip."""
    if clip.timing is None:
        return (
            "This edge cannot move: the neighbouring clip or the end of the recording "
            "leaves it no legal position."
        )
    return (
        "This edge cannot move: the clip's timing correction, the neighbouring clip or "
        "the end of the recording leaves it no legal position."
    )


def neighbour_clips(
    project: EpisodeProject,
    left_clip_id: str,
    right_clip_id: str,
    *,
    clips_for_track_fn: Callable[[EpisodeProject, str], list[Clip]],
) -> tuple[Clip, Clip, list[Clip], int]:
    """Resolve ``left``/``right`` as adjacent clips on one track.

    Returns ``(left, right, track_clips, left_index)``; raises ``ValueError`` otherwise.
    """
    left = next((c for c in project.clips if c.id == left_clip_id), None)
    right = next((c for c in project.clips if c.id == right_clip_id), None)
    if left is None:
        raise CodedValueError(f"unknown left_clip_id: {left_clip_id!r}", code="clip_not_found")
    if right is None:
        raise CodedValueError(f"unknown right_clip_id: {right_clip_id!r}", code="clip_not_found")
    if left.track_id != right.track_id:
        raise CodedValueError(
            "join requires clips on the same track. Pick two neighbouring clips on one track.",
            code="clips_not_adjacent",
        )
    track_clips = clips_for_track_fn(project, left.track_id)
    left_idx = clip_index(track_clips, left_clip_id)
    if left_idx + 1 >= len(track_clips) or track_clips[left_idx + 1].id != right_clip_id:
        raise CodedValueError(
            "right clip must be the next clip after left on the track. Pick two neighbouring clips on one track.",
            code="clips_not_adjacent",
        )
    return left, right, track_clips, left_idx


def trim_edge_limits(
    project: EpisodeProject,
    clip: Clip,
    edge: str,
    mode: EditMode,
    *,
    track_clips: Sequence[Clip],
    duration: float | None,
) -> tuple[float, float]:
    """Source range ``(lo, hi)`` a clip's ``in`` or ``out`` edge may move to."""
    _validate_edge(edge)
    idx = clip_index(track_clips, clip.id)
    prev = previous_clip(track_clips, clip.id)
    nxt = track_clips[idx + 1] if idx + 1 < len(track_clips) else None
    others = [c for c in track_clips if c.id != clip.id]
    if edge == "out":
        hi = duration if duration is not None else clip.source_end
        if nxt is not None and same_clip_recording(project, clip, nxt):
            hi = min(hi, float(nxt.source_start))
        if mode is EditMode.GAP:
            following = [
                c.timeline_start
                for c in others
                if c.timeline_start >= clip.timeline_end - SPAN_EPS_S
            ]
            if following:
                hi = min(
                    hi,
                    clip.source_end
                    + max(0.0, min(following) - clip.timeline_end) / clip.time_scale,
                )
        return max(clip.source_start + _MIN_CLIP_SPAN_SEC, last_step_clearance(clip)), hi
    lo = (
        max(0.0, float(prev.source_end))
        if prev and same_clip_recording(project, clip, prev)
        else 0.0
    )
    if mode is EditMode.GAP:
        preceding = max(
            (c.timeline_end for c in others if c.timeline_end <= clip.timeline_start + SPAN_EPS_S),
            default=0.0,
        )
        lo = max(
            lo, clip.source_start - max(0.0, clip.timeline_start - preceding) / clip.time_scale
        )
    return lo, min(clip.source_end - _MIN_CLIP_SPAN_SEC, first_step_clearance(clip))


def roll_join_limits(
    project: EpisodeProject,
    left: Clip,
    right: Clip,
    track_clips: Sequence[Clip],
    left_idx: int,
    *,
    touches: bool,
    left_duration: float | None,
) -> tuple[float, float]:
    """Legal source-clock delta for a roll between two touching clips."""
    if not touches:
        raise CodedValueError(
            "These clips have a gap between them, so there is no join to roll. "
            "Move one clip to touch the other, or trim an edge instead.",
            code="roll_needs_abutting_clips",
        )
    prev = track_clips[left_idx - 1] if left_idx > 0 else None
    nxt = track_clips[left_idx + 2] if left_idx + 2 < len(track_clips) else None
    left_room = (left_duration - left.source_end) if left_duration is not None else 0.0
    max_pos = min(left_room, right.source_end - right.source_start - _MIN_CLIP_SPAN_SEC)
    if nxt is not None and same_clip_recording(project, right, nxt):
        max_pos = min(max_pos, float(nxt.source_start) - right.source_start)
    right_floor = (
        float(prev.source_end) if prev and same_clip_recording(project, right, prev) else 0.0
    )
    max_neg = min(
        left.source_end - left.source_start - _MIN_CLIP_SPAN_SEC,
        right.source_start - right_floor,
    )
    max_pos = min(max_pos, first_step_clearance(right) - right.source_start)
    max_neg = min(max_neg, left.source_end - last_step_clearance(left))
    return -max(0.0, max_neg), max(0.0, max_pos)


def roll_step_stop(
    left: Clip,
    right: Clip,
    lo: float,
    hi: float,
    delta_sec: float,
) -> StepStop | None:
    """The correction that held a roll short of ``delta_sec``, if one did."""
    if delta_sec > 0:
        if (
            right.timing is not None
            and delta_sec > hi + SPAN_EPS_S
            and first_step_clearance(right) - right.source_start <= hi + SPAN_EPS_S
        ):
            return StepStop(right.id, "in", right.timing.steps[0].at, right.source_start + hi)
        return None
    if (
        left.timing is not None
        and delta_sec < lo - SPAN_EPS_S
        and left.source_end - last_step_clearance(left) <= -lo + SPAN_EPS_S
    ):
        return StepStop(left.id, "out", left.timing.steps[-1].at, left.source_end + lo)
    return None


def apply_roll_clip_join(
    project: EpisodeProject,
    left: Clip,
    right: Clip,
    lo: float,
    hi: float,
    delta_sec: float,
) -> tuple[Clip, Clip]:
    """Apply a clamped roll delta across ``left`` and ``right`` and refresh timeline duration."""
    delta = min(max(float(delta_sec), lo), hi)
    if abs(delta) < 1e-12:
        return left, right
    if left.timing is not None:
        left.timing.validate_within(left.source_start, left.source_end + delta)
    if right.timing is not None:
        right.timing.validate_within(right.source_start + delta, right.source_end)
    left.source_end += delta
    right.source_start += delta
    right.timeline_start = left.timeline_end
    if same_clip_recording(project, left, right):
        shared = mute_regions.merge_mute_regions(left.mute_regions + right.mute_regions)
        left.mute_regions = shared
        right.mute_regions = [r.model_copy() for r in shared]
    update_timeline_duration(project)
    return left, right
