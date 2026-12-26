"""Go on with a camera file that a tool changed where it is (#6034).

A title or a location written into a video changes its bytes, and nothing on disk is the
imported file any more, so a relink finds none. Its shots and its sync stay right as long as
it is the same recording.
"""

from __future__ import annotations

from pathlib import Path

from podcast_mcp.engines.camera_frame import on_moved_clock
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.video_identity import compute_quick_fp, stream_sha256
from podcast_mcp.engines.video_probe_parser import (
    parse_video_probe_payload,
    video_stream_info_from_probe,
)
from podcast_mcp.models import EpisodeProject, MediaStorage
from podcast_mcp.models.video import VideoStreamInfo, camera_name
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.camera_sync import locate_camera_media, submit_camera_mutation
from podcast_mcp.services.media.video_ingest import (
    RelinkVideoMediaResult,
    VideoProbeFn,
    checked_source_path,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import file_stamp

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


def _holder(project: EpisodeProject, digest: str, path: str) -> str | None:
    """The camera that has these bytes from another file than *path*, which two cameras can share."""
    for camera in project.timeline.cameras:
        for media in camera.media:
            other = project.source_by_id(media.source_id)
            if other is None or other.storage is None or other.path == path:
                continue
            if other.storage.quick_fp == digest:
                return camera_name(camera, project.timeline.cameras)
    return None


def use_changed_file(
    ws: ProjectWorkspace, *, camera_id: str, media_id: str, probe: VideoProbeFn | None = None
) -> RelinkVideoMediaResult:
    """Take the file that is in the place of a camera file for it (undoable).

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
    if holder := _holder(ws.project, print_.digest, source.path):
        raise _refuse(f"{path.name} is already in {holder}.")
    meta = parse_video_probe_payload((probe or FFmpegEngine().probe_video_json)(path))
    room = media.kind == "segment"
    if meta.duration_sec is None or _other_recording(
        was, now := video_stream_info_from_probe(meta), room=room
    ):
        raise _refuse(
            f"{path.name} is another recording than the imported one, so its cuts and sync "
            "would be wrong. Import it as a new file."
        )
    audio = meta.audio_streams[0] if meta.audio_streams else None
    if source.channels and audio is None:
        raise _refuse(f"{path.name} has lost its sound, which keeps it in step. Import it again.")
    whole = stream_sha256(path)
    if file_stamp(path) != before:
        raise _refuse(f"{path.name} is still changing. Try again when it is done.")
    if room:
        now = now.model_copy(update={"duration_sec": was.duration_sec})
    moved = now.start_pts_sec - was.start_pts_sec
    storage = MediaStorage(
        mode=stored.mode,
        quick_fp=print_.digest,
        sha256=whole.sha256,
        size_bytes=whole.size_bytes,
    )

    def apply(project: EpisodeProject) -> None:
        _, media, current = locate_camera_media(project, camera_id, media_id)
        if current.path != source.path or current.storage != stored:
            raise _refuse("This camera file changed in the show meanwhile. Try again.")
        current.video, current.storage = now, storage
        current.duration_sec = now.duration_sec
        current.sample_rate = audio.sample_rate if audio else None
        current.channels = audio.channels if audio else None
        media.sync = [on_moved_clock(row, moved) for row in media.sync]

    submit_camera_mutation(
        ws,
        f"use changed {media_id}",
        f"used changed {media_id}",
        apply,
        operation="use_changed_camera_file",
    )
    return RelinkVideoMediaResult(
        camera_id, media_id, source.id, source.path, source.path, "recording"
    )
