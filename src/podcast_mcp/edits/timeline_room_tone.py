"""Room-tone fills, bound room-tone pads, and pause-edge effect binding."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.edit_log import archive_timeline_op
from podcast_mcp.edits.pad_binding import PadSeam, reusable_selection
from podcast_mcp.edits.ripple import RippleRemoval, ripple_track_ids
from podcast_mcp.edits.session_air import GeometricPause, MeasuredPause
from podcast_mcp.edits.timeline_segments import insert_gap
from podcast_mcp.engines.clip_origin import origin_resolver
from podcast_mcp.engines.clips_ops import (
    JOIN_GAP_TOLERANCE_SEC,
    clips_for_track,
    new_clip_id,
    remove_timeline_range_from_clips,
    set_track_clips,
    split_clip_at,
    update_timeline_duration,
)
from podcast_mcp.engines.room_tone_pick import OwnQuietSample, SampleAbsent
from podcast_mcp.engines.room_tone_recorded_bed import RecordedBedSample
from podcast_mcp.engines.room_tone_synth import (
    MUTE_FADE_SLACK_SEC,
    RoomToneGapRequest,
    SynthSample,
    register_synth_source,
    room_tone_for_gap,
)
from podcast_mcp.engines.room_tone_tiles import CROSSFADE_MS, tile_span
from podcast_mcp.engines.session_timeline import shift_at
from podcast_mcp.engines.track_media import full_span_clip
from podcast_mcp.models import (
    BoundPadLane,
    Clip,
    ClipJoinMode,
    EpisodeProject,
    FadeCurve,
    RoomToneFill,
)
from podcast_mcp.util.change_summary import change_summary
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.tracks import recording_audio_path, unknown_track


def _edge_on_timeline(
    original: Clip, source_edge: float, side: Literal["left", "right"]
) -> float | None:
    if original.timing is None:
        return source_edge + shift_at(original, source_edge)
    for src_a, src_b, tl_a in original.virtual_pieces():
        if side == "left" and src_a + 1e-6 < source_edge <= src_b + 1e-6:
            return tl_a + (source_edge - src_a) * original.time_scale
        if side == "right" and src_a - 1e-6 <= source_edge < src_b - 1e-6:
            return tl_a + (source_edge - src_a) * original.time_scale
    return None


def _pad_samples(clips: Sequence[Clip]) -> list[dict[str, Any]]:
    return [
        {
            "track_id": clip.track_id,
            "source_id": clip.source_id,
            "source_start": clip.source_start,
            "source_end": clip.source_end,
        }
        for clip in clips
    ]


def fill_with_room_tone(
    project: EpisodeProject,
    track_id: str,
    *,
    sample_duration_sec: float = 0.25,
    min_gap_sec: float = JOIN_GAP_TOLERANCE_SEC,
    within: tuple[float, float] | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Fill timeline gaps between clips with the track's room tone (``engines/room_tone.py``).

    ``within`` limits the fill to the clip-free time inside ``[start, end)``; clips are
    never touched, only gaps between clips count, and a range that fills nothing raises
    ``no_source`` or ``nothing_to_fill``.

    Only gaps wider than ``min_gap_sec`` are filled; the default is the shared join
    tolerance, so a short gap at a join is left alone and plays as silence between the
    render's declick fades (#2496). A gap with no room tone near it stays a gap.
    """
    clips = clips_for_track(project, track_id)
    if within is not None:
        if not project.track_by_id(track_id):
            raise unknown_track(track_id)
        if len(clips) < 2:
            raise CodedValueError("no gap to fill in that range", code="nothing_to_fill")
    if len(clips) < 2:
        return change_summary(
            project, operation="fill_with_room_tone", affected_tracks=[track_id], pad_samples=[]
        )

    track = project.track_by_id(track_id)
    if not track:
        raise unknown_track(track_id)
    if not track.media and track.room_tone is None:
        raise CodedValueError(f"track {track_id} has no media", code="track_has_no_media")

    new_clips: list[Clip] = []
    inserted: list[Clip] = []
    absent: SampleAbsent | None = None
    covered = 0.0
    chosen: list[tuple[float, float]] = []
    for i, clip in enumerate(clips):
        new_clips.append(clip)
        if i + 1 >= len(clips):
            break
        covered = max(covered, clip.timeline_end)
        gap_start = covered
        gap_end = clips[i + 1].timeline_start
        if within is not None:
            gap_start, gap_end = max(gap_start, within[0]), min(gap_end, within[1])
        gap = gap_end - gap_start
        if gap <= min_gap_sec:
            continue
        span = room_tone_for_gap(
            project,
            track_id,
            RoomToneGapRequest(
                gap_sec=gap,
                seed_sec=gap_start,
                near_sec=clip.source_end,
                near_source_id=clip.source_id,
                timeline_sec=gap_start,
                duration_sec=min(sample_duration_sec, gap),
                also_taken=tuple(chosen),
            ),
        )
        if isinstance(span, SampleAbsent):
            absent = span
            continue
        if isinstance(span, OwnQuietSample):
            sample_src, src_end, source_id = span.sample.start, span.sample.end, None
            chosen.append((sample_src, src_end))
        else:
            sample_src, src_end, source_id = span.start, span.end, span.source_id
        fills = _tiled_fill_clips(track_id, source_id, sample_src, src_end, gap_start, gap_end)
        new_clips.extend(fills)
        inserted.extend(fills)

    if within is not None and not inserted:
        if absent is not None:
            raise CodedValueError(f"no room tone available ({absent.cause})", code="no_source")
        raise CodedValueError("no gap to fill in that range", code="nothing_to_fill")
    set_track_clips(project, track_id, sorted(new_clips, key=lambda c: c.timeline_start))
    update_timeline_duration(project)
    # Fill clips duplicate existing source audio; word times are untouched.
    samples = _pad_samples(inserted)
    if inserted:
        archive_timeline_op(
            project,
            operation="fill_with_room_tone",
            track_ids=[track_id],
            params={
                "pad_samples": samples,
                "clips": [{"clip_id": clip.id, "track_id": clip.track_id} for clip in inserted],
            },
        )
    return change_summary(
        project,
        operation="fill_with_room_tone",
        affected_tracks=[track_id],
        pad_samples=samples,
    )


