"""Propose a place for a camera file by its timecode, where its sound doesn't tell (#6033).

Nothing shows whether two clocks were set together, so the show uses such a place only once a
person took it (``use_timecode_place``).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from podcast_mcp.edits.program_direct import camera_media_spans, redirect_after_media
from podcast_mcp.engines.camera_frame import camera_syncs, file_start_sec, row_lead_sec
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
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    Clip,
    EpisodeProject,
    SourceRecording,
)
from podcast_mcp.models.video import VideoStreamInfo
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_export_paths import camera_source_path
from podcast_mcp.services.media._video_export_rate import footage_frame_rate
from podcast_mcp.services.media.camera_sync import (
    SavedSyncs,
    SyncCameraResult,
    SyncEvidence,
    camera_file_title,
    followed_recording,
    locate_camera_media,
    proposed_sync,
    put_sync_row,
    submit_camera_mutation,
    sync_row,
)
from podcast_mcp.util import process
from podcast_mcp.util.coded_error import CodedValueError

log = logging.getLogger(__name__)

#: A file that plays for less than this in the show is not put in it.
_PLAYS_SEC = 1.0
#: A place that moved by a frame at most is the one that was seen.
_SAME_PLACE_SEC = 0.045
#: Two tracks are lined up where most of the show has them this close to one distance.
_STEADY_SEC = 0.02

#: The frames a second that the timecode of each file counts, by the path of the file.
TimecodeRates = Mapping[str, Fraction]


def timecode_rates(project: EpisodeProject, folder: Path) -> TimecodeRates:
    """How fast the timecode of each camera file counts. One that can't be told is left out."""
    rates: dict[str, Fraction] = {}
    for camera, _media, source, video in _camera_files(project):
        rate = _timecode_rate(source, video, camera, folder)
        if rate is not None:
            rates[source.path] = rate
    return rates


def _camera_files(
    project: EpisodeProject,
) -> Iterator[tuple[Camera, CameraMedia, SourceRecording, VideoStreamInfo]]:
    for camera in project.timeline.cameras:
        for media in camera.media:
            source = project.source_by_id(media.source_id)
            if source is not None and source.video is not None:
                yield camera, media, source, source.video


def _timecode_rate(
    source: SourceRecording, video: VideoStreamInfo, camera: Camera, folder: Path
) -> Fraction | None:
    usual = footage_frame_rate(video)
    if not video.timecode or usual is None:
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


@dataclass(frozen=True)
class _Show:
    """The camera files of a show by the clock of one recording, and where the show plays it."""

    files: Mapping[str, ClockedFile]
    plays: Sequence[Clip]


class _Proposals:
    """Where the timecodes put the files of *project*. It has to stay as it is meanwhile."""

    def __init__(self, project: EpisodeProject, rates: TimecodeRates) -> None:
        self._project, self._rates = project, rates
        self._timeline = SessionTimeline(project, frozen=True)
        self._shows: dict[tuple[str, str], _Show] = {}

    def place(
        self, camera: Camera, media: CameraMedia, lip_offset_ms: float
    ) -> CameraSyncMeasurement | None:
        """What to propose for *media*, or None if no timecode tells, or the show has no use
        for the file there."""
        lead = followed_recording(self._project, camera, media)
        source = self._project.source_by_id(media.source_id)
        if lead is None or source is None or source.video is None:
            return None
        show = self._show(camera.follows_track_id, lead)
        this = show.files.get(media.id)
        others = [one for media_id, one in show.files.items() if media_id != media.id]
        place = place_by_clock(this, others) if this is not None else None
        if this is None or place is None:
            return None
        end = place.start_sec + this.length_sec * place.speed
        shown = (
            min(end, clip.source_end) - max(place.start_sec, clip.source_start)
            for clip in show.plays
        )
        if sum(max(0.0, sec) for sec in shown) < min(_PLAYS_SEC, this.length_sec / 2.0):
            return None
        return timecode_measurement(
            media.id,
            lead.id,
            lip_offset_ms,
            place.start_sec - source.video.start_pts_sec * place.speed,
            (place.speed - 1.0) * 1e6,
        )

    def _show(self, track_id: str, lead: SourceRecording) -> _Show:
        key = (track_id, lead.id)
        if key not in self._shows:
            plays = _clips_of(self._project, self._timeline, track_id, lead)
            files = {
                file[1].id: self._clocked(file, lead, plays)
                for file in _camera_files(self._project)
            }
            self._shows[key] = _Show(files, plays)
        return self._shows[key]

    def _clocked(
        self,
        file: tuple[Camera, CameraMedia, SourceRecording, VideoStreamInfo],
        lead: SourceRecording,
        plays: Sequence[Clip],
    ) -> ClockedFile:
        camera, media, source, video = file
        rate = self._rates.get(source.path)
        clock = file_clock(video.timecode, rate) if video.timecode and rate else None
        rows = camera_syncs(self._project, camera).get(media.id, [])
        for row in sorted(rows, key=lambda row: row.lead_source_id != lead.id):
            followed = self._project.source_by_id(row.lead_source_id)
            apart: float | None = 0.0
            if followed is not None and followed.id != lead.id:
                theirs = _clips_of(self._project, self._timeline, camera.follows_track_id, followed)
                apart = _recordings_apart(theirs, plays)
            if followed is None or apart is None:
                continue
            begin = video.start_pts_sec
            start = row_lead_sec(row, begin)
            # A jump in the file is of its sound, and no clock goes along with it.
            even = row.model_copy(update={"steps": []})
            minute = row_lead_sec(even, begin + 60.0) - row_lead_sec(even, begin)
            length = row_lead_sec(row, begin + video.duration_sec) - start
            return ClockedFile(camera.id, clock, length, Placed(start + apart, minute / 60.0))
        return ClockedFile(camera.id, clock, video.duration_sec)


