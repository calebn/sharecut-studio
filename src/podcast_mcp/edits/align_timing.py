"""Timing-map plans for a lane whose bleed latency steps or drifts."""

from __future__ import annotations

import itertools
import math
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import replace

from podcast_mcp.edits import align_drift
from podcast_mcp.edits.align_clips import (
    DURATION_EPS_SEC,
    _base_shift,
    _linear_view,
    _reference_shift_at,
)
from podcast_mcp.edits.align_notes import STEPS_NOT_CORRECTED
from podcast_mcp.edits.align_plan import (
    BLEED_LAG_KEPT_METHOD,
    BLEED_LAG_METHOD,
    ClipAlignPlan,
    _steps_note,
)
from podcast_mcp.engines import bleed_lag_segments, bleed_latency
from podcast_mcp.engines.session_timeline import MIN_SLIP_SEC, slip_clip_to_shift
from podcast_mcp.models import Clip
from podcast_mcp.models.clip_timing import (
    MAX_TIMING_STEPS,
    MIN_STEP_GAP_SEC,
    ClipTiming,
    QuietSpan,
    TimingStep,
)


def _drift_plan(
    plan: ClipAlignPlan,
    clip: Clip,
    line: align_drift.DriftLine,
    ref_clips: list[Clip],
    found: bleed_latency.TrackLatency,
) -> ClipAlignPlan:
    """``plan`` with the clip placed on its lane's latency line (:mod:`edits.align_drift`)."""
    shift, timing, drift = align_drift.drift_placement(clip, line)
    if found.stepped:
        drift += f"; {STEPS_NOT_CORRECTED}"
    return replace(
        plan,
        offset_sec=shift - _reference_shift_at(clip, ref_clips),
        method=BLEED_LAG_METHOD,
        detail=f"bleed lag: {found.note()}{drift}; instead of {plan.method}: {plan.detail}",
        timing=timing,
    )


def _timing_for(
    clip: Clip,
    segments: Sequence[bleed_lag_segments.LagSegment],
    evidence: str,
    *,
    source_window: tuple[float, float] | None = None,
) -> tuple[ClipTiming | None, float, str | None]:
    """The clip's timing map, base shift (shift at its first piece) and why it cannot be timed.

    A step sits at ``mid + delta/2`` of the quiet span for both signs, and its delta is
    against the last kept segment's shift. A segment whose quiet span is not inside the
    selected linear window adds no step. A step that does not fit its span, more steps than a
    render takes, or a clip with Bleed Restore regions, return no timing and the reason.
    """
    if source_window is None:
        view = _linear_view(clip)
        source_window = view.source_start, view.source_end
    source_start, source_end = source_window
    starts = [segment.start_sec for segment in segments]
    middle = (source_start + source_end) / 2
    fallback = segments[max(bisect_right(starts, middle) - 1, 0)].shift_sec
    steps: list[TimingStep] = []
    base: float | None = None
    last = 0.0
    for before, segment in itertools.pairwise(segments):
        quiet = segment.gap_sec
        if quiet is None or not source_start < quiet[0] or not quiet[1] < source_end:
            continue
        delta = segment.shift_sec - (before.shift_sec if base is None else last)
        if abs(delta) < MIN_STEP_GAP_SEC:
            continue
        try:
            step = TimingStep(
                at=segment.start_sec + delta / 2,
                delta_sec=delta,
                quiet=QuietSpan(start_s=quiet[0], end_s=quiet[1]),
            )
        except ValueError as exc:
            return None, fallback, f"clip {clip.id!r} step at {segment.start_sec:.2f}s: {exc}"
        if base is None:
            base = before.shift_sec
        steps.append(step)
        last = segment.shift_sec
    if base is None:
        return None, fallback, None
    if len(steps) > MAX_TIMING_STEPS:
        return (
            None,
            fallback,
            f"clip {clip.id!r} would need {len(steps)} steps (at most {MAX_TIMING_STEPS})",
        )
    if clip.bleed_restore is not None and clip.bleed_restore.regions:
        return (
            None,
            fallback,
            f"clip {clip.id!r} has Bleed Restore regions, which a timing map does not support",
        )
    try:
        return ClipTiming(steps=steps, evidence=evidence), base, None
    except ValueError as exc:
        return None, fallback, f"clip {clip.id!r} steps: {exc}"


