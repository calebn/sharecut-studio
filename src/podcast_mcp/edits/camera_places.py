"""What becomes of a camera's place in the show when the recording it follows is another file, or
the show goes back to an older version (#6033, #6041)."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from podcast_mcp.edits.program_direct import camera_media_spans, redirect_after_media, spans_by_file
from podcast_mcp.engines.camera_frame import camera_syncs, on_other_lead
from podcast_mcp.engines.off_record import RECORD_SOURCE_ID
from podcast_mcp.engines.track_media import holds_recorded_audio
from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.engines.video_segment_leads import leave_places, move_rows, take_off_rows
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    EpisodeProject,
    Shot,
    SourceRecording,
)
from podcast_mcp.models.video import camera_name
from podcast_mcp.util.workspace_paths import resolve_under_workspace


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
    changed: bool = False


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
    heard = followed_file(project, track_id)
    auto = project.timeline.program.director.enabled
    return PlacesBefore(
        track_id,
        _own(project, track_id),
        _played(project, track_id),
        synced,
        spans_by_file(project, set(synced)) if auto and synced else {},
        heard is not None and not holds_recorded_audio(project, heard, project.sources),
    )


def followed_ids(project: EpisodeProject) -> set[str]:
    """The recordings that some camera file has a place by."""
    return {row.lead_source_id for media in _files(project) for row in media.sync}


def followed_file(project: EpisodeProject, track_id: str) -> Path | None:
    """The track's own audio file, where some camera file has a place by it."""
    track = project.track_by_id(track_id)
    if track is None or track.media is None or not (followed := followed_ids(project)):
        return None
    if followed.isdisjoint(_own(project, track_id)):
        return None
    return resolve_under_workspace(project, track.media.path)


def carry_places(
    project: EpisodeProject, before: PlacesBefore, path: str, later_sec: float | None
) -> None:
    """Let each camera file follow the copy at *path* as it followed the track's own recording.

    The copy has the same sound *later_sec* later. Without it nothing says where the cameras are.
    """
    new = next((source.id for source in project.sources if source.path == path), None)
    if new is None or new in before.own or later_sec is None or before.changed:
        return
    follow_copy(project, before.own, new, later_sec)
    if later_sec:
        spans = [span for shown in before.shown.values() for span in shown]
        redirect_after_media(project, set(before.synced), spans)


def follow_copy(project: EpisodeProject, old: Collection[str], new: str, later_sec: float) -> None:
    """Give each camera file that has a place by one of the *old* recordings the same place by
    *new*, a copy that has the same sound *later_sec* later."""
    for media in _files(project):
        row = next((row for row in media.sync if row.lead_source_id in old), None)
        if row is None:
            continue
        rows = [other for other in media.sync if other.lead_source_id != new]
        row_id = media.id_beside(row, {other.id for other in (*rows, *media.left_sync)})
        media.sync = [*rows, on_other_lead(row, new, later_sec, row_id)]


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
        if before.changed:
            take_off_rows(media, before.own & playing)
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


def _same_recording(
    project: EpisodeProject, now: SourceRecording | None, then: SourceRecording
) -> bool:
    """Whether two states of *project* mean the same recording by one id.

    That of a room is it also once it left the project, or landed again to another file. The same
    file it is then, since one that begins at another second gives a camera another place."""
    of_room = RECORD_SOURCE_ID.match(then.id) is not None
    if now is None:
        return of_room
    if now.storage is not None and then.storage is not None and then.storage.quick_fp:
        return now.storage.quick_fp == then.storage.quick_fp
    if now.path == then.path:
        return True
    if not of_room or now.duration_sec != then.duration_sec:
        return False
    try:
        one, other = (
            compute_quick_fp(resolve_under_workspace(project, source.path))
            for source in (now, then)
        )
    except (OSError, ValueError):
        return False
    return one == other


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
    held_now = (*now.sync, *now.left_sync)
    since = [row for row in held_now if row.found]
    names: dict[str, str] = {}
    for row in (*media.sync, *media.left_sync):
        # An id that stands for another measurement in the other version.
        if row not in held_now and (name := media.measured_as(row)) != media.landed_row_id:
            both = {*map(media.measured_as, (*media.sync, *media.left_sync, *held_now))}
            names[name] = media.new_row_id(f"{media.id}_sync", both | set(names.values()))
    added: list[CameraSync] = []
    for row in since:
        was = kept.sync_for(row.lead_source_id)
        if was is None:
            added.append(row)
        elif row.lead_source_id in sources and not was.found:
            move_rows(kept, row.model_copy(update={"id": was.id}), end)
            names[media.measured_as(row)] = media.measured_as(was)
    renamed = [
        row.model_copy(update={"id": names.get(media.measured_as(row), row.id)}) for row in added
    ]
    for row in renamed:
        if row.lead_source_id in sources:
            row_id = kept.id_beside(row, {r.id for r in (*kept.sync, *kept.left_sync)})
            kept.sync = [*kept.sync, row.model_copy(update={"id": row_id})]
    leave_places(kept, [r for r in renamed if project.source_by_id(r.lead_source_id) is None])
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
    same = {
        source.id
        for source in project.sources
        if _same_recording(project, now.get(source.id), source)
    }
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
    project: EpisodeProject,
    cameras: Sequence[Camera],
    sources: Sequence[SourceRecording],
    shots: Sequence[Shot] = (),
) -> None:
    """Take over ``places_to_keep``. In auto, the show is cut again where those files are.

    A new shot that is one of *shots*, those there now, has its id: it is no change.
    """
    kept = places_to_keep(project, cameras, sources)
    if not kept:
        return
    auto = project.timeline.program.director.enabled
    before = camera_media_spans(project, set(kept)) if auto else []
    for media in _files(project):
        if (place := kept.get(media.id)) is not None:
            media.sync, media.left_sync = place.sync, place.left_sync
    known = {shot.id for shot in project.timeline.program.shots}
    redirect_after_media(project, set(kept), before)
    there = {_without_id(shot): shot.id for shot in shots if shot.id not in known}
    for shot in project.timeline.program.shots:
        if shot.id not in known:
            shot.id = there.get(_without_id(shot), shot.id)


def _without_id(shot: Shot) -> str:
    return shot.model_dump_json(exclude={"id"})


def only_places_differ(cameras: Sequence[Camera], kept: Collection[str]) -> str | None:
    """Why there is nothing to go back to where an older version differs only in the place of the
    files *kept*. None without one that is in the show."""
    named = [
        camera_name(camera, cameras)
        for camera in cameras
        if any(media.id in kept for media in camera.media)
    ]
    if not named:
        return None
    if len(named) == 1:
        return (
            f"Nothing else changed since this point, and {named[0]} keeps its newer place. "
            "If that's off, sync it again or set its offset in Video, Cameras."
        )
    return (
        f"Nothing else changed since this point, and {', '.join(named[:-1])} and {named[-1]} keep "
        "their newer places. If they're off, sync them again or set their offsets in Video, "
        "Cameras."
    )
