"""Puts lanes whose latency steps or drifts on the reference's clock (#5589).

:mod:`podcast_mcp.engines.bleed_lag_path` reads each lane's rate and steps together from the
files; this turns them into clip plans: one offset and one timing map per clip, with the rate as
``drift_ppm`` and each step in a silence. A session where nothing steps or drifts is not touched.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path

import numpy as np

from podcast_mcp.edits.align_clips import (
    _base_shift,
    _reference_shift_at,
    dialogue_align_units,
    pick_reference_track,
)
from podcast_mcp.edits.align_lag_steps import LATENCY_RATE, SILENCE_RATE
from podcast_mcp.edits.align_plan import (
    BLEED_LAG_KEPT_METHOD,
    BLEED_LAG_METHOD,
    AlignResult,
    ClipAlignPlan,
)
from podcast_mcp.edits.align_timing import _same_steps, _timing_for
from podcast_mcp.engines import bleed_lag_path, bleed_lag_segments, bleed_latency
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.envelope_lag import stream_level_and_peak_db
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.level_profile import track_profile
from podcast_mcp.engines.timeline_render import resolve_clip_audio_path
from podcast_mcp.engines.ungated_audio import load_mono_full
from podcast_mcp.models import Clip, EpisodeProject, Track
from podcast_mcp.models.clip_timing import ClipTiming
from podcast_mcp.util.process import CalledProcessError

log = logging.getLogger(__name__)

# Under a second of doubtful speech is a word or two: not worth sending the host to listen.
UNSURE_NOTE_SEC = 1.0
_DOUBTS: tuple[bleed_latency.TrackReason, ...] = ("conflict", "copy_later")
_GRID = {"frame_sec": bleed_latency.FRAME_SEC, "hop_sec": bleed_latency.HOP_SEC}


def _lane_file(project: EpisodeProject, track: Track, clips: list[Clip]) -> Path | None:
    """The one file every clip of the lane reads."""
    paths = {resolve_clip_audio_path(project, track, clip) for clip in clips}
    return next(iter(paths)) if len(paths) == 1 else None


def _recording(path: Path) -> tuple[bleed_lag_path.Recording, np.float32]:
    samples = load_mono_full(path, sample_rate=LATENCY_RATE)
    profile = track_profile(samples, LATENCY_RATE)
    gain = np.float32(profile.voice_gain)
    level, peak = stream_level_and_peak_db(
        [samples * gain],
        sample_rate=LATENCY_RATE,
        **_GRID,
    )
    spurts = bleed_lag_segments._talk_spurts(level, peak)
    blocks = bleed_lag_path.Blocks.of(*spurts, level.size)
    return bleed_lag_path.Recording(level, blocks, profile.path_reference_db), gain


def session_clock(
    project: EpisodeProject,
    settings: bleed_latency.LatencySettings,
    solved: bleed_latency.LatencySolution | None,
) -> bleed_lag_path.SessionClock | None:
    """Each lane's latency behind the best reference, when a lane steps or drifts.

    Measured from whole files, so it needs lanes that read one file each. A track labelled Host
    stays the reference even when it is the one that steps.

    ``solved`` is what one latency per lane made of the same bleed. Where that found pairs in
    conflict or copies a loudspeaker explains (``_DOUBTS``), its flags stand unless every lane
    here is heard both ways: one direction cannot tell a late lane from a late copy.
    """
    tracks = list({t.id: t for t, _c, _tok, _d in dialogue_align_units(project)}.values())
    files: dict[str, tuple[Path, np.float32]] = {}
    recordings: dict[str, bleed_lag_path.Recording] = {}
    try:
        for track in tracks:
            path = _lane_file(project, track, clips_for_track(project, track.id))
            if path is None:
                return None
            recording, gain = _recording(path)
            if recording.blocks.count:
                recordings[track.id], files[track.id] = recording, (path, gain)

        def full_band(track_id: str) -> bleed_lag_path.Blocks:
            path, gain = files[track_id]
            stream = FFmpegEngine().stream_mono_f32(path, sample_rate=SILENCE_RATE)
            heard, peak = stream_level_and_peak_db(
                (chunk * gain for chunk in stream), sample_rate=SILENCE_RATE, **_GRID
            )
            size = recordings[track_id].level.size
            spurts = bleed_lag_segments._talk_spurts(heard[:size], peak)
            return bleed_lag_path.Blocks.of(*spurts, size)

        usual = pick_reference_track(tracks)
        if usual.id not in recordings:
            return None
        found = bleed_lag_path.solve_session(
            recordings,
            sorted(recordings, key=lambda t: (t != usual.id, -recordings[t].level.size, t)),
            settings,
            pinned="host" in ((usual.label or "").lower(), (usual.speaker or "").lower()),
            full_band=full_band,
        )
    except (OSError, ValueError, RuntimeError, CalledProcessError) as exc:
        log.debug("align_tracks: lane clocks skipped: %s", exc)
        return None
    if found is None or any(c.timing for c in clips_for_track(project, found.reference)):
        return None
    if solved and any(track.reason in _DOUBTS for track in solved.tracks):
        if not all(lane.mutual for lane in found.lanes.values()):
            return None
    return found if any(not lane.path.steady for lane in found.lanes.values()) else None


def _lane_plan(
    plan: ClipAlignPlan,
    clip: Clip,
    lane: bleed_lag_path.LaneClock,
    segments: tuple[bleed_lag_segments.LagSegment, ...],
    ref_shift: float,
    settings: bleed_latency.LatencySettings,
) -> ClipAlignPlan:
    """The clip on its lane's clock, or kept when it is already there."""
    rate = lane.path.rate
    ppm = round(-rate * 1e6, 1)
    note = f"latency steps at {lane.path.steps} silences" if lane.path.steps else "steady latency"
    note += f"; clock drift {ppm:+.1f} ppm" if ppm else ""
    timing, level, problem = _timing_for(clip, segments, note)
    current = _base_shift(clip) - ref_shift
    target = level - rate * (clip.source_start - lane.path.origin_sec)
    kept = replace(plan, offset_sec=current, method=BLEED_LAG_KEPT_METHOD, timing=clip.timing)
    if problem:
        return replace(
            kept, detail=f"bleed lag: {note}", skipped_reason=f"{problem}; track left in place"
        )
    if ppm:
        timing = (
            timing.model_copy(update={"drift_ppm": ppm})
            if timing
            else ClipTiming(steps=[], drift_ppm=ppm, evidence=note)
        )
    same_rate = (clip.timing.drift_ppm if clip.timing else 0.0) == ppm
    steps, had = ((t if t and t.steps else None) for t in (timing, clip.timing))
    if same_rate and _same_steps(steps, had) and abs(target - current) <= settings.deadband_sec:
        return replace(kept, detail=f"bleed lag: {note}; already there")
    return replace(
        plan,
        offset_sec=target,
        method=BLEED_LAG_METHOD,
        detail=f"bleed lag: {note}; instead of {plan.method}: {plan.detail}",
        timing=timing,
    )