def _timed_range(
    slipped: tuple[float, float, float],
    timing: ClipTiming,
    media_dur: float,
    *,
    keep_source_end: bool = False,
) -> tuple[float, float, float, ClipTiming | None, float] | None:
    """Final ``(source_start, source_end, timeline_start, timing, head_delta)`` for a slipped window.

    ``slipped`` is the linear window slipped to the base shift without the media tail clamp.
    The source end gives back the steps' total delta (so the timeline end holds), then clamps
    to ``media_dur``. With ``keep_source_end`` the physical media end holds instead. A step
    the final range no longer holds is dropped: its ``at`` or skipped
    span outside, or its quiet span not inside the window ``(source_start, source_end + total
    delta)`` that a rerun sees. ``head_delta`` is the delta of the steps at or before the start
    (or whose quiet span starts there), which the caller folds into the base shift. None when
    less than ``MIN_SLIP_SEC`` of audio is left or the steps do not fit.
    """
    source_start, view_end, timeline_start = slipped

    def at_head(step: TimingStep) -> bool:
        return step.at <= source_start or (
            step.quiet is not None and step.quiet.start_s <= source_start
        )

    head = [step for step in timing.steps if at_head(step)]
    steps = [step for step in timing.steps if not at_head(step)]
    scale = timing.scale
    while True:
        total = math.fsum(step.delta_sec for step in steps)
        if keep_source_end:
            source_end = media_dur
        elif scale == 1.0:
            source_end = view_end - total
        else:
            # The window holds the steps' timeline length; the rest plays ``scale`` per source second.
            held = math.fsum(d if d > 0 else d * scale for d in (s.delta_sec for s in steps))
            source_end = source_start + (view_end - source_start - held) / scale
        if media_dur > 0:
            source_end = min(source_end, media_dur)
        quiet_end = source_end + total
        if keep_source_end:
            quiet_end = min(quiet_end, source_end)
        fits = [
            step
            for step in steps
            if step.at < source_end
            and step.at + max(0.0, -step.delta_sec) <= source_end + 1e-6
            and (step.quiet is None or step.quiet.end_s < quiet_end)
        ]
        if len(fits) == len(steps):
            break
        steps = fits
    if source_end - source_start < MIN_SLIP_SEC:
        return None
    kept = timing.model_copy(update={"steps": steps}) if steps or timing.drift_ppm else None
    try:
        if kept is not None:
            kept.validate_within(source_start, source_end)
    except ValueError:
        return None
    return (
        source_start,
        source_end,
        timeline_start,
        kept,
        math.fsum(step.delta_sec for step in head),
    )


def _same_steps(a: ClipTiming | None, b: ClipTiming | None) -> bool:
    if a is None or b is None:
        return a is b
    return len(a.steps) == len(b.steps) and all(
        abs(x.at - y.at) <= 1e-9 and abs(x.delta_sec - y.delta_sec) <= 1e-9
        for x, y in zip(a.steps, b.steps, strict=True)
    )


def _fits_slipped_window(
    slipped: tuple[float, float, float], timing: ClipTiming, media_dur: float
) -> bool:
    """Whether the whole map fits without folding the head or shortening the window."""
    fitted = _timed_range(slipped, timing, media_dur)
    return (
        fitted is not None
        and not fitted[4]
        and _same_steps(fitted[3], timing)
        and abs(fitted[1] + math.fsum(s.delta_sec for s in timing.steps) - slipped[1]) <= 1e-9
    )


def _timing_after_tail_slip(
    clip: Clip,
    timing: ClipTiming,
    shift: float,
    segments: Sequence[bleed_lag_segments.LagSegment],
    evidence: str,
    media_dur: float,
) -> ClipTiming:
    """Admit tail steps exposed by the planned slip while retaining the original shift and window."""
    view = _linear_view(clip)
    slipped = slip_clip_to_shift(view, shift, media_duration=0.0)
    if (
        slipped is None
        or slipped[1] <= view.source_end
        or not _fits_slipped_window(slipped, timing, media_dur)
    ):
        return timing
    expanded, expanded_shift, _ = _timing_for(
        clip, segments, evidence, source_window=(slipped[0], slipped[1])
    )
    if (
        expanded is not None
        and expanded_shift == shift
        and len(expanded.steps) > len(timing.steps)
        and expanded.steps[: len(timing.steps)] == timing.steps
        and _fits_slipped_window(slipped, expanded, media_dur)
    ):
        return expanded
    return timing


def _piecewise_plan(
    plan: ClipAlignPlan,
    clip: Clip,
    lane: bleed_lag_segments.LagSteps,
    ref_shift: float,
    settings: bleed_latency.LatencySettings,
    *,
    media_dur: float | None = None,
) -> ClipAlignPlan:
    """The clip's plan from its lane's segments: one timing step at each silence the clip holds.

    The clip plays at its first segment's shift and steps at each later one, so a step skips
    or inserts only silence. A clip whose steps and base shift are those it already has
    (within the deadband) is kept where it sits.
    """
    note = _steps_note(lane)
    timing, shift, problem = _timing_for(clip, lane.segments, note)
    current = _base_shift(clip)
    if problem:
        return replace(
            plan,
            offset_sec=current - ref_shift,
            method=BLEED_LAG_KEPT_METHOD,
            detail=f"{note}; kept instead of {plan.method}",
            skipped_reason=f"{problem}; track left unchanged",
        )
    if _same_steps(timing, clip.timing) and abs(shift - current) <= settings.deadband_sec:
        return replace(
            plan,
            offset_sec=current - ref_shift,
            method=BLEED_LAG_KEPT_METHOD,
            detail=f"{note}; within the deadband of its segment; kept instead of {plan.method}",
        )
    if (
        timing is not None
        and media_dur is not None
        and clip.source_end < media_dur - DURATION_EPS_SEC
    ):
        timing = _timing_after_tail_slip(clip, timing, shift, lane.segments, note, media_dur)
    return replace(
        plan,
        offset_sec=shift - ref_shift,
        method=BLEED_LAG_METHOD,
        detail=f"{note}; instead of {plan.method}: {plan.detail}",
        timing=timing,
    )
