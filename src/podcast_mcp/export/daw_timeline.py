"""Saved audio edit geometry shared by editable DAW exporters."""

from __future__ import annotations

import math
from bisect import bisect_left
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Generic, TypeVar

from podcast_mcp.config.defaults import DEFAULT_MICRO_FADE_MS
from podcast_mcp.engines.audio import edge_fades
from podcast_mcp.engines.clip_sources import resolve_clip_audio_path
from podcast_mcp.engines.clips_ops import (
    MuteIndex,
    clips_for_track,
    crossfade_borrow_sec,
    source_duration_sec,
)
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.mute_regions import IgnoredWordRegions, mute_spans_for_source_window
from podcast_mcp.engines.split_lanes import SPLIT_FADE_MS, hand_overs, split_for_track
from podcast_mcp.engines.timed_pieces import expand_timed_pieces
from podcast_mcp.engines.track_placement import played_fades
from podcast_mcp.models import Clip, EpisodeProject, FadeCurve, Track
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.workspace_paths import resolve_under_workspace

T = TypeVar("T")

# The shortest item, and the shortest gap between two items, that a mute leaves behind.
_MIN_PIECE_SEC = 0.001


@dataclass(frozen=True)
class DawMedia:
    path: Path
    package_name: str
    sample_rate: int
    channels: int
    frames: int


@dataclass(frozen=True)
class DawItem:
    media: DawMedia
    position_sec: float
    start_frame: int
    end_frame: int
    fade_in_ms: int
    fade_out_ms: int
    fade_in_curve: FadeCurve
    fade_out_curve: FadeCurve
    gain_db: float
    # Source seconds per timeline second: below 1 for a recorder whose clock ran fast
    # (#5589). The item varispeeds, so its pitch follows the rate.
    playrate: float = 1.0

    @property
    def length_sec(self) -> float:
        return (self.end_frame - self.start_frame) / self.media.sample_rate / self.playrate


@dataclass(frozen=True)
class DawTrack:
    label: str
    muted: bool
    gain_db: float
    items: tuple[DawItem, ...]
    volume: tuple[tuple[float, float], ...] = ()
    """Volume points beside the fader: seconds of the show and gain factor, straight in between."""


@dataclass(frozen=True)
class DawTimeline:
    tracks: tuple[DawTrack, ...]
    media: tuple[DawMedia, ...]


@dataclass(frozen=True)
class DawPlacement(Generic[T]):
    item: T
    start: int
    end: int
    order: int


@dataclass(frozen=True)
class DawLane(Generic[T]):
    label: str
    items: tuple[T, ...]


def partition_overlapping_items(
    track_label: str,
    placements: Iterable[DawPlacement[T]],
    reserved_labels: set[str],
) -> tuple[DawLane[T], ...]:
    ordered = sorted(placements, key=lambda placement: (placement.start, placement.order))
    lanes: list[list[T]] = []
    lane_ends: list[int] = []
    for placement in ordered:
        lane = next(
            (index for index, lane_end in enumerate(lane_ends) if lane_end <= placement.start),
            None,
        )
        if lane is None:
            lane = len(lanes)
            lanes.append([])
            lane_ends.append(0)
        lanes[lane].append(placement.item)
        lane_ends[lane] = placement.end
    if not lanes:
        lanes.append([])
    result = [DawLane(track_label, tuple(lanes[0]))]
    for lane_index, items in enumerate(lanes[1:], start=1):
        base_label = f"{track_label} (overlap {lane_index})"
        label = base_label
        suffix = 2
        while label in reserved_labels:
            label = f"{base_label} ({suffix})"
            suffix += 1
        reserved_labels.add(label)
        result.append(DawLane(label, tuple(items)))
    return tuple(result)


def _media_for(path: Path, media: dict[Path, DawMedia], engine: FFmpegEngine) -> DawMedia:
    if path not in media:
        if not path.is_file():
            raise FileNotFoundError(path)
        probe = engine.probe(path)
        media[path] = DawMedia(
            path=path,
            package_name=f"media/{len(media) + 1:04d}.wav",
            sample_rate=probe.sample_rate,
            channels=probe.channels,
            frames=round(probe.require_duration_sec() * probe.sample_rate),
        )
    return media[path]


