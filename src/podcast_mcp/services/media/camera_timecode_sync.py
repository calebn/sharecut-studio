"""Put a camera file where its timecode says, for one whose sound doesn't tell (#6033)."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping, Sequence
from fractions import Fraction
from pathlib import Path

from podcast_mcp.engines.camera_frame import camera_syncs, row_lead_sec
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_probe_parser import timecode_track_rate
from podcast_mcp.engines.video_sync import CameraSyncMeasurement, timecode_measurement
from podcast_mcp.engines.video_timecode import (
    ClockedFile,
    Placed,
    clock_rate,
    file_clock,
    place_by_clock,
)
from podcast_mcp.models import Camera, CameraMedia, Clip, EpisodeProject, SourceRecording
from podcast_mcp.services.media._video_export_paths import camera_source_path
from podcast_mcp.services.media._video_export_rate import footage_frame_rate
from podcast_mcp.services.media.camera_sync import (
    ListenedFile,
    followed_recording,
    locate_camera_media,
    state_since,
)
from podcast_mcp.util import process

log = logging.getLogger(__name__)

#: A file that plays for less than this in the show is not put in it.
_PLAYS_SEC = 1.0
#: Two tracks are lined up where most of the show has them this close to one distance.
_STEADY_SEC = 0.02

#: The frames a second that the timecode of each file counts, by the path of the file.
TimecodeRates = Mapping[str, Fraction]


def timecode_rates(project: EpisodeProject, folder: Path) -> TimecodeRates:
    """How fast the timecode of each camera file counts. One that can't be told is left out."""
    rates: dict[str, Fraction] = {}
    for camera, _media, source in _camera_files(project):
        rate = _timecode_rate(source, camera, folder)
        if rate is not None:
            rates[source.path] = rate
    return rates


def _camera_files(
    project: EpisodeProject,
) -> Iterator[tuple[Camera, CameraMedia, SourceRecording]]:
    for camera in project.timeline.cameras:
        for media in camera.media:
            source = project.source_by_id(media.source_id)
            if source is not None and source.video is not None and source.video.timecode:
                yield camera, media, source


def _timecode_rate(source: SourceRecording, camera: Camera, folder: Path) -> Fraction | None:
    video = source.video
    usual = footage_frame_rate(video) if video is not None else None
    if video is None or video.timecode is None or usual is None:
        return None
    told = clock_rate(video.timecode, usual.fraction, None)
    if told is not None:
        return told
    try:
        payload = FFmpegEngine().probe_video_json(camera_source_path(folder, source, camera.id))
        track = timecode_track_rate(payload)
    except (RuntimeError, ValueError, OSError, process.SubprocessError):
        log.warning("the timecode of a file of %s can't be read", camera.id, exc_info=True)
        return None
    return clock_rate(video.timecode, usual.fraction, track) if track is not None else None


def place_by_timecode(
    project: EpisodeProject, file: ListenedFile, rates: TimecodeRates, lip_offset_ms: float
) -> CameraSyncMeasurement | None:
    """Where *file* belongs by the timecodes of the show, or None if they don't tell.

    Nor for one that someone lined up, or that is in place by its sound: it stays there.
    """
    if state_since(project, file) != "same":
        return None
    camera, media, source = locate_camera_media(project, file.camera_id, file.media_id)
    lead = followed_recording(project, camera, media)
    row = media.sync_for(lead.id) if lead is not None else None
    if lead is None or (row is not None and row.usable and row.method != "timecode"):
        return None
    timeline = SessionTimeline(project, frozen=True)
    plays = _clips_of(project, timeline, camera.follows_track_id, lead)
    this, others = None, []
    for each, other, its_source in _camera_files(project):
        clocked = _clocked(project, timeline, (each, other, its_source), rates, lead, plays)
        if other is media:
            this = clocked
        elif clocked is not None:
            others.append(clocked)
    place = place_by_clock(this, others) if this is not None else None
    if this is None or place is None or source.video is None:
        return None
    if row is not None and row.usable and not place.sure:  # what proved it then is gone
        return None
    end = place.start_sec + this.length_sec * place.speed
    shown = (min(end, c.source_end) - max(place.start_sec, c.source_start) for c in plays)
    if sum(max(0.0, sec) for sec in shown) < min(_PLAYS_SEC, this.length_sec / 2.0):
        return None
    return timecode_measurement(
        media.id,
        lead.id,
        lip_offset_ms,
        place.start_sec - source.video.start_pts_sec * place.speed,
        (place.speed - 1.0) * 1e6,
        sure=place.sure,
    )


