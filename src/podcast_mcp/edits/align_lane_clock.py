"""Puts lanes whose latency steps or drifts on the reference's clock (#5589).

:mod:`podcast_mcp.engines.bleed_lag_session` reads each lane's rate and steps together from the
files; this turns them into clip plans: one offset and one timing map per clip, with the rate as
``drift_ppm`` and each step in a silence. Where no lane steps or drifts, only the steps and
whole-lane moves the older solve gave lanes already in place are taken back (:func:`disputed`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import NamedTuple

import numpy as np

from podcast_mcp.edits.align_clips import (
    _base_shift,
    _reference_shift_at,
    dialogue_align_units,
    fixed_reference,
    pick_reference_track,
)
from podcast_mcp.edits.align_lag_steps import LATENCY_RATE, SILENCE_RATE
from podcast_mcp.edits.align_plan import (
    BLEED_LAG_KEPT_METHOD,
    BLEED_LAG_METHOD,
    UNSURE_METHODS,
    AlignResult,
    ClipAlignPlan,
    guessed,
)
from podcast_mcp.edits.align_timing import _same_steps, _timing_for
from podcast_mcp.engines import bleed_lag_path, bleed_lag_segments, bleed_lag_session, bleed_latency
from podcast_mcp.engines.bleed_lag_wave import whitened
from podcast_mcp.engines.clip_sources import resolve_clip_audio_path
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.envelope_lag import PEER_OPEN_DB, stream_level_and_peak_db
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.level_profile import (
    VOICE_FLOOR_OVER_ROOM_DB,
    LevelProfile,
    track_profile,
)
from podcast_mcp.engines.transcript_align import raise_if_cancelled
from podcast_mcp.engines.ungated_audio import load_mono_full
from podcast_mcp.models import Clip, EpisodeProject, Track
from podcast_mcp.models.clip_timing import ClipTiming
from podcast_mcp.util.parallel import Ahead
from podcast_mcp.util.pcm_stream import NoAudioDecodedError
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.progress import resolve_progress_task

log = logging.getLogger(__name__)

# Under a second of doubtful speech is a word or two: not worth sending the host to listen.
UNSURE_NOTE_SEC = 1.0
# Under a minute of comparable talk, a step can pass between two phrases unseen.
SPARSE_SEC = 60.0
# Samples levelled at a time (a minute): each one's frames overlap six deep in float64.
LEVEL_CHUNK = 60 * LATENCY_RATE
_DOUBTS: tuple[bleed_latency.TrackReason, ...] = ("conflict", "copy_later")
# Highest a lane's silence may sit under its voice, however loud its room.
QUIET_UNDER_VOICE_DB = 20.0
_GRID = {"frame_sec": bleed_latency.FRAME_SEC, "hop_sec": bleed_latency.HOP_SEC}


def _lane_file(project: EpisodeProject, track: Track, clips: list[Clip]) -> Path | None:
    """The one file every clip of the lane reads."""
    paths = {resolve_clip_audio_path(project, track, clip) for clip in clips}
    return next(iter(paths)) if len(paths) == 1 else None


def _open_db(profile: LevelProfile) -> float:
    """The level (over the lane's voice) that its own talk is told from its silence by.

    A gated lane is silent between phrases. An open mic holds room tone and the others' voices
    there, well over the gate level: silence is then what stays within the room's own flicker.
    """
    room_db = profile.room_db + VOICE_FLOOR_OVER_ROOM_DB - profile.path_reference_db
    return max(PEER_OPEN_DB, min(room_db, -QUIET_UNDER_VOICE_DB))


def _shift_hops(clips: list[Clip], size: int) -> np.ndarray:
    """How many hops later than in the file each of ``size`` frames plays; cut audio in between."""
    pieces = sorted((*piece, clip.time_scale) for clip in clips for piece in clip.virtual_pieces())
    knots = [
        (sec, at - start + (sec - start) * (scale - 1.0))
        for start, end, at, scale in pieces
        for sec in (start, end)
    ]
    secs, shifts = zip(*knots, strict=True)
    return np.interp(np.arange(size) * bleed_latency.HOP_SEC, secs, shifts) / bleed_latency.HOP_SEC


def _recording(
    path: Path, clips: list[Clip]
) -> tuple[bleed_lag_session.Recording, LevelProfile] | None:
    """The file's envelope and waveform; None when it decodes to no samples."""
    try:
        samples = load_mono_full(path, sample_rate=LATENCY_RATE)
    except NoAudioDecodedError:
        return None
    profile = track_profile(samples, LATENCY_RATE)
    gain = np.float32(profile.voice_gain)
    level, peak = stream_level_and_peak_db(
        (samples[at : at + LEVEL_CHUNK] * gain for at in range(0, samples.size, LEVEL_CHUNK)),
        sample_rate=LATENCY_RATE,
        **_GRID,
    )
    spurts = bleed_lag_segments.talk_spurts(level, peak, _open_db(profile))
    blocks = bleed_lag_path.Blocks.of(*spurts, level.size)
    wave = whitened(
        samples[: level.size * round(bleed_latency.HOP_SEC * LATENCY_RATE)],
        sample_rate=LATENCY_RATE,
    )
    shift = _shift_hops(clips, level.size)
    return (
        bleed_lag_session.Recording(level, blocks, profile.path_reference_db, wave, shift),
        profile,
    )


def session_clock(
    project: EpisodeProject,
    settings: bleed_latency.LatencySettings,
    solved: bleed_latency.LatencySolution | None,
    cancel_check: Callable[[], bool] | None = None,
    *,
    realign: bool = False,
) -> bleed_lag_session.SessionClock | None:
    """Each lane's latency behind the best reference, or None where it cannot be trusted.

    Measured from whole files, so it needs lanes that read one file each. A Host or a pinned lane
    stays the reference even when it is the one that steps (``realign`` lifts the pin).

    ``solved`` is what one latency per lane made of the same bleed. Where that found pairs in
    conflict or copies a loudspeaker explains (``_DOUBTS``), its flags stand unless every lane
    here is heard both ways: one direction cannot tell a late lane from a late copy.
    """
    tracks = list({t.id: t for t, _c, _tok, _d in dialogue_align_units(project)}.values())
    files: dict[str, tuple[Path, LevelProfile]] = {}
    recordings: dict[str, bleed_lag_session.Recording] = {}

    def check() -> None:
        raise_if_cancelled(cancel_check)

    def checked(chunks: Iterable[np.ndarray], check: Callable[[], None]) -> Iterator[np.ndarray]:
        for chunk in chunks:
            check()
            yield chunk

    def full_band(track_id: str, check: Callable[[], None]) -> bleed_lag_path.Blocks:
        path, profile = files[track_id]
        gain = np.float32(profile.voice_gain)
        with closing(FFmpegEngine().stream_mono_f32(path, sample_rate=SILENCE_RATE)) as stream:
            heard, peak = stream_level_and_peak_db(
                (chunk * gain for chunk in checked(stream, check)),
                sample_rate=SILENCE_RATE,
                **_GRID,
            )
        size = recordings[track_id].level.size
        spurts = bleed_lag_segments.talk_spurts(heard[:size], peak, _open_db(profile))
        found = bleed_lag_path.Blocks.of(*spurts, size)
        # The two decodes can disagree about talk that barely clears the gate.
        return found if found.count else recordings[track_id].blocks

    usual = pick_reference_track(tracks)
    with (
        resolve_progress_task("align_tracks", "Aligning conversation", prefer_parent=True) as prog,
        Ahead(full_band, check) as ahead,
    ):
        prog.set_phase("lane_clocks", "Reading each lane's clock and latency steps…")
        try:
            for track in tracks:
                check()
                clips = clips_for_track(project, track.id)
                path = _lane_file(project, track, clips)
                if path is None:
                    return None
                prog.message(f"Reading {track.id}'s recording…")
                read = _recording(path, clips)
                if read and read[0].blocks.count:
                    recordings[track.id], files[track.id] = read[0], (path, read[1])
            if usual.id not in recordings:
                return None
            found = bleed_lag_session.solve_session(
                recordings,
                sorted(recordings, key=lambda t: (t != usual.id, -recordings[t].level.size, t)),
                settings,
                pinned=fixed_reference(project, usual, realign=realign),
                full_band=ahead.get,
                expect=ahead.start,
                check=check,
                report=lambda lane, other: prog.message(f"Comparing {lane} with {other}…"),
            )
        except (OSError, CalledProcessError) as exc:
            log.warning("align_tracks: lane clocks skipped, a file could not be read: %s", exc)
            return None
    if not found.steady and any(c.timing for c in clips_for_track(project, found.reference)):
        return None
    doubted = solved is not None and any(track.reason in _DOUBTS for track in solved.tracks)
    if doubted and not all(lane.mutual for lane in found.lanes.values()):
        return None
    return found


def disputed(
    project: EpisodeProject,
    result: AlignResult,
    clock: bleed_lag_session.SessionClock,
    settings: bleed_latency.LatencySettings,
) -> bleed_lag_session.SessionClock | None:
    """The lanes ``result`` steps or moves that a steady ``clock`` finds in place already.

    The older solve reads lags from levels alone. In a real room, reverberation and open mics
    bend those by more than it asks of a step, on lanes that never moved. Steps go wherever the
    clock holds the lane still, those of an earlier run too. One move for the whole lane goes
    only where both voices are heard and put the lane where it sits.
    """
    stepped = {c.track_id for c in project.clips if c.timing and c.timing.steps}
    stepped |= result.lag_segments.keys()
    references = clips_for_track(project, clock.reference)
    clips = {(c.track_id, c.id): c for t in clock.lanes for c in clips_for_track(project, t)}
    for plan in result.plans:
        clip = clips.get((plan.track_id, plan.clip_id))
        if clip is None or plan.method != BLEED_LAG_METHOD or not clock.lanes[clip.track_id].mutual:
            continue
        lane = clock.lanes[clip.track_id]
        shift = _reference_shift_at(clip, references)
        if (
            _lane_plan(plan, clip, lane, lane.segments(), shift, settings).method
            == BLEED_LAG_KEPT_METHOD
        ):
            stepped.add(clip.track_id)
    lanes = {track: lane for track, lane in clock.lanes.items() if track in stepped}
    return replace(clock, lanes=lanes, set_aside=None) if lanes else None


def unconfirmed_note(
    result: AlignResult, clock: bleed_lag_session.SessionClock | None
) -> str | None:
    """Names the lanes stepped or re-timed on levels alone, which the waveforms could not check."""
    read = clock.lanes.keys() if clock else set()
    drifting = {p.track_id for p in result.plans if p.timing and p.timing.drift_ppm}
    notes = [
        f"{', '.join(lanes)}: {what} not confirmed by the waveforms (listen {when})"
        for what, when, found in (
            ("latency steps", "after pauses", result.lag_segments.keys()),
            ("clock drift", "at the start, middle and end", drifting - result.lag_segments.keys()),
        )
        if (lanes := sorted(found - read))
    ]
    return "; ".join(notes) or None


def _linked_groups(
    result: AlignResult, clock: bleed_lag_session.SessionClock | None
) -> list[set[str]]:
    links = [
        {p.source_track_id, p.mic_track_id}
        for p in (result.latency.pairs if result.latency else ())
        if p.reason in ("consistent", "drifting")
    ]
    links += [{clock.reference, lane} for lane in clock.lanes] if clock else []
    groups: list[set[str]] = []
    for link in links:
        joined = [group for group in groups if group & link]
        groups = [group for group in groups if group not in joined]
        groups.append(link.union(*joined))
    return groups


class _Off(NamedTuple):
    apart_sec: float
    moved: bool
    confirmed: bool


def _off_lanes(
    before: EpisodeProject,
    after: EpisodeProject,
    result: AlignResult,
    clock: bleed_lag_session.SessionClock,
    settings: bleed_latency.LatencySettings,
) -> dict[str, _Off]:
    """Lanes a steady ``clock`` reads off the place this run leaves them, and by how much."""
    placed = {(p.track_id, p.clip_id): p for p in result.plans}
    references = clips_for_track(before, clock.reference)
    now = clips_for_track(after, clock.reference)
    left_at = {
        (c.track_id, c.id): _base_shift(c) - _reference_shift_at(c, now)
        for track in clock.lanes
        for c in clips_for_track(after, track)
    }
    off: dict[str, _Off] = {}
    for track, lane in clock.lanes.items():
        for clip in clips_for_track(before, track):
            plan = placed.get((track, clip.id))
            if plan is None or plan.method == "manual" or plan.proposal or plan.skipped_reason:
                continue
            shift = _reference_shift_at(clip, references)
            read = _lane_plan(plan, clip, lane, lane.segments(), shift, settings)
            left = left_at[track, clip.id]
            apart = abs(read.offset_sec - left)
            if read.skipped_reason or apart <= settings.tolerance_sec:
                continue
            current = _base_shift(clip) - shift
            found = _Off(
                apart,
                abs(left - current) > settings.deadband_sec,
                abs(read.offset_sec - current) <= settings.tolerance_sec,
            )
            if track not in off or found.apart_sec > off[track].apart_sec:
                off[track] = found
    return off


def _off_advice(lanes: list[str], moved: bool, confirmed: bool) -> str:
    if not moved:
        return (
            "judged from faint bleed, so nothing was moved: listen where those voices answer "
            "each other, and move the clips of the one that sounds off"
        )
    names, them = ", ".join(lanes), "it" if len(lanes) == 1 else "them"
    if confirmed:
        return (
            f"this run moved {names} off where faint bleed had {them}: listen where those "
            f"voices answer each other, and undo the move if {them} sounded right before"
        )
    return (
        f"this run moved {names}, and faint bleed reads {them} elsewhere: listen where those "
        "voices answer each other, and move the clips of the one that sounds off"
    )


def _shift_changes(before: EpisodeProject, after: EpisodeProject) -> dict[str, list[float]]:
    was = {(c.track_id, c.id): _base_shift(c) for c in before.clips}
    changes: dict[str, list[float]] = {}
    for clip in after.clips:
        if (key := (clip.track_id, clip.id)) in was:
            changes.setdefault(clip.track_id, []).append(_base_shift(clip) - was[key])
    return changes


def _together_advice(
    group: set[str], changes: dict[str, list[float]], settings: bleed_latency.LatencySettings
) -> str:
    names = ", ".join(sorted(group))
    together = (
        f"listen where those voices answer each other, and move the clips of {names} together"
    )
    moves = [change for lane in group for change in changes.get(lane, ())]
    apart = max(moves, default=0.0) - min(moves, default=0.0)
    if apart <= settings.tolerance_sec:
        return (
            f"listen where those voices answer each other: get {names} in time with each other "
            "if they are not, then move their clips together"
        )
    return (
        f"this run changed the timing between {' and '.join(sorted(group))} by "
        f"{apart * 1000:.0f} ms: first get them in time with each other, and undo the move "
        f"if they were in time before; then {together}"
    )


def _unchecked_notes(
    before: EpisodeProject,
    after: EpisodeProject,
    result: AlignResult,
    groups: list[set[str]],
    settings: bleed_latency.LatencySettings,
    movers: set[str],
) -> list[str]:
    if not groups:
        return []
    main = next(
        (group for group in groups if result.reference_track_id in group), max(groups, key=len)
    )
    flagged = {
        t.track_id
        for t in (result.latency.tracks if result.latency else ())
        if t.decision != "keep"
    }
    own = {(c.track_id, c.id) for c in after.clips}
    plans = [
        p
        for p in result.plans
        if (p.track_id, p.clip_id) in own
        and p.track_id not in main | flagged
        and p.method != "manual"
        and p.room_offset_sec is None
    ]
    unchecked = {p.track_id for p in plans}
    placed = {
        p.track_id: p.move_sec
        for p in sorted(plans, key=lambda p: abs(p.move_sec))
        if guessed(p.method)
        and p.method not in UNSURE_METHODS
        and not p.skipped_reason
        and (p.track_id, p.clip_id) not in result._retained_timed_clips
        and abs(p.move_sec) > 1e-3
    }
    changes = _shift_changes(before, after)
    notes = []
    for group in sorted((g for g in groups if g is not main), key=min):
        lanes = sorted(group & unchecked)
        if not lanes:
            continue
        unchecked -= group
        others = "each other" if len(lanes) > 1 else ", ".join(sorted(group - set(lanes)))
        moves = "".join(
            f"; {lane} was placed {placed[lane]:+.2f}s by words and pauses alone"
            for lane in lanes
            if lane in placed
        )
        movers |= group
        notes.append(
            f"{', '.join(lanes)}: compared with {others} but not with "
            f"{', '.join(sorted(main))}{moves} ({_together_advice(group, changes, settings)})"
        )
    notes += [
        f"{lane}: placed {placed[lane]:+.2f}s by words and pauses alone and not checked against "
        "the other mics (listen where voices answer each other, and move its clips if it sounds "
        "early or late)"
        for lane in sorted(unchecked & placed.keys())
    ]
    movers |= unchecked
    if silent := sorted(unchecked - placed.keys()):
        notes.append(
            f"{', '.join(silent)}: timing not checked, no clear reading against the other "
            "mics (listen where voices answer each other, and move the clips of one that sounds "
            "early or late)"
        )
    return notes


def unverified_note(
    before: EpisodeProject,
    after: EpisodeProject,
    result: AlignResult,
    clock: bleed_lag_session.SessionClock | None,
    settings: bleed_latency.LatencySettings,
) -> str | None:
    movers: set[str] = set()
    groups = _linked_groups(result, clock)
    notes = _unchecked_notes(before, after, result, groups, settings, movers)
    if clock and clock.steady:
        found: dict[tuple[bool, bool], dict[str, float]] = {}
        for lane, off in sorted(_off_lanes(before, after, result, clock, settings).items()):
            kind = off.moved, off.moved and off.confirmed
            found.setdefault(kind, {})[lane] = off.apart_sec
        for (moved, confirmed), lanes in found.items():
            pairs = "; ".join(
                f"{' and '.join(sorted((lane, clock.reference)))} may be about "
                f"{apart * 1000:.0f} ms out of step"
                for lane, apart in lanes.items()
            )
            notes.append(f"{pairs} ({_off_advice(list(lanes), moved, confirmed)})")
            if not confirmed:
                movers |= {*lanes, clock.reference}
    if stuck := sorted(movers & {c.track_id for c in after.clips if c.timeline_start < 1e-3}):
        notes.append(
            f"{', '.join(stuck)}: a clip at 0:00 cannot move earlier (to make one earlier, "
            "move every other lane's clips later instead)"
        )
    return "; ".join(notes) or None


def _lane_plan(
    plan: ClipAlignPlan,
    clip: Clip,
    lane: bleed_lag_session.LaneClock,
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
    # The older solve proposed against its own reference, before this clock placed the lane.
    plan = replace(plan, proposal=None, candidate_offset_sec=None)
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
    clock: bleed_lag_session.SessionClock,
    settings: bleed_latency.LatencySettings,
) -> None:
    """Replace the plans of every lane on ``clock``, and what the older solve said of them.

    A manifest-pinned lane keeps the older solve's plan, proposal and latency decision.
    """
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
    pinned = {p.track_id for p in result.plans if p.method == "manual"}
    placed = {track: lane for track, lane in clock.lanes.items() if track not in pinned}
    result.lag_segments = {
        track: steps for track, steps in result.lag_segments.items() if track not in clock.lanes
    } | {
        track: bleed_lag_segments.LagSteps(pieces[track], round(lane.path.step_cost, 1))
        for track, lane in placed.items()
        if lane.path.steps
    }
    if result.latency is not None:
        # With every lane on moving clocks, only ``clock.stepping`` speaks for the reference.
        others = {t.track_id for t in result.latency.tracks} - {clock.reference}
        overruled = not clock.steady and others <= clock.lanes.keys()
        result.latency = replace(
            result.latency,
            pairs=tuple(
                p
                for p in result.latency.pairs
                if not {p.source_track_id, p.mic_track_id} & placed.keys()
            ),
            tracks=tuple(
                _latency(t, placed[t.track_id])
                if t.track_id in placed
                else replace(t, stepped=False)
                if overruled and t.track_id == clock.reference
                else t
                for t in result.latency.tracks
            ),
            levelled=(),
        )
    notes = [note for track, lane in placed.items() for note in _doubts(track, lane)]
    if clock.stepping:
        notes.append(
            f"{clock.reference} is the reference and its latency steps are not corrected for "
            "the others (listen after pauses)"
        )
    result.steps_note = "; ".join(notes) or None
    if clock.set_aside:
        odd = clock.lanes.get(clock.set_aside)
        how = "drifts" if odd and odd.path.rate else "steps"
        result.reference_note = (
            f"reference is {clock.reference}: {clock.set_aside} {how} against every other "
            "track, so it was set aside as the reference"
        )


def _doubts(track: str, lane: bleed_lag_session.LaneClock) -> list[str]:
    """Where the host has to listen, since the lane's clock may be off there."""
    found = []
    if lane.uncut_sec >= UNSURE_NOTE_SEC:
        found.append(
            f"latency steps are not corrected for {lane.uncut_sec:.0f} s of its audio, "
            "where no silence holds them"
        )
    if lane.unsure_sec >= UNSURE_NOTE_SEC:
        found.append(f"latency not confirmed for {lane.unsure_sec:.0f} s of its audio")
    if not lane.path.steady and lane.heard_sec < SPARSE_SEC:
        found.append(
            f"latency not confirmed between phrases, only {lane.heard_sec:.0f} s of talk "
            "could be compared"
        )
    return [f"{track}: {text} (listen after pauses)" for text in found]


def _latency(
    track: bleed_latency.TrackLatency, lane: bleed_lag_session.LaneClock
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