def mute_room_tone_fill(
    project: EpisodeProject, clip: Clip, src_start: float, src_end: float
) -> RoomToneFill | None:
    """Room tone to lay under ``clip``'s muted ``[src_start, src_end)``.

    An unavailable sample leaves this existing in-place mute unfilled.
    """
    lo, hi = max(src_start, clip.source_start), min(src_end, clip.source_end)
    if hi <= lo:
        return None
    length = hi - lo
    span = room_tone_for_gap(
        project,
        clip.track_id,
        RoomToneGapRequest(
            gap_sec=length,
            seed_sec=lo,
            slack_sec=MUTE_FADE_SLACK_SEC,
            near_sec=(lo + hi) / 2.0,
            near_source_id=clip.source_id,
            duration_sec=length,
        ),
    )
    if isinstance(span, SampleAbsent):
        return None
    if isinstance(span, OwnQuietSample):
        start, end, source_id = span.sample.start, span.sample.end, None
    else:
        start, end, source_id = span.start, span.end, span.source_id
    return RoomToneFill(start_s=start, end_s=end, source_id=source_id)


@dataclass(frozen=True)
class LaneSample:
    track_id: str
    selection: OwnQuietSample | RecordedBedSample
    seam: PadSeam


@dataclass(frozen=True)
class LaneWithoutPlayback:
    track_id: str


@dataclass(frozen=True)
class LaneUnavailable:
    track_id: str
    cause: SampleAbsent | str


@dataclass(frozen=True)
class PauseEdgeFade:
    track_id: str
    source_id: str | None
    source_sec: float
    side: Literal["left", "right"]
    milliseconds: int
    _media: Path = field(repr=False)
    timeline_sec: float
    source_start: float
    source_end: float
    inherited_ms: int


@dataclass(frozen=True)
class RoomTonePad:
    at_time: float
    seconds: float
    lanes: tuple[LaneSample | LaneWithoutPlayback | LaneUnavailable, ...]


