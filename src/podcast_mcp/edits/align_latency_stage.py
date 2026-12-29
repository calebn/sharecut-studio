"""Folds the per-lane bleed-latency solve into the planned offsets."""

from __future__ import annotations

import collections
import logging
import wave
from collections.abc import Callable, Set
from dataclasses import replace
from pathlib import Path

import numpy as np

from podcast_mcp.edits import align_drift, align_lag_steps
from podcast_mcp.edits.align_clips import _base_shift, _played_shift, _reference_shift_at
from podcast_mcp.edits.align_lag_steps import LATENCY_RATE
from podcast_mcp.edits.align_notes import STEPS_NOT_CORRECTED
from podcast_mcp.edits.align_placement import _planned_geometry
from podcast_mcp.edits.align_plan import (
    BLEED_LAG_KEPT_METHOD,
    BLEED_LAG_METHOD,
    LOCKED_METHODS,
    UNCONFIRMED_HOLD,
    ClipAlignPlan,
)
from podcast_mcp.edits.align_timing import _drift_plan, _piecewise_plan
from podcast_mcp.engines import bleed_lag_segments, bleed_latency
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.envelope_lag import LEVEL_FLOOR_DB, level_envelope_db
from podcast_mcp.engines.level_profile import track_profile
from podcast_mcp.engines.session_timeline import clip_media_key
from podcast_mcp.engines.track_media import clip_media_duration
from podcast_mcp.engines.transcript_align import WordToken
from podcast_mcp.engines.ungated_audio import raw_timeline_samples
from podcast_mcp.models import Clip, EpisodeProject, Track
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.progress import resolve_progress_task

log = logging.getLogger(__name__)


def _planned_moves(
    project: EpisodeProject,
    units: list[tuple[Track, Clip, list[WordToken], float]],
    offsets: dict[tuple[str, str], ClipAlignPlan],
    ref_clips: list[Clip],
) -> dict[str, float]:
    """Seconds each lane will move from its current placement; 0 when its clips disagree.

    A lane whose clips would move apart (pieces of a stepped lane re-scored one by one) is
    measured where it sits, so the bleed decision still covers every clip.
    """
    moves: dict[str, set[float | None]] = collections.defaultdict(set)
    for track, clip, _tokens, _dur in units:
        plan = offsets[(track.id, clip.id)]
        lane = [c for c in project.clips if c.track_id == track.id] or [clip]
        geom = (
            None
            if plan.method == UNCONFIRMED_HOLD
            else _planned_geometry(
                project,
                track,
                clip,
                plan,
                media_readers=collections.Counter(clip_media_key(project, c) for c in lane),
                ref_clips=ref_clips,
                media_dur=clip_media_duration(project, track, clip),
            )
        )
        moves[track.id].add(
            None if geom is None else round(geom[2] - geom[0] - _base_shift(clip), 6)
        )
    agreed: dict[str, float] = {}
    for track_id, shifts in moves.items():
        move = next(iter(shifts)) if len(shifts) == 1 else None
        agreed[track_id] = 0.0 if move is None else move
    return agreed


