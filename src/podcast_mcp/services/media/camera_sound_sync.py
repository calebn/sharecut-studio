"""Line cameras up with the sound they follow, from the sound in their own files (#6033).

The files are read before anything is saved, so the project is not held meanwhile. A camera whose
sound is not found keeps the sync it had, and may get a place proposed by its timecode
(``camera_timecode_sync``). All that was found is saved in one undo step.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.probe import AudioTrack
from podcast_mcp.engines.video_sound_sync import sync_from_sound
from podcast_mcp.engines.video_sync import CameraSyncMeasurement, FloatArray
from podcast_mcp.models import EpisodeProject, SourceRecording
from podcast_mcp.models.video import MAX_SYNC_STEPS, CameraSync
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_export_paths import camera_source_path
from podcast_mcp.services.media.camera_sync import (
    HeardFile,
    ListenedFile,
    SavedSyncs,
    camera_file_title,
    dialogue_track,
    followed_recording,
    lead_source,
    locate_camera_media,
    proposed_sync,
    save_sound_syncs,
    state_since,
)
from podcast_mcp.services.media.camera_timecode_sync import (
    renew_proposals,
    save_proposals,
    timecode_rates,
)
from podcast_mcp.services.media.restore_on_demand import restore_freed
from podcast_mcp.util import process
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import resolve_progress_task
from podcast_mcp.util.progress.task import raise_if_cancel_requested
from podcast_mcp.util.workspace_paths import SourceReleasedError, resolve_under_workspace

log = logging.getLogger(__name__)

_CANCELLED = "Camera sync cancelled"
#: How many of a file's sound tracks are listened to. Each that does not match takes a search.
_MAX_TRACKS = 8
#: What a damaged file or track raises. A cancel is none of them.
UNREADABLE_SOUND = (RuntimeError, ValueError, OSError, process.SubprocessError)


@dataclass(frozen=True)
class FileSound:
    """An audio stream of a file, *late_sec* into the clock that starts with the file."""

    path: Path
    duration_sec: float
    late_sec: float = 0.0
    #: None for the first one.
    track: AudioTrack | None = None

    def read(self, start_sec: float, duration_sec: float, sample_rate: int) -> FloatArray:
        frames = round(duration_sec * sample_rate)
        first = round((start_sec - self.late_sec) * sample_rate)
        out = np.zeros(frames, dtype=np.float64)
        skip = max(0, -first)
        if skip < frames:
            got = FFmpegEngine().decode_window_f32(
                self.path, first + skip, frames - skip, sample_rate, 1, track=self.track
            )[:, 0]
            out[skip : skip + got.size] = got
        return out


@dataclass(frozen=True)
class CameraSoundSyncResult:
    """What came of each camera, by name, or of each file of a camera with several."""

    synced: tuple[str, ...]
    #: Their sound doesn't tell where they belong, and their timecode proposes nothing.
    not_heard: tuple[str, ...]
    #: The file, or the recording it follows, is not on this computer.
    missing: tuple[str, ...]
    #: Someone changed them while they were listened to, so they stay as they are now.
    changed: tuple[str, ...] = ()
    #: All files of the show whose timecode proposes a place, which waits for a person to take it.
    proposed: tuple[str, ...] = ()

    def to_dict(self) -> Mapping[str, Any]:
        return {name: list(labels) for name, labels in asdict(self).items()}


@dataclass(frozen=True)
class _File:
    camera_id: str
    name: str
    media_id: str
    source: SourceRecording
    #: The recording that it follows, if the camera's track has one.
    lead: SourceRecording | None
    #: Its sync to that recording as the listening begins.
    row: CameraSync | None

    @property
    def listened(self) -> ListenedFile:
        lead_id = self.lead.id if self.lead else None
        return ListenedFile(self.camera_id, self.media_id, self.source, lead_id, self.row)


def _files(
    project: EpisodeProject, camera_id: str | None, media_id: str | None, remeasure: bool
) -> list[_File]:
    cameras = [c for c in project.timeline.cameras if camera_id in (None, c.id)]
    if not cameras:
        raise CodedValueError(
            "This project has no such camera." if camera_id else "This project has no video.",
            code="invalid_arguments" if camera_id else "no_video",
        )
    if camera_id and media_id:
        locate_camera_media(project, camera_id, media_id)
    files = []
    for camera in cameras:
        if camera_id:
            lead_source(project, dialogue_track(project, camera.follows_track_id))  # or says why
        for media in camera.media:
            source = project.source_by_id(media.source_id)
            if source is None or media_id not in (None, media.id):
                continue
            lead = followed_recording(project, camera, media)
            if remeasure or lead is None or media.unsynced_for(lead.id):
                name = camera_file_title(project, camera, media)
                row = media.sync_for(lead.id) if lead else None
                files.append(_File(camera.id, name, media.id, source, lead, row))
    return files


def _measure(
    file: _File,
    paths: tuple[Path, Path],
    lead_id: str,
    lip_offset_ms: float,
    on_progress: Callable[[float], None],
) -> CameraSyncMeasurement | None:
    video = file.source.video
    if video is None or not file.source.channels:
        return None
    engine = FFmpegEngine()
    path, lead_path = paths
    lead = FileSound(lead_path, engine.probe(lead_path).duration_sec)
    sounds = [FileSound(path, video.duration_sec, engine.audio_start_sec(path))]
    # A camera with several inputs can have its microphone on any of them.
    sounds += [
        FileSound(path, video.duration_sec, track.start_sec, track)
        for track in engine.audio_tracks(path)
        if 0 < track.index < _MAX_TRACKS
    ]
    for n, sound in enumerate(sounds):

        def on_share(share: float, before: int = n) -> None:
            on_progress((before + share) / len(sounds))

        try:
            found = sync_from_sound(
                lead,
                sound,
                media_id=file.media_id,
                lead_source_id=lead_id,
                lip_offset_ms=lip_offset_ms,
                on_progress=on_share,
            )
        except UNREADABLE_SOUND:
            log.warning("a sound track of %s can't be read", file.media_id, exc_info=True)
            continue
        if found.director_eligible and len(found.steps) <= MAX_SYNC_STEPS:
            break
    else:
        return None
    # A project counts a camera's time on the clock inside its file, which can start past zero.
    clock = video.start_pts_sec
    return replace(
        found,
        offset_sec=found.offset_sec - clock * (1.0 + found.drift_ppm * 1e-6),
        steps=tuple(replace(step, at_sec=step.at_sec + clock) for step in found.steps),
    )


def _listen(
    ws: ProjectWorkspace,
    file: _File,
    lip_offset_ms: float,
    on_progress: Callable[[float], None],
) -> CameraSyncMeasurement | None:
    """What the sounds say, or None where they say nothing. ``FileNotFoundError`` if one is gone."""
    try:
        path = camera_source_path(ws.path.parent, file.source, file.camera_id)
    except CodedValueError as exc:
        if exc.code == "source_released":
            raise
        raise FileNotFoundError(file.source.path) from exc
    if file.lead is None:
        raise FileNotFoundError(file.name)
    try:
        lead_path = resolve_under_workspace(ws.project, file.lead.path)
    except ValueError as exc:
        raise FileNotFoundError(file.lead.path) from exc
    if not lead_path.is_file():
        raise FileNotFoundError(lead_path)
    try:
        return _measure(file, (path, lead_path), file.lead.id, lip_offset_ms, on_progress)
    except UNREADABLE_SOUND:
        # One damaged file is no reason to leave the other cameras out.
        log.warning("the sound of camera file %s can't be read", file.media_id, exc_info=True)
        return None


def _is_freed(source: SourceRecording) -> bool:
    remote = source.storage.remote if source.storage is not None else None
    return remote is not None and remote.released


def sync_cameras_from_sound(
    project_path: Path | str,
    *,
    camera_id: str | None = None,
    media_id: str | None = None,
    remeasure: bool = False,
    lip_offset_ms: float = 0.0,
    cancel_check: Callable[[], bool] | None = None,
) -> CameraSoundSyncResult:
    """Measure the camera files that need a sync, and save what was found in one undo step.

    One whose sound doesn't tell may get a place proposed by its timecode, and the proposals that
    are there are worked out anew.

    *camera_id* and *media_id* pick a camera or one of its files, *remeasure* also takes those
    that are in sync.
    """
    ws = ProjectWorkspace.open(Path(project_path))
    files = _files(ws.project, camera_id, media_id, remeasure)
    if any(file.lead and _is_freed(file.lead) and not _is_freed(file.source) for file in files):
        try:
            restore_freed(ws, cancel_check=cancel_check)
        except SourceReleasedError:
            # The other cameras can still be lined up; this one is reported as missing.
            log.warning("a recording that a camera follows can't be fetched", exc_info=True)
        ws = ProjectWorkspace.open(ws.path)
        files = _files(ws.project, camera_id, media_id, remeasure)
    found: list[HeardFile] = []
    unheard: list[ListenedFile] = []
    missing: set[str] = set()
    with resolve_progress_task(
        "video_sync", "Sync cameras", total=100 * len(files) or None
    ) as task:
        for n, file in enumerate(files):

            def on_progress(share: float, before: int = 100 * n) -> None:
                raise_if_cancel_requested(cancel_check, _CANCELLED)
                task.advance_to(before + round(100 * share))

            task.message(f"Listening to {file.name}")
            on_progress(0.0)
            try:
                measured = _listen(ws, file, lip_offset_ms, on_progress)
            except FileNotFoundError:
                missing.add(file.media_id)
                continue
            if measured is not None:
                found.append(HeardFile(file.listened, measured))
            else:
                unheard.append(file.listened)
        raise_if_cancel_requested(cancel_check, _CANCELLED)
        kept = _save(ProjectWorkspace.open(ws.path), found, unheard, lip_offset_ms)
    # What someone lined up meanwhile needs no offset, whether its sound was found or not.
    now = ProjectWorkspace.open(ws.path).project
    since = {file.media_id: state_since(now, file) for file in unheard}
    changed = kept.changed | {media_id for media_id, state in since.items() if state == "changed"}
    names, proposed = {}, set()
    for camera in now.timeline.cameras:
        for media in camera.media:
            names[media.id] = camera_file_title(now, camera, media)
            if proposed_sync(now, camera, media) is not None:
                proposed.add(media.id)
    names.update((file.media_id, file.name) for file in files)
    not_heard = {media_id for media_id, state in since.items() if state == "same"} | kept.dropped

    def named(media_ids: Collection[str]) -> tuple[str, ...]:
        return tuple(name for media_id, name in names.items() if media_id in media_ids)

    return CameraSoundSyncResult(
        synced=named(kept.saved),
        not_heard=named(not_heard - proposed - missing),
        missing=named(missing),
        changed=named(changed),
        proposed=named(proposed - missing),
    )


def _save(
    ws: ProjectWorkspace,
    found: Sequence[HeardFile],
    unheard: Sequence[ListenedFile],
    lip_offset_ms: float,
) -> SavedSyncs:
    """Save what the sounds said, and what the timecodes propose for the files *unheard*."""
    # That reads headers, so it is asked only where there is something to work out.
    clocked = any(file.source.video and file.source.video.timecode for file in unheard)
    standing = clocked or any(
        proposed_sync(ws.project, camera, media) is not None
        for camera in ws.project.timeline.cameras
        for media in camera.media
    )
    rates = timecode_rates(ws.project, ws.path.parent) if standing else {}

    def propose(project: EpisodeProject) -> frozenset[str]:
        same = [file.media_id for file in unheard if state_since(project, file) == "same"]
        return renew_proposals(project, rates, dict.fromkeys(same, lip_offset_ms))

    if found:
        return save_sound_syncs(ws, found, propose)
    return save_proposals(ws, propose)