def _item(clip: Clip, media: DawMedia) -> DawItem:
    if (
        not all(
            math.isfinite(value)
            for value in (clip.source_start, clip.source_end, clip.timeline_start)
        )
        or clip.source_start < 0
        or clip.timeline_start < 0
    ):
        raise ValueError(f"Clip {clip.id} has invalid DAW export bounds.")
    start = round(clip.source_start * media.sample_rate)
    end = round(clip.source_end * media.sample_rate)
    if not start < end <= media.frames:
        raise ValueError(f"Clip {clip.id} is outside its DAW export media.")
    return DawItem(
        media,
        clip.timeline_start,
        start,
        end,
        clip.fade_in_ms,
        clip.fade_out_ms,
        clip.fade_in_curve,
        clip.fade_out_curve,
        clip.gain_db,
        1 / clip.time_scale,
    )


def _fitted_fades(clip: Clip) -> Clip:
    """``clip`` with its fades cut to what the show plays of them in a clip of this length."""
    length = clip.source_end - clip.source_start
    # A whole millisecond stays free, so rounding each fade to frames can't make them overlap.
    room = max(0, math.floor(length * 1000) - 1)
    fade_in, fade_out = edge_fades(room / 1000, clip.fade_in_ms / 1000, clip.fade_out_ms / 1000)
    fade_in_ms = min(round(fade_in * 1000), room)
    return clip.model_copy(
        update={
            "fade_in_ms": fade_in_ms,
            "fade_out_ms": min(round(fade_out * 1000), room - fade_in_ms),
        }
    )


def _borrowed(edge: float, by: float, bound: float) -> float:
    """``edge`` moved ``by`` seconds of its recording, no further than ``bound``.

    The borrow is measured on the timeline, so in a drift-corrected clip it can come out a few
    samples longer than the recording has left.
    """
    if by == 0:
        return edge
    return max(bound, edge + by) if by < 0 else min(bound, edge + by)


def _clear_of_hand_overs(project: EpisodeProject, left: Clip, right: Clip, borrow: float) -> float:
    """``borrow``, less where a speaker split hands over to another lane inside the blend.

    An item has one fade at each end, so it can't play a hand-over in the middle of one. The
    lanes all get the same shorter blend, which still sums to the recording.
    """
    split = split_for_track(project, left.track_id)
    if split is None:
        return borrow
    times = hand_overs(split)
    for clip, edge in ((left, left.source_end), (right, right.source_start)):
        if clip.source_id is None:
            after = bisect_left(times, edge)
            for at in times[max(0, after - 1) : after + 1]:
                clear = abs(at - edge) - SPLIT_FADE_MS / 2000
                borrow = min(borrow, max(clear, _MIN_PIECE_SEC))
    return borrow


def _played_clips(project: EpisodeProject, clips: list[Clip], *, blends: bool) -> list[Clip]:
    """A lane's step-free ``clips`` with the fades that the show plays at their joins.

    With ``blends`` two clips that crossfade overlap, each with a fade over the overlap: they
    play on into the recording beside the join, as in the show. Without, they only meet.
    """
    mutes = MuteIndex(project)
    borrows = [0.0] * (len(clips) + 1)
    if blends:
        for index, (left, right) in enumerate(pairwise(clips), start=1):
            borrow = crossfade_borrow_sec(project, left, right, mutes)
            borrows[index] = _clear_of_hand_overs(project, left, right, borrow)
    played = []
    fades = played_fades(clips, borrows[:-1], DEFAULT_MICRO_FADE_MS)
    for index, (clip, (fade_in, fade_out)) in enumerate(zip(clips, fades, strict=True)):
        before, after = borrows[index], borrows[index + 1]
        recorded = (source_duration_sec(project, clip) or 0.0) if after else 0.0
        update: dict[str, object] = {
            "timeline_start": clip.timeline_start - before,
            "source_start": _borrowed(clip.source_start, -before / clip.time_scale, 0.0),
            "source_end": _borrowed(clip.source_end, after / clip.time_scale, recorded),
            "fade_in_ms": round(fade_in * 1000),
            "fade_out_ms": round(fade_out * 1000),
        }
        if before:
            shared = max(0.0, clips[index - 1].timeline_end - clip.timeline_start)
            update |= {
                "fade_in_ms": round((2 * before + shared) * 1000),
                "fade_in_curve": FadeCurve.LINEAR,
            }
        if after:
            shared = max(0.0, clip.timeline_end - clips[index + 1].timeline_start)
            update |= {
                "fade_out_ms": round((2 * after + shared) * 1000),
                "fade_out_curve": FadeCurve.LINEAR,
            }
        played.append(clip.model_copy(update=update))
    return played