def _project_pad_lane(
    project: EpisodeProject,
    tid: str,
    at_time: float,
    removal: RippleRemoval | None,
    *,
    defaults: EffectiveConfig,
) -> list[Clip] | LaneUnavailable:

    track = project.track_by_id(tid)
    clips = clips_for_track(project, tid)
    if not clips and track is not None and not track.timeline_empty and track.media:
        duration = track.media.duration_sec
        if duration is None or not math.isfinite(duration) or duration <= 0:
            return LaneUnavailable(tid, "media_extent_unavailable")
        if tid in map(origin_resolver(project), project.clips):
            return LaneUnavailable(tid, "implicit_playback_with_parked_source")
        clips = [full_span_clip(tid, duration)]
    if removal:
        for start, end in sorted(removal.spans, reverse=True):
            clips = remove_timeline_range_from_clips(clips, start, end, defaults=defaults)
    else:
        clips = [
            piece
            for clip in clips
            for piece in (
                split_clip_at(clip, at_time, defaults=defaults)
                if clip.timeline_start + 1e-9 < at_time < clip.timeline_end - 1e-9
                else [clip]
            )
        ]
    return clips


def bind_pause_effects(
    project: EpisodeProject,
    at_time: float,
    removal: RippleRemoval,
    *,
    observation: GeometricPause | MeasuredPause,
    splice_fade_ms: int,
    defaults: EffectiveConfig,
) -> tuple[PauseEdgeFade, ...] | LaneUnavailable:
    """Bind finite effects to canonical survivors, preserving authored source fades."""

    duration = sum(end - start for start, end in removal.spans)
    fades: list[PauseEdgeFade] = []
    for tid in ripple_track_ids(project, removal.edited_track_ids):
        clips = _project_pad_lane(project, tid, at_time, removal, defaults=defaults)
        if isinstance(clips, LaneUnavailable):
            return clips
        originals = clips_for_track(project, tid)
        track = project.track_by_id(tid)
        if not originals and clips and track is not None and track.media is not None:
            extent = track.media.duration_sec
            if extent is None or not math.isfinite(extent):
                return LaneUnavailable(tid, "media_extent_unavailable")
            originals = [full_span_clip(tid, extent)]
        for clip in clips:
            for side in ("left", "right"):
                timeline_edge = clip.timeline_end if side == "left" else clip.timeline_start
                if abs(timeline_edge - at_time) > 1e-6:
                    continue
                source_edge = clip.source_end if side == "left" else clip.source_start
                try:
                    media = recording_audio_path(project, tid, clip.source_id).resolve(strict=True)
                except (CodedError, OSError, ValueError):
                    return LaneUnavailable(tid, "effect_media_unavailable")
                before_edge = at_time if side == "left" else at_time + duration
                matches = [
                    original
                    for original in originals
                    if original.source_id == clip.source_id
                    and original.source_start - 1e-6 <= clip.source_start
                    and original.source_end + 1e-6 >= clip.source_end
                    and (placed := _edge_on_timeline(original, source_edge, side)) is not None
                    and abs(placed - before_edge) <= 1e-6
                ]
                if len(matches) != 1 or track is None:
                    return LaneUnavailable(tid, "effect_source_geometry")
                original = matches[0]
                authored_edge = original.source_end if side == "left" else original.source_start
                inherited = (
                    (original.fade_out_ms if side == "left" else original.fade_in_ms)
                    if abs(source_edge - authored_edge) <= 1e-6
                    else 0
                )
                activity = [
                    sound
                    for sound in observation.activity
                    if sound.track_id == tid
                    and sound.media is not None
                    and same_recording(sound.media, media)
                ]
                footprint_s = (
                    clip.source_end - clip.source_start
                    if clip.timing is None
                    else clip.timeline_end - clip.timeline_start
                )
                original_start = before_edge - footprint_s if side == "left" else before_edge
                original_end = before_edge if side == "left" else before_edge + footprint_s
                if side == "left":
                    quiet_start = max(
                        [original_start]
                        + [
                            min(sound.hi, before_edge)
                            for sound in activity
                            if sound.lo < before_edge - 1e-6 and sound.hi > original_start
                        ]
                    )
                    capacity = max(0.0, before_edge - quiet_start)
                else:
                    quiet_end = min(
                        [original_end]
                        + [
                            max(sound.lo, before_edge)
                            for sound in activity
                            if sound.hi > before_edge + 1e-6 and sound.lo < original_end
                        ]
                    )
                    capacity = max(0.0, quiet_end - before_edge)
                capacity_ms = max(0, math.floor(capacity * 1000.0 + 1e-6))
                if min(inherited, footprint_s * 1000.0) > capacity_ms + 1e-6:
                    return LaneUnavailable(tid, "unsafe_inherited_fade")
                milliseconds = max(inherited, min(splice_fade_ms, capacity_ms))
                edge_a, edge_b, _ = clip.virtual_pieces()[-1 if side == "left" else 0]
                footprint = min(
                    milliseconds / 1000.0,
                    clip.source_end - clip.source_start,
                    footprint_s,
                    edge_b - edge_a,
                )
                fades.append(
                    PauseEdgeFade(
                        tid,
                        clip.source_id,
                        source_edge,
                        "left" if side == "left" else "right",
                        milliseconds,
                        media,
                        at_time,
                        source_edge - footprint if side == "left" else source_edge,
                        source_edge if side == "left" else source_edge + footprint,
                        inherited,
                    )
                )
    return tuple(fades)


