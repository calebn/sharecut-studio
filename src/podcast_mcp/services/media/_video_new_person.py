"""A person who is new to the show, from the sound of their own camera files (#6033).

The track gets the sound of the files, and the camera beside it is in step from the start: the
sound was cut out of the same file, so nothing has to be measured.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines.clips_ops import set_track_clips
from podcast_mcp.engines.media_names import reserved_raw_paths
from podcast_mcp.engines.render_invalidations import record_invalidation
from podcast_mcp.engines.track_ids import slug_track_id
from podcast_mcp.engines.track_media import (
    apply_full_span_media_asset,
    full_span_clip,
    record_audio,
    refresh_timeline_duration,
)
from podcast_mcp.engines.video_probe_parser import VideoProbeMetadata
from podcast_mcp.engines.video_sound import SoundOfFile, video_sound
from podcast_mcp.engines.video_sync import LedgerAnchor
from podcast_mcp.models import (
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    VideoStreamInfo,
)
from podcast_mcp.services.media.camera_sync import SyncEvidence, new_recording, next_id
from podcast_mcp.services.media.video_sound_file import (
    MadeSound,
    SoundToMake,
    publish_sound,
    sound_to_make,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.workspace_paths import workspace_relpath

#: A picture that runs on after the sound by up to this long is of the same recording's last
#: moment. The next file of the recording follows the sound, or there would be a gap in it.
_TAIL_SEC = 0.1
PERSON_NAME_MAX_CHARS = 100
#: For a name that shows nothing, at an import and later.
NAME_NEEDED = "Type a name for the camera."


@dataclass(frozen=True)
class NewPerson:
    track: Track
    #: The recording of each file, in the order of the files.
    leads: tuple[SourceRecording, ...]


def sound_of_person(path: Path, meta: VideoProbeMetadata) -> SoundToMake:
    """What to take out of a file that is to make a new person. Refused without sound."""
    return sound_to_make(
        path,
        SoundOfFile(
            video_sound(meta.audio_streams), meta.container_start_sec, meta.duration_sec or 0.0
        ),
        if_silent=", so it can't make a new person. Pick whose camera it is",
    )


def refuse_long_name(name: str) -> None:
    """Files are named after a person, and a file system has its limit."""
    if len(name) > PERSON_NAME_MAX_CHARS:
        raise CodedValueError(
            f"This name is too long. Use up to {PERSON_NAME_MAX_CHARS} characters.",
            code="invalid_arguments",
        )


def known_start(video: VideoStreamInfo, given: SyncEvidence | None) -> SyncEvidence:
    """The sound that was taken out of a file starts where the file starts."""
    anchor = LedgerAnchor(video.start_pts_sec, 0.0)
    return SyncEvidence([anchor], lip_offset_ms=given.lip_offset_ms if given else 0.0)


def add_person(
    project: EpisodeProject,
    name: str,
    sounds: Sequence[MadeSound],
    picture_ends: Sequence[float],
    created: list[Path],
) -> NewPerson:
    """A dialogue track with the *sounds*, one after another, as an imported audio file gets."""
    root = project.workspace_path().resolve()
    media: list[MediaAsset] = []
    for made in sounds:
        path = publish_sound(root, made, reserved_raw_paths(project) | {m.path for m in media})
        created.append(path)
        media.append(made.media.model_copy(update={"path": workspace_relpath(project, path)}))
    base = slug_track_id(name)
    taken = {track.id for track in project.tracks}
    track_id = next_id(f"{base}_", taken | {f"{base}_1"}) if base in taken else base
    track = Track(id=track_id, label=name, role=TrackRole.DIALOGUE, speaker=name)
    project.tracks.append(track)
    leads: list[SourceRecording] = []
    for asset in media:
        leads.append(new_recording(project, track, asset))
        project.sources.append(leads[-1])
        record_audio(project, asset.path)
    if len(media) == 1:
        apply_full_span_media_asset(project, track, media[0])
    else:
        track.media = media[0]
        clips, at = [], 0.0
        for lead, picture_end in zip(leads, picture_ends, strict=True):
            length = lead.duration_sec or 0.0
            clip = full_span_clip(track_id, length)
            clips.append(clip.model_copy(update={"source_id": lead.id, "timeline_start": at}))
            at += length if picture_end - length <= _TAIL_SEC else picture_end
        set_track_clips(project, track_id, clips)
        refresh_timeline_duration(project)
    record_invalidation(project, track_ids=[track_id], reason="other")
    return NewPerson(track, tuple(leads))


__all__ = [
    "NAME_NEEDED",
    "NewPerson",
    "add_person",
    "known_start",
    "refuse_long_name",
    "sound_of_person",
]
