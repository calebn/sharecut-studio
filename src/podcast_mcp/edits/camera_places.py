"""What becomes of a camera's place in the show when the recording it follows is another file, or
the show goes back to an older version (#6033, #6041)."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field

from podcast_mcp.edits.program_direct import camera_media_spans, redirect_after_media, spans_by_file
from podcast_mcp.engines.camera_frame import camera_syncs, on_other_lead
from podcast_mcp.engines.off_record import RECORD_SOURCE_ID
from podcast_mcp.engines.video_segment_leads import leave_places, move_rows, take_off_rows
from podcast_mcp.models import Camera, CameraMedia, CameraSync, EpisodeProject, SourceRecording
from podcast_mcp.models.video import camera_name


@dataclass(frozen=True)
class PlacesBefore:
    """The cameras of a track before its audio is replaced."""

    track_id: str
    #: The track's own recording.
    own: frozenset[str] = frozenset()
    #: Every recording that the track played.
    played: frozenset[str] = frozenset()
    #: The camera files that were in sync with one of them.
    synced: frozenset[str] = frozenset()
    #: Where each of those showed, for the automatic cut.
    shown: Mapping[str, Sequence[tuple[float, float]]] = field(default_factory=dict)


def _files(project: EpisodeProject) -> list[CameraMedia]:
    return [media for camera in project.timeline.cameras for media in camera.media]


def _own(project: EpisodeProject, track_id: str) -> frozenset[str]:
    ids = project.equivalent_source_ids(track_id, None)
    return frozenset(source_id for source_id in ids if source_id is not None)


def _played(project: EpisodeProject, track_id: str) -> frozenset[str]:
    used = (clip.source_id for clip in project.clips if clip.track_id == track_id)
    return _own(project, track_id) | {source_id for source_id in used if source_id is not None}


def _in_sync(project: EpisodeProject, track_id: str) -> frozenset[str]:
    cameras = (c for c in project.timeline.cameras if c.follows_track_id == track_id)
    return frozenset(media_id for camera in cameras for media_id in camera_syncs(project, camera))


def places_before(project: EpisodeProject, track_id: str) -> PlacesBefore:
    if not project.timeline.cameras:
        return PlacesBefore(track_id)
    synced = _in_sync(project, track_id)
    auto = project.timeline.program.director.enabled
    return PlacesBefore(
        track_id,
        _own(project, track_id),
        _played(project, track_id),
        synced,
        spans_by_file(project, set(synced)) if auto and synced else {},
    )


def carry_places(project: EpisodeProject, before: PlacesBefore, path: str) -> None:
    """Let each camera file follow the copy at *path* as it followed the track's own recording."""
    new = next((source.id for source in project.sources if source.path == path), None)
    if new is not None and new not in before.own:
        follow_copy(project, before.own, new)


def follow_copy(project: EpisodeProject, old: Collection[str], new: str) -> None:
    """Give each camera file that has a place by one of the *old* recordings the same place by
    *new*, a copy that counts the same seconds."""
    for media in _files(project):
        row = next((row for row in media.sync if row.lead_source_id in old), None)
        if row is None:
            continue
        rows = [other for other in media.sync if other.lead_source_id != new]
        row_id = media.id_beside(row, {other.id for other in rows})
        media.sync = [*rows, on_other_lead(row, new, 0.0, row_id)]


def forget_recordings(project: EpisodeProject, gone: Collection[str]) -> None:
    """Take the rows for the recordings *gone* off every camera file."""
    for media in _files(project):
        take_off_rows(media, gone)


def set_aside_places(project: EpisodeProject, before: PlacesBefore) -> None:
    """Hold where the cameras of a room were by the recordings that the track played before and that
    nothing plays now, so they don't count as in sync by them. An imported camera never does."""
    playing = {source_id for track in project.tracks for source_id in _played(project, track.id)}
    gone = before.played - playing
    for media in _files(project):
        if media.kind == "segment":
            leave_places(media, [row for row in media.sync if row.lead_source_id in gone])
            take_off_rows(media, gone)