def pad_seam(
    project: EpisodeProject,
    tid: str,
    at_time: float,
    request_sec: float,
    *,
    defaults: EffectiveConfig,
) -> PadSeam | LaneWithoutPlayback | LaneUnavailable:
    """What a pad at ``at_time`` asks of lane ``tid``: where its room tone is looked for."""
    clips = _project_pad_lane(project, tid, at_time, None, defaults=defaults)
    if isinstance(clips, LaneUnavailable):
        return clips
    if not clips:
        return LaneWithoutPlayback(tid)
    left = [c for c in clips if abs(c.timeline_end - at_time) <= 1e-6]
    right = [c for c in clips if abs(c.timeline_start - at_time) <= 1e-6]
    if not left:
        before = [c for c in clips if c.timeline_end <= at_time + 1e-6]
        left = [max(before, key=lambda c: c.timeline_end)] if before else []
    if not right:
        after = [c for c in clips if c.timeline_start >= at_time - 1e-6]
        right = [min(after, key=lambda c: c.timeline_start)] if after else []
    seam = left[-1] if left else right[0] if right else None
    if seam is None:
        return LaneUnavailable(tid, "missing_seam")
    near = seam.source_end if left else seam.source_start
    return PadSeam(near, seam.source_id, request_sec, at_time)


def room_tone_pad(
    project: EpisodeProject,
    at_time: float,
    seconds: float,
    *,
    sample_duration_sec: float | None = None,
    avoid: Mapping[str, Sequence[tuple[float, float]]] | None = None,
    also_taken: Mapping[str, Sequence[tuple[float, float]]] | None = None,
    bound: Mapping[str, BoundPadLane] | None = None,
    defaults: EffectiveConfig,
) -> RoomTonePad:
    """Pick every lane's sample at the current seam before inserting a pad.

    ``bound`` is the edit's bound lanes (``pad_binding.usable_lanes``): a lane that still
    answers this seam plays its bound sample, with the tile seed it was bound with, instead
    of a fresh pick. ``also_taken`` is, per track, source the caller knows other pads will
    play that the project does not yet.
    """
    request_sec = min(seconds, sample_duration_sec) if sample_duration_sec else seconds
    lanes: list[LaneSample | LaneWithoutPlayback | LaneUnavailable] = []
    for tid in ripple_track_ids(project):
        at_seam = pad_seam(project, tid, at_time, request_sec, defaults=defaults)
        if not isinstance(at_seam, PadSeam):
            lanes.append(at_seam)
            continue
        excluded = list((avoid or {}).get(tid, ()))
        kept = (bound or {}).get(tid)
        if kept is not None and (held := reusable_selection(project, tid, kept, at_seam, excluded)):
            lanes.append(LaneSample(tid, held, replace(at_seam, seed_sec=kept.seed_sec)))
            continue
        selected = room_tone_for_gap(
            project,
            tid,
            RoomToneGapRequest(
                gap_sec=seconds,
                seed_sec=at_time,
                near_sec=at_seam.near_sec,
                near_source_id=at_seam.near_source_id,
                timeline_sec=at_time,
                duration_sec=request_sec,
                avoid=excluded,
                also_taken=(also_taken or {}).get(tid, ()),
            ),
        )
        lanes.append(
            LaneUnavailable(tid, selected)
            if isinstance(selected, SampleAbsent)
            else LaneSample(tid, selected, at_seam)
        )
    return RoomTonePad(at_time, seconds, tuple(lanes))


