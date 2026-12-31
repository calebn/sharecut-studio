"""Go on with a camera file that a tool changed where it is (#6034).

A title or a location written into a video changes its bytes, and nothing on disk is the
imported file any more, so a relink finds none. Its shots and its sync stay right as long as
it is the same recording.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from podcast_mcp.engines.camera_frame import on_moved_clock
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.video_identity import compute_quick_fp, stream_sha256
from podcast_mcp.engines.video_probe_parser import (
    AudioStreamInfo,
    video_stream_info_from_probe,
)
from podcast_mcp.models import EpisodeProject, MediaStorage, SourceRecording
from podcast_mcp.models.video import VideoStreamInfo, camera_name
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._camera_files import reading
from podcast_mcp.services.media._video_file_check import is_another_file
from podcast_mcp.services.media._whole_read import whole_read
from podcast_mcp.services.media.camera_relink import RelinkVideoMediaResult
from podcast_mcp.services.media.camera_sync import (
    locate_camera_media,
    locate_same_media,
    submit_camera_mutation,
)
from podcast_mcp.services.media.video_ingest import (
    VideoProbeFn,
    checked_source_path,
    looked_at,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import FileStamp, file_stamp

#: Shapes this close are one: a copy at another size rounds its width.
_SHAPE_TOLERANCE = 0.01
#: A trim longer than this at the start would show, however few frames a second there are.
_LENGTH_TOLERANCE_SEC = 0.1
#: A recording from the room keeps the length its device gave, which can be this far off.
_ROOM_LENGTH_TOLERANCE_SEC = 0.5


def _refuse(message: str) -> CodedValueError:
    return CodedValueError(message, code="invalid_arguments")


def _other_recording(was: VideoStreamInfo, now: VideoStreamInfo, *, room: bool = False) -> bool:
    """Whether *now* can't be the recording *was*. A frame more or less is a tool's rounding."""
    frame = max(was.fps_den / was.fps_num, now.fps_den / now.fps_num)
    slack = _ROOM_LENGTH_TOLERANCE_SEC if room else min(1.5 * frame, _LENGTH_TOLERANCE_SEC)
    if abs(now.duration_sec - was.duration_sec) > slack:
        return True
    if was.timecode and now.timecode and was.timecode != now.timecode:
        return True  # the next chapter of a camera can be as long as this one
    shapes = [width / height for width, height in (was.shown_size, now.shown_size)]
    return abs(shapes[1] / shapes[0] - 1.0) > _SHAPE_TOLERANCE


def _refuse_held(project: EpisodeProject, digest: str, path: str) -> None:
    """Refuse bytes that a camera has from another file than *path*, which two cameras can share."""
    for camera in project.timeline.cameras:
        for media in camera.media:
            other = project.source_by_id(media.source_id)
            if other is None or other.storage is None or other.path == path:
                continue
            if other.storage.quick_fp == digest:
                name = camera_name(camera, project.timeline.cameras)
                raise _refuse(f"{Path(path).name} is already in {name}.")


@dataclass(frozen=True)
class ChangedFile:
    """What the samples and the header of a changed file say. Reading those takes no time."""

    path: Path
    before: FileStamp
    quick_fp: str
    source: SourceRecording
    stored: MediaStorage
    video: VideoStreamInfo
    audio: AudioStreamInfo | None
    #: How much later its own clock starts than that of the imported file.
    moved_sec: float


def check_changed_file(
    ws: ProjectWorkspace, *, camera_id: str, media_id: str, probe: VideoProbeFn | None = None
) -> ChangedFile:
    """The file that is in the place of a camera file.

    Refused when it is as imported, or when its length, shape or timecode says that it is
    another recording, or a camera has it already: shots and sync would be wrong.
    """
    _, media, source = locate_camera_media(ws.project, camera_id, media_id)
    stored, was = source.storage, source.video
    if stored is None or was is None:
        raise _refuse("This file was not imported as video.")
    raw = Path(source.path).expanduser()
    path = checked_source_path(raw if raw.is_absolute() else ws.path.parent / raw)
    before = file_stamp(path)
    print_ = compute_quick_fp(path)
    if (print_.digest, print_.size_bytes) == (stored.quick_fp, stored.size_bytes):
        raise _refuse(f"{path.name} is the imported file. There is nothing to change.")
    _refuse_held(ws.project, print_.digest, source.path)
    meta = looked_at(path, probe or FFmpegEngine().probe_video_json)
    room = media.kind == "segment"
    if _other_recording(was, now := video_stream_info_from_probe(meta), room=room):
        raise _refuse(
            f"{path.name} is another recording than the imported one, so its cuts and sync "
            "would be wrong. Import it as a new file."
        )
    audio = meta.audio_streams[0] if meta.audio_streams else None
    if source.channels and audio is None:
        raise _refuse(f"{path.name} has lost its sound, which keeps it in step. Import it again.")
    if room:
        now = now.model_copy(update={"duration_sec": was.duration_sec})
    moved = now.start_pts_sec - was.start_pts_sec
    return ChangedFile(path, before, print_.digest, source, stored, now, audio, moved)


def use_changed_file(
    ws: ProjectWorkspace,
    *,
    camera_id: str,
    media_id: str,
    probe: VideoProbeFn | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> RelinkVideoMediaResult:
    """Take the file that is in the place of a camera file for it (undoable).

    It is read in full for its hash. A cancel meanwhile changes nothing.
    """
    changed = check_changed_file(ws, camera_id=camera_id, media_id=media_id, probe=probe)
    path, source, now, audio = changed.path, changed.source, changed.video, changed.audio
    with whole_read(f"Reading {path.name}", cancel_check) as read:
        with reading(path.name):
            whole = stream_sha256(
                path, on_progress=partial(read.on_read, path), should_cancel=read.stopped
            )
            if file_stamp(path) != changed.before:
                raise _refuse(f"{path.name} is still changing. Try again when it is done.")
        read.stopped()
    storage = MediaStorage(
        mode=changed.stored.mode,
        quick_fp=changed.quick_fp,
        sha256=whole.sha256,
        size_bytes=whole.size_bytes,
    )

    def apply(project: EpisodeProject) -> None:
        media, current = locate_same_media(project, camera_id, media_id, source)
        _refuse_held(project, changed.quick_fp, source.path)
        current.video, current.storage = now, storage
        current.duration_sec = now.duration_sec
        current.sample_rate = audio.sample_rate if audio else None
        current.channels = audio.channels if audio else None
        media.sync = [on_moved_clock(row, changed.moved_sec) for row in media.sync]
        media.left_sync = [on_moved_clock(row, changed.moved_sec) for row in media.left_sync]

    submit_camera_mutation(
        ws,
        f"use changed {media_id}",
        f"used changed {media_id}",
        apply,
        operation="use_changed_camera_file",
    )
    is_another_file(path, changed.quick_fp, ws.path.parent)
    return RelinkVideoMediaResult(
        camera_id, media_id, source.id, source.path, source.path, "recording"
    )
