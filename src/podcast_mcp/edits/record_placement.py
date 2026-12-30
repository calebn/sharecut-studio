"""Put a recorded take or room-tone bed on the timeline: tracks, sources and clips."""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple

from podcast_mcp.engines.clips_ops import new_clip_id
from podcast_mcp.engines.room_tone_recorded_bed import room_tone_source_id
from podcast_mcp.engines.track_media import record_audio
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    RoomToneOrigin,
    SourceClippingRegion,
    SourceRecording,
    Track,
    TrackRole,
)
from podcast_mcp.util.tracks import unknown_track


class ClipSpan(NamedTuple):
    source_start: float
    source_end: float
    timeline_start: float

    @property
    def duration_s(self) -> float:
        return self.source_end - self.source_start


def ensure_track(project: EpisodeProject, track_id: str, *, label: str) -> Track:
    track = project.track_by_id(track_id)
    if track is not None:
        return track
    track = Track(
        id=track_id,
        label=label,
        role=TrackRole.DIALOGUE,
        speaker=label,
    )
    project.tracks.append(track)
    return track


def upsert_source(
    project: EpisodeProject,
    *,
    source_id: str,
    rel: str,
    speaker: str,
    duration_s: float,
    sample_rate: int,
    channels: int,
    clipping_regions: list[SourceClippingRegion] | None = None,
    clipping_truncated: bool = False,
) -> SourceRecording:
    existing = project.source_by_id(source_id)
    if existing is not None:
        if clipping_regions is not None:
            existing.clipping_regions = list(clipping_regions)
            existing.clipping_truncated = clipping_truncated
        existing.path = rel
        existing.speaker = speaker
        existing.duration_sec = duration_s
        existing.sample_rate = sample_rate
        existing.channels = channels
        record_audio(project, rel)
        return existing
    src = SourceRecording(
        id=source_id,
        path=rel,
        speaker=speaker,
        label=source_id,
        duration_sec=duration_s,
        sample_rate=sample_rate,
        channels=channels,
        clipping_regions=list(clipping_regions or []),
        clipping_truncated=clipping_truncated,
    )
    project.sources.append(src)
    record_audio(project, rel)
    return src


class TakeSource(NamedTuple):
    source_id: str
    rel: str
    duration_s: float
    sample_rate: int
    channels: int
    clipping_regions: list[SourceClippingRegion] | None = None
    clipping_truncated: bool = False


def _register(project: EpisodeProject, source: TakeSource, speaker: str) -> None:
    upsert_source(
        project,
        source_id=source.source_id,
        rel=source.rel,
        speaker=speaker,
        duration_s=source.duration_s,
        sample_rate=source.sample_rate,
        channels=source.channels,
        clipping_regions=source.clipping_regions,
        clipping_truncated=source.clipping_truncated,
    )


def _track_media(source: TakeSource) -> MediaAsset:
    return MediaAsset(
        path=source.rel,
        duration_sec=source.duration_s,
        sample_rate=source.sample_rate,
        channels=source.channels,
    )


def _new_clip(track_id: str, source_id: str, span: ClipSpan) -> Clip:
    return Clip(
        id=new_clip_id(),
        track_id=track_id,
        source_start=span.source_start,
        source_end=span.source_end,
        timeline_start=span.timeline_start,
        source_id=source_id,
    )


def upsert_clips(
    project: EpisodeProject,
    *,
    track_id: str,
    source_id: str,
    spans: Sequence[ClipSpan],
) -> list[Clip]:
    existing = sorted(
        (c for c in project.clips if c.source_id == source_id and c.track_id == track_id),
        key=lambda c: c.source_start,
    )
    extra = {c.id for c in existing[len(spans) :]}
    if extra:
        project.clips = [c for c in project.clips if c.id not in extra]
    clips: list[Clip] = []
    for index, span in enumerate(spans):
        if index < len(existing):
            clip = existing[index]
            clip.source_start = span.source_start
            clip.source_end = span.source_end
            clip.timeline_start = span.timeline_start
        else:
            clip = _new_clip(track_id, source_id, span)
            track = project.track_by_id(track_id)
            if track is not None:
                track.timeline_empty = False
            project.clips.append(clip)
        clips.append(clip)
    return clips


def place_take_clips(
    project: EpisodeProject,
    *,
    track_id: str,
    label: str,
    source: TakeSource,
    spans: Sequence[ClipSpan],
    previous_rel: str | None,
    register_source: bool = True,
) -> list[Clip]:
    """The track, source (unless already registered), clips and track media of one take.

    The order is part of the contract: tracks and sources append to the project lists.
    ``spans`` are the parts of the source that go on the timeline.
    """
    ensure_track(project, track_id, label=label)
    if register_source:
        _register(project, source, label)
    clips = upsert_clips(project, track_id=track_id, source_id=source.source_id, spans=spans)
    track = project.track_by_id(track_id)
    if track is not None and (track.media is None or track.media.path == previous_rel):
        track.media = _track_media(source)
    return clips


def add_recovered_clips(
    project: EpisodeProject,
    *,
    track_id: str,
    label: str,
    source: TakeSource,
    spans: Sequence[ClipSpan],
) -> list[Clip]:
    """Append non-destructive recovered clips without overwriting any existing clip."""
    track = ensure_track(project, track_id, label=label)
    _register(project, source, label)
    clips = [_new_clip(track_id, source.source_id, span) for span in spans]
    track.timeline_empty = False
    project.clips.extend(clips)
    if track.media is None:
        track.media = _track_media(source)
    return clips


def place_room_tone(
    project: EpisodeProject,
    *,
    track_id: str,
    label: str,
    rel: str,
    duration_s: float,
    sample_rate: int,
    channels: int,
) -> Track:
    """The track, its held room-tone bed and the bed's shared source."""
    track = ensure_track(project, track_id, label=label)
    # A recorded or assigned bed replaces an extracted one, and says so.
    track.room_tone_origin = None
    track.room_tone = MediaAsset(
        path=rel,
        duration_sec=duration_s,
        sample_rate=sample_rate,
        channels=channels,
    )
    upsert_source(
        project,
        source_id=room_tone_source_id(track_id),
        rel=rel,
        speaker=label,
        duration_s=duration_s,
        sample_rate=sample_rate,
        channels=channels,
    )
    return track


def place_extracted_room_tone(
    project: EpisodeProject,
    *,
    track_id: str,
    rel: str,
    duration_s: float,
    sample_rate: int,
    channels: int,
    origin: RoomToneOrigin,
) -> Track:
    """Register a bed the pipeline cut from the track's own audio, with where it came from."""
    existing = project.track_by_id(track_id)
    if existing is None:
        raise unknown_track(track_id)
    track = place_room_tone(
        project,
        track_id=track_id,
        label=existing.label,
        rel=rel,
        duration_s=duration_s,
        sample_rate=sample_rate,
        channels=channels,
    )
    track.room_tone_origin = origin
    return track