def _tiled_fill_clips(
    track_id: str,
    source_id: str | None,
    span_start: float,
    span_end: float,
    gap_start: float,
    gap_end: float,
    seed_sec: float | None = None,
) -> list[Clip]:
    """Clips that fill ``[gap_start, gap_end)`` from ``[span_start, span_end)`` of a source.

    The edges fade for 10 ms. The joins between repeats of a span shorter than the gap blend
    over ``CROSSFADE_MS``, borrowing only audio inside the span. ``seed_sec`` (the gap's
    start when None) orders the tiles.
    """
    tiles = tile_span(
        span_start,
        span_end,
        gap_end - gap_start,
        seed_sec=gap_start if seed_sec is None else seed_sec,
    )
    clips: list[Clip] = []
    t = gap_start
    for index, tile in enumerate(tiles):
        blends_in, blends_out = tile.reach_in > 0, tile.reach_out > 0
        clips.append(
            Clip(
                id=new_clip_id(),
                track_id=track_id,
                source_start=tile.source_start,
                source_end=tile.source_start + tile.length,
                timeline_start=t,
                source_id=source_id,
                fade_in_ms=CROSSFADE_MS if blends_in else (10 if index == 0 else 0),
                fade_out_ms=CROSSFADE_MS if blends_out else (10 if index + 1 == len(tiles) else 0),
                fade_in_curve=FadeCurve.LINEAR,
                fade_out_curve=FadeCurve.LINEAR,
                join_in_mode=ClipJoinMode.CROSSFADE if blends_in else ClipJoinMode.FADE,
            )
        )
        t += tile.length
    return clips


def insert_bound_room_tone_pad(
    project: EpisodeProject,
    pad: RoomTonePad,
    *,
    defaults: EffectiveConfig,
    tracks: list[str] | None = None,
) -> dict[str, Any]:
    """Insert one common gap and tile exactly the samples already measured."""
    at_time, duration_sec = pad.at_time, pad.seconds
    insert_gap(project, at_time, duration_sec, defaults=defaults, shift_anchors=True, tracks=tracks)
    inserted: list[Clip] = []
    for lane in pad.lanes:
        if not isinstance(lane, LaneSample):
            continue
        tid, selected = lane.track_id, lane.selection
        if isinstance(selected, OwnQuietSample):
            sample_src, src_end, source_id = selected.sample.start, selected.sample.end, None
        else:
            if isinstance(selected, SynthSample):
                # Bound on a preview's scratch copy: the live project has not seen it yet.
                register_synth_source(project, selected)
            sample_src, src_end, source_id = selected.start, selected.end, selected.source_id
        fills = _tiled_fill_clips(
            tid,
            source_id,
            sample_src,
            src_end,
            at_time,
            at_time + duration_sec,
            seed_sec=lane.seam.seed_sec,
        )
        set_track_clips(
            project,
            tid,
            sorted(clips_for_track(project, tid) + fills, key=lambda c: c.timeline_start),
        )
        inserted.extend(fills)
    update_timeline_duration(project)
    return change_summary(
        project,
        operation="insert_room_tone_pad",
        affected_tracks=[lane.track_id for lane in pad.lanes],
        at_time=at_time,
        duration_sec=duration_sec,
        pad_samples=_pad_samples(inserted),
    )


def insert_room_tone_pad(
    project: EpisodeProject,
    at_time: float,
    duration_sec: float,
    *,
    sample_duration_sec: float | None = None,
    avoid: Mapping[str, Sequence[tuple[float, float]]] | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Open a timeline hole at ``at_time`` and fill it with room-tone clips.

    Used after filler/NL ripple deletes when ``replace_gap_sec`` is set so the
    flanking words keep a natural beat of air instead of butting together. ``avoid``
    is, per track, the source seconds its room tone may not be taken from.
    """
    if duration_sec <= 0:
        raise CodedValueError(
            "duration_sec must be positive. Pass more than 0 seconds.", code="out_of_range"
        )
    pad = room_tone_pad(
        project,
        at_time,
        duration_sec,
        sample_duration_sec=sample_duration_sec,
        avoid=avoid,
        defaults=defaults,
    )
    return insert_bound_room_tone_pad(project, pad, defaults=defaults)