def place_on_clock(
    project: EpisodeProject,
    result: AlignResult,
    clock: bleed_lag_path.SessionClock,
    settings: bleed_latency.LatencySettings,
) -> None:
    """Replace the plans of every lane on ``clock``, and what the older solve said of them."""
    references = clips_for_track(project, clock.reference)
    clips = {(c.track_id, c.id): c for t in clock.lanes for c in clips_for_track(project, t)}
    pieces = {track: lane.segments() for track, lane in clock.lanes.items()}
    for i, plan in enumerate(result.plans):
        clip = clips.get((plan.track_id, plan.clip_id))
        if clip is None or plan.method == "manual":
            continue
        lane = clock.lanes[plan.track_id]
        shift = _reference_shift_at(clip, references)
        result.plans[i] = _lane_plan(plan, clip, lane, pieces[plan.track_id], shift, settings)
    result.lag_segments = {
        track: bleed_lag_segments.LagSteps(pieces[track], round(lane.path.step_cost, 1))
        for track, lane in clock.lanes.items()
        if lane.path.steps
    }
    if result.latency is not None:
        result.latency = replace(
            result.latency,
            pairs=tuple(
                p
                for p in result.latency.pairs
                if not {p.source_track_id, p.mic_track_id} & clock.lanes.keys()
            ),
            tracks=tuple(
                t if t.track_id not in clock.lanes else _latency(t, clock.lanes[t.track_id])
                for t in result.latency.tracks
            ),
            levelled=(),
        )
    notes = [
        f"{track}: latency not confirmed for {lane.unsure_sec:.0f} s of its audio "
        "(listen after pauses)"
        for track, lane in clock.lanes.items()
        if lane.unsure_sec >= UNSURE_NOTE_SEC
    ]
    if clock.stepping:
        notes.append(
            f"{clock.reference} is the reference and its latency steps are not corrected for "
            "the others (listen after pauses)"
        )
    result.steps_note = "; ".join(notes) or None


def _latency(
    track: bleed_latency.TrackLatency, lane: bleed_lag_path.LaneClock
) -> bleed_latency.TrackLatency:
    return bleed_latency.TrackLatency(
        track.track_id,
        lane.latency_sec(lane.path.origin_sec),
        "latency",
        track.pairs,
        drift_rate_sec_per_sec=lane.path.rate or None,
        latency_at_zero_sec=lane.latency_sec(0.0) if lane.path.rate else None,
        line_rate_sec_per_sec=lane.path.rate or None,
    )