def _clocked(
    project: EpisodeProject,
    timeline: SessionTimeline,
    file: tuple[Camera, CameraMedia, SourceRecording],
    rates: TimecodeRates,
    lead: SourceRecording,
    plays: Sequence[Clip],
) -> ClockedFile | None:
    camera, media, source = file
    video, rate = source.video, rates.get(source.path)
    if video is None or video.timecode is None or rate is None:
        return None
    clock = file_clock(video.timecode, rate)
    if clock is None:
        return None
    placed = None
    rows = [r for r in camera_syncs(project, camera).get(media.id, ()) if r.method != "timecode"]
    for row in sorted(rows, key=lambda row: row.lead_source_id != lead.id):
        followed = project.source_by_id(row.lead_source_id)
        apart: float | None = 0.0
        if followed is not None and followed.id != lead.id:
            theirs = _clips_of(project, timeline, camera.follows_track_id, followed)
            apart = _recordings_apart(theirs, plays)
        if followed is None or apart is None:
            continue
        begin = video.start_pts_sec
        # A jump in the file is of its sound, and no clock goes along with it.
        even = row.model_copy(update={"steps": []})
        minute = row_lead_sec(even, begin + 60.0) - row_lead_sec(even, begin)
        placed = Placed(row_lead_sec(row, begin) + apart, minute / 60.0)
        break
    return ClockedFile(camera.id, clock, video.duration_sec, placed)


def _clips_of(
    project: EpisodeProject, timeline: SessionTimeline, track_id: str, lead: SourceRecording
) -> list[Clip]:
    """Where the show plays *lead* on a track. One without clips plays all of its recording."""
    spans = timeline.followed_clip_spans(track_id)
    track = project.track_by_id(track_id)
    if spans or track is None or track.timeline_empty:
        whole_file = track.media is not None and track.media.path == lead.path if track else False
        ids = {lead.id, None} if whole_file else {lead.id}
        clips = {span.clip.id: span.clip for span in spans if span.clip.source_id in ids}
        return sorted(clips.values(), key=lambda clip: clip.timeline_start)
    end = lead.duration_sec or 0.0
    whole = Clip(
        id=lead.id,
        track_id=track_id,
        source_id=lead.id,
        source_start=0.0,
        source_end=end,
        timeline_start=0.0,
    )
    return [whole] if end else []


def _recordings_apart(one: Sequence[Clip], other: Sequence[Clip]) -> float | None:
    """How much more the clock of the *other* recording reads while the show plays both.

    None if they never play together, or if someone moved them against each other all the time.
    """
    found: list[tuple[float, float]] = []
    left, right = list(reversed(one)), list(reversed(other))
    while left and right:
        a, b = left[-1], right[-1]
        start, end = max(a.timeline_start, b.timeline_start), min(a.timeline_end, b.timeline_end)
        if end > start:
            at = (start + end) / 2.0
            here, there = a.timeline_to_source(at), b.timeline_to_source(at)
            if here is not None and there is not None:
                found.append((there - here, end - start))
        (left if a.timeline_end <= b.timeline_end else right).pop()
    if not found:
        return None
    usual = _middle(found)
    steady = sum(sec for apart, sec in found if abs(apart - usual) <= _STEADY_SEC)
    return usual if 2.0 * steady > sum(sec for _, sec in found) else None


def _middle(found: Sequence[tuple[float, float]]) -> float:
    """The distance that half of the seconds are at or below."""
    left = sum(sec for _, sec in found) / 2.0
    for apart, sec in sorted(found):
        left -= sec
        if left <= 0.0:
            return apart
    return max(found)[0]