def _audible_pieces(clip: Clip, ignored: IgnoredWordRegions) -> list[Clip]:
    """The parts of a step-free ``clip`` that its mutes leave playing, each a clip of its own.

    A piece keeps the mute's own ramp as its fade. A range that is only turned down stays in.
    """
    length = clip.source_end - clip.source_start
    spans = mute_spans_for_source_window(
        clip, clip.source_start, clip.source_end, extra=ignored.for_render(clip)
    )
    # (piece start, piece end, fade in, fade out), seconds from the clip's source start.
    cuts: list[tuple[float, float, int, int]] = []
    for span in spans:
        fade_out, fade_in = span.fade_out_sec, span.fade_in_sec
        if span.gain > 0 or span.end - span.start < _MIN_PIECE_SEC:
            continue
        if fade_out + fade_in + _MIN_PIECE_SEC > span.end - span.start:
            # As in the render, a mute too short for both fades is silent throughout.
            fade_out = fade_in = 0.0
        # A mute that covers an edge of the clip leaves no ramp of it behind.
        stop = span.start + fade_out if span.start > _MIN_PIECE_SEC else 0.0
        resume = span.end - fade_in if span.end < length - _MIN_PIECE_SEC else length
        if cuts and resume <= cuts[-1][1]:
            continue  # a mute inside an earlier one, listed apart when a range is lowered between
        cuts.append((stop, resume, round(fade_out * 1000), round(fade_in * 1000)))
    if not cuts:
        return [_fitted_fades(clip)]
    edges = [(0.0, clip.fade_in_ms, clip.fade_in_curve)]
    edges += [(resume, fade_in, FadeCurve.LINEAR) for _, resume, _, fade_in in cuts]
    ends = [(stop, fade_out, FadeCurve.LINEAR) for stop, _, fade_out, _ in cuts]
    ends.append((length, clip.fade_out_ms, clip.fade_out_curve))
    pieces = []
    for (start, fade_in_ms, in_curve), (end, fade_out_ms, out_curve) in zip(
        edges, ends, strict=True
    ):
        start, end = max(start, 0.0), min(end, length)
        if end - start < _MIN_PIECE_SEC:
            continue
        pieces.append(
            _fitted_fades(
                clip.model_copy(
                    update={
                        "source_start": clip.source_start + start,
                        "source_end": clip.source_start + end,
                        "timeline_start": clip.timeline_start + start * clip.time_scale,
                        "fade_in_ms": fade_in_ms,
                        "fade_out_ms": fade_out_ms,
                        "fade_in_curve": in_curve,
                        "fade_out_curve": out_curve,
                    }
                )
            )
        )
    return pieces


def require_unit_playrate(timeline: DawTimeline, export: str, code: str) -> None:
    """Refuse a timeline with a varispeed item, for a format whose writer has no clip speed."""
    for track in timeline.tracks:
        if any(item.playrate != 1 for item in track.items):
            raise CodedValueError(
                f"{export} export cannot yet carry the clock-drift rate on {track.label!r}; "
                "export a REAPER or Audition (SESX) session, which plays each clip at its rate.",
                code=code,
            )


def _volume_points(project: EpisodeProject, track: Track) -> tuple[tuple[float, float], ...]:
    envelope = project.volume_envelope_for(track.id)
    points = sorted(envelope.points, key=lambda point: point.time) if envelope else []
    if all(point.value == 1 for point in points):
        return ()
    return tuple((point.time, max(0.0, point.value)) for point in points)


def build_daw_timeline(project: EpisodeProject, *, blends: bool = True) -> DawTimeline:
    """Project the saved audio placement onto editable items and source files.

    ``blends`` says whether the format has fades, which two overlapping items of a crossfade need.
    """
    engine = FFmpegEngine()
    media: dict[Path, DawMedia] = {}
    ignored = IgnoredWordRegions(project)
    tracks = []
    for track in project.tracks:
        clips, _, _ = expand_timed_pieces(clips_for_track(project, track.id))
        items = []
        for clip in _played_clips(project, clips, blends=blends):
            asset = _media_for(resolve_clip_audio_path(project, track, clip), media, engine)
            items += [_item(piece, asset) for piece in _audible_pieces(clip, ignored)]
        if not clips and not track.timeline_empty and track.media:
            asset = _media_for(resolve_under_workspace(project, track.media.path), media, engine)
            items.append(
                DawItem(asset, 0, 0, asset.frames, 0, 0, FadeCurve.LINEAR, FadeCurve.LINEAR, 0)
            )
        volume = _volume_points(project, track)
        tracks.append(
            DawTrack(track.label, track.muted, track.output_gain_db, tuple(items), volume)
        )
    return DawTimeline(tuple(tracks), tuple(media.values()))