def _bleed_latency_stage(
    project: EpisodeProject,
    units: list[tuple[Track, Clip, list[WordToken], float]],
    offsets: dict[tuple[str, str], ClipAlignPlan],
    ref_track_id: str,
    ref_clips: list[Clip],
    settings: bleed_latency.LatencySettings,
    *,
    realign: bool,
    clocked: Set[str] = frozenset(),
    check: Callable[[], None] = lambda: None,
) -> tuple[
    bleed_latency.LatencySolution | None, Callable[..., dict[str, bleed_lag_segments.LagSteps]]
]:
    """Solve each lane's latency near its planned placement and fold the decision into the plans.

    Returns the solve and the second half, which searches for steps and writes ``offsets``: a
    caller that only needs the solve (the lane clocks replace every plan) never pays for it.

    Latencies come back against where each lane sits now. ``apply`` places the lane
    there minus its latency (method ``bleed_lag``); on a manifest-pinned lane it is a
    proposal instead. ``propose`` keeps the plan and carries the target as
    ``candidate_offset_sec`` with the reason in ``proposal``. ``flag`` keeps the plan.
    An ``aligned`` lane does not move: a plan that would have moved it becomes
    ``bleed_lag_kept``. A lane whose latency steps (``bleed_lag_segments``) gets one plan
    per clip from its segments instead, and the second half returns those segments per lane.
    A lane whose clean drift moves a clip past the deadband is placed on its latency line with
    a drift rate instead (:mod:`edits.align_drift`).

    ``clocked`` names the lanes the lane clocks will place. When they cover every lane but the
    reference, no steps are searched and only manifest-pinned lanes take their decision.
    """
    moves = _planned_moves(project, units, offsets, ref_clips)
    sources: dict[Path, np.ndarray] = {}

    def samples_of(track_id: str) -> np.ndarray:
        return raw_timeline_samples(project, track_id, sources=sources, sample_rate=LATENCY_RATE)

    levels: dict[str, np.ndarray] = {}
    references: dict[str, float] = {}
    measured: dict[str, float] = {}
    try:
        for track_id, move in moves.items():
            samples = samples_of(track_id)
            profile = track_profile(samples, LATENCY_RATE)
            references[track_id] = profile.path_reference_db
            envelope = level_envelope_db(
                samples * np.float32(profile.voice_gain),
                sample_rate=LATENCY_RATE,
                frame_sec=bleed_latency.FRAME_SEC,
                hop_sec=bleed_latency.HOP_SEC,
            )
            hops = round(move / bleed_latency.HOP_SEC)
            measured[track_id] = hops * bleed_latency.HOP_SEC
            levels[track_id] = (
                np.concatenate([np.full(hops, LEVEL_FLOOR_DB), envelope])
                if hops >= 0
                else envelope[-hops:]
            )
    except (OSError, ValueError, wave.Error, CalledProcessError) as exc:
        log.debug("align_tracks: bleed latency skipped: %s", exc)
        return None, lambda clocked=clocked: {}
    solution = bleed_latency.measure_bleed_latency(
        levels, ref_track_id, settings, measured, references=references
    )
    sources.clear()  # minutes can pass before the second half; it reads them again

    def steps(clocked: Set[str] = clocked) -> dict[str, bleed_lag_segments.LagSteps]:
        check()
        if not moves.keys() - {ref_track_id, *clocked}:
            # The lane clocks leave a pinned lane's plan alone, so its proposal comes from here.
            pinned = [u for u in units if offsets[(u[0].id, u[1].id)].method == "manual"]
            return _fold_latency(
                project,
                pinned,
                offsets,
                solution,
                {},
                measured,
                ref_clips,
                settings,
                realign=realign,
            )
        with resolve_progress_task(
            "align_tracks", "Aligning conversation", prefer_parent=True
        ) as prog:
            prog.set_phase("latency_steps", "Looking for latency steps…")
            for track_id in moves:
                samples_of(track_id)
            lanes = align_lag_steps.stepped_lanes(
                project, solution, levels, references, measured, sources, settings, check
            )
        return _fold_latency(
            project, units, offsets, solution, lanes, measured, ref_clips, settings, realign=realign
        )

    return solution, steps


def _fold_latency(
    project: EpisodeProject,
    units: list[tuple[Track, Clip, list[WordToken], float]],
    offsets: dict[tuple[str, str], ClipAlignPlan],
    solution: bleed_latency.LatencySolution,
    lanes: dict[str, bleed_lag_segments.LagSteps],
    measured: dict[str, float],
    ref_clips: list[Clip],
    settings: bleed_latency.LatencySettings,
    *,
    realign: bool,
) -> dict[str, bleed_lag_segments.LagSteps]:
    """Write each lane's latency decision into ``offsets``; returns the stepped lanes' segments."""
    stepped: dict[str, bleed_lag_segments.LagSteps] = {}
    ref_track_id = solution.reference_track_id
    for track, clip, _tokens, _dur in units:
        found = solution.track(track.id)
        if (
            track.id == ref_track_id
            or found is None
            or found.latency_sec is None
            or found.decision == "flag"
        ):
            continue
        key = (track.id, clip.id)
        plan = offsets[key]
        current = _played_shift(clip) - _reference_shift_at(clip, ref_clips)
        steps = lanes.get(track.id)
        lane = clips_for_track(project, track.id)
        line = align_drift.drift_line(found, clip, lane, measured[track.id], settings)
        if line is not None and found.decision != "propose" and plan.method != "manual":
            offsets[key] = _drift_plan(plan, clip, line, ref_clips, found)
            continue
        if steps and plan.method != "manual":
            offsets[key] = _piecewise_plan(
                plan,
                clip,
                steps,
                _reference_shift_at(clip, ref_clips),
                settings,
                media_dur=None if realign else clip_media_duration(project, track, clip),
            )
            stepped[track.id] = steps
            continue
        target = current - found.latency_sec
        if found.reason == "aligned":
            if plan.method not in LOCKED_METHODS:
                offsets[key] = replace(
                    plan,
                    offset_sec=current,
                    method=BLEED_LAG_KEPT_METHOD,
                    detail=(
                        f"bleed lag {found.latency_sec * 1000:+.1f} ms where the lane sits, "
                        f"inside the {settings.deadband_sec * 1000:.0f} ms deadband; "
                        f"kept instead of {plan.method}: {plan.detail}"
                        f"{'; ' + STEPS_NOT_CORRECTED if found.stepped and clip.timing else ''}"
                    ),
                )
            continue
        note = f"bleed lag: {found.note()}"
        if found.decision == "apply" and plan.method != "manual":
            offsets[key] = replace(
                plan,
                offset_sec=target,
                method=BLEED_LAG_METHOD,
                detail=f"{note}; instead of {plan.method}: {plan.detail}",
            )
            continue
        plan.candidate_offset_sec = target
        plan.proposal = (
            "manifest pin kept; align.realign to apply"
            if found.decision == "apply"
            else found.note()
        )
        plan.detail = f"{plan.detail}; {note}; candidate {target:+.3f}s"
    return stepped