def _in_place(project: EpisodeProject, camera: Camera, media: CameraMedia) -> bool:
    lead = followed_recording(project, camera, media)
    used = lead is not None and not media.unsynced_for(lead.id)
    return used or media.id in camera_syncs(project, camera)


def renew_proposals(
    project: EpisodeProject, rates: TimecodeRates, unheard: Mapping[str, float]
) -> frozenset[str]:
    """Work out anew what the timecodes propose, and say which files lost their proposal.

    For every file that has one, and for those *unheard*, by their id with the lip-sync offset
    they are to get: their sound didn't tell. A file in place is left alone.
    """
    proposals = _Proposals(project, rates)
    anew: list[tuple[str, str, CameraSyncMeasurement | None]] = []
    for camera in project.timeline.cameras:
        for media in camera.media:
            if _in_place(project, camera, media):
                continue
            row = proposed_sync(project, camera, media)
            if row is None and media.id not in unheard:
                continue
            lip = unheard.get(media.id, row.lip_offset_ms if row is not None else 0.0)
            found = proposals.place(camera, media, lip)
            if found is not None or row is not None:
                anew.append((camera.id, media.id, found))
    for camera_id, media_id, found in anew:
        put_sync_row(project, SyncEvidence(timecode=found), camera_id, media_id)
    return frozenset(media_id for _, media_id, found in anew if found is None)


def save_proposals(
    ws: ProjectWorkspace, propose: Callable[[EpisodeProject], frozenset[str]]
) -> SavedSyncs:
    """Save what *propose* changes in one undo step, or in none if nothing changes."""
    tried = ws.project.model_copy(deep=True)
    propose(tried)
    if tried.timeline.cameras == ws.project.timeline.cameras:
        return SavedSyncs()
    return submit_camera_mutation(
        ws,
        "suggest camera places",
        "updated suggested camera places",
        lambda project: SavedSyncs(dropped=propose(project)),
        operation="suggest_camera_places",
    )


class _ProposalMoved(CodedValueError):
    """The clock says something else than the row that someone saw."""


def use_timecode_place(
    ws: ProjectWorkspace,
    *,
    camera_id: str,
    media_id: str,
    lead_source_id: str,
    starts_at_sec: float,
) -> SyncCameraResult:
    """Take the place that its timecode proposes for a camera file, as the person saw it:
    *starts_at_sec* into the recording *lead_source_id*. It counts as in sync from then on.

    The place is worked out anew. Refused if the file is in place by now, or if the clock says
    something else, and then the list shows what it says. What the clock proposes for the other
    files goes by this place from then on, so it is worked out anew in the same step.
    """
    rates = timecode_rates(ws.project, ws.path.parent)

    def apply(project: EpisodeProject) -> CameraSync:
        camera, media, source = locate_camera_media(project, camera_id, media_id)
        name = camera_file_title(project, camera, media)
        if _in_place(project, camera, media):
            raise CodedValueError(
                f"{name} is in sync by now, so nothing was moved.", code="invalid_arguments"
            )
        seen = proposed_sync(project, camera, media)
        lip = seen.lip_offset_ms if seen is not None else 0.0
        found = _Proposals(project, rates).place(camera, media, lip)
        if found is None:
            raise _ProposalMoved(
                f"The camera's clock gives {name} no place now, so nothing was moved. "
                "Set its offset by hand.",
                code="invalid_arguments",
            )
        start = file_start_sec(sync_row(found, media.id), source)
        if found.lead_source_id != lead_source_id or abs(start - starts_at_sec) > _SAME_PLACE_SEC:
            raise _ProposalMoved(
                f"The camera's clock gives {name} another place now, so nothing was moved. "
                "Look at the new place before you use it.",
                code="invalid_arguments",
            )
        before = camera_media_spans(project, {media_id})
        taken = timecode_measurement(
            media.id, lead_source_id, lip, found.offset_sec, found.drift_ppm, confirmed=True
        )
        row, _ = put_sync_row(project, SyncEvidence(timecode=taken), camera_id, media_id)
        redirect_after_media(project, {media_id}, before)
        renew_proposals(project, rates, {})
        return row

    try:
        row = submit_camera_mutation(
            ws, f"sync {media_id}", f"synced {media_id}", apply, operation="use_timecode_place"
        )
    except _ProposalMoved:
        now = ProjectWorkspace.open(ws.path)
        save_proposals(now, lambda project: renew_proposals(project, rates, {}))
        raise
    return SyncCameraResult(
        camera_id,
        media_id,
        row.lead_source_id,
        row.method,
        row.confidence,
        row.offset_sec,
        row.usable,
        "Placed by its timecode.",
    )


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