def cameras_to_sync(project: EpisodeProject, before: PlacesBefore) -> list[str]:
    """The names of the track's cameras that lost their sync since *before*. In auto, the show is
    cut again where they were."""
    lost = before.synced - _in_sync(project, before.track_id)
    if lost:
        redirect_after_media(project, set(lost), [s for m in lost for s in before.shown.get(m, ())])
    cameras = project.timeline.cameras
    return [
        camera_name(camera, cameras)
        for camera in cameras
        if any(media.id in lost for media in camera.media)
    ]


def _same_recording(now: SourceRecording | None, then: SourceRecording) -> bool:
    """Whether two states of the project mean the same recording by one id. That of a room is it
    also once it left the project, or landed again as another file."""
    if RECORD_SOURCE_ID.match(then.id):
        return True
    if now is None:
        return False
    if now.storage is not None and then.storage is not None and then.storage.quick_fp:
        return now.storage.quick_fp == then.storage.quick_fp
    return now.path == then.path


@dataclass(frozen=True)
class KeptPlace:
    """The rows of a camera file in an older version of the show, with a better place."""

    sync: list[CameraSync]
    left_sync: list[CameraSync]


def _better(
    project: EpisodeProject, media: CameraMedia, now: CameraMedia, sources: Collection[str]
) -> KeptPlace | None:
    """*media* of an older version with the place that it got *now*. *sources* are the recordings
    that are the same in both."""
    source = project.source_by_id(media.source_id)
    video = source.video if source is not None else None
    end = video.start_pts_sec + video.duration_sec if video is not None else 0.0
    kept = media.model_copy(update={"sync": list(media.sync), "left_sync": list(media.left_sync)})
    since = [row for row in (*now.sync, *now.left_sync) if row.found]
    for row in since:
        was = kept.sync_for(row.lead_source_id)
        if row.lead_source_id not in sources or (was is not None and was.found):
            continue
        if was is not None:
            move_rows(kept, row.model_copy(update={"id": was.id}), end)
        else:
            row_id = kept.id_beside(row, {other.id for other in kept.sync})
            kept.sync = [*kept.sync, row.model_copy(update={"id": row_id})]
    leave_places(kept, [r for r in since if project.source_by_id(r.lead_source_id) is None])
    if (kept.sync, kept.left_sync) == (media.sync, media.left_sync):
        return None
    return KeptPlace(kept.sync, kept.left_sync)


def places_to_keep(
    project: EpisodeProject, cameras: Sequence[Camera], sources: Sequence[SourceRecording]
) -> dict[str, KeptPlace]:
    """By file, what *project*, an older version, takes over from the *cameras* and *sources* of
    the show as it is now.

    A place that the sound, a timecode or a person gave stays while the camera file, the recording
    and the track it follows are the same. It counts only where the older version has none, or has
    the file where the room's clock put it.
    """
    now = {source.id: source for source in sources}
    same = {source.id for source in project.sources if _same_recording(now.get(source.id), source)}
    held = {(c.id, c.follows_track_id, m.id): m for c in cameras for m in c.media}
    out: dict[str, KeptPlace] = {}
    for camera in project.timeline.cameras:
        used = camera_syncs(project, camera)
        for media in camera.media:
            found = held.get((camera.id, camera.follows_track_id, media.id))
            if found is None or found.source_id != media.source_id or media.source_id not in same:
                continue
            if any(row.found for row in used.get(media.id, ())):
                continue
            better = _better(project, media, found, same)
            if better is not None:
                out[media.id] = better
    return out


def keep_places(
    project: EpisodeProject, cameras: Sequence[Camera], sources: Sequence[SourceRecording]
) -> None:
    """Take over ``places_to_keep``. In auto, the show is cut again where those files are."""
    kept = places_to_keep(project, cameras, sources)
    if not kept:
        return
    auto = project.timeline.program.director.enabled
    before = camera_media_spans(project, set(kept)) if auto else []
    for media in _files(project):
        if (place := kept.get(media.id)) is not None:
            media.sync, media.left_sync = place.sync, place.left_sync
    redirect_after_media(project, set(kept), before)
