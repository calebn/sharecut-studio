from __future__ import annotations

import logging

from podcast_mcp.edits.cut_replay import forget_source
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import find_landed_segment, segment_media_take_id
from podcast_mcp.services.record.video_landing_lead import CAMERA_PREFIX
from podcast_mcp.services.record.video_segment_store import (
    VideoSegmentState,
    cached_video_segment_store,
)
from podcast_mcp.services.session_sync import sync_db_path
from podcast_mcp.util.workspace_admission import project_ref

log = logging.getLogger(__name__)


def video_take_id(session_id: str, take: int, participant_id: str) -> str:
    return f"{session_id}/{take}/{participant_id}"


def record_landed_video(workspace: ProjectWorkspace, session_id: str, take: int) -> None:
    saved = ProjectWorkspace.open(workspace.path, adopt=False).project
    prefix = f"{session_id}/{take}/"
    if not any(
        (owner := segment_media_take_id(media)) is not None and owner.startswith(prefix)
        for cam in saved.timeline.cameras
        for media in cam.media
    ):
        return
    project = workspace.project
    store = cached_video_segment_store(sync_db_path(project), workspace_ref=project_ref(project))
    rows = [
        row
        for row in store.non_terminal_rows(session_id)
        if row.take_index == take and row.state is VideoSegmentState.STAGED
    ]
    if not rows:
        return
    for row in rows:
        media_id = find_landed_segment(
            saved,
            take_id=video_take_id(session_id, take, row.participant_id),
            segment_index=row.segment_index,
            sha256=row.sha256,
        )
        if media_id is None:
            continue
        store.transition(
            row.key,
            row.sha256,
            VideoSegmentState.STAGED,
            VideoSegmentState.LANDED,
            media_id=media_id,
        )


def mark_video_discarded(project: EpisodeProject, session_id: str, take: int) -> None:
    try:
        store = cached_video_segment_store(
            sync_db_path(project), workspace_ref=project_ref(project)
        )
        store.mark_take_discarded(session_id, take)
    except Exception:
        log.warning("could not mark discarded video rows session=%s take=%s", session_id, take)


def drop_take_media(
    project: EpisodeProject, session_id: str, take: int, source_prefix: str
) -> tuple[set[str], set[str]]:
    drop_ids = {src.id for src in project.sources if src.id.startswith(source_prefix)}
    drop_tracks = {clip.track_id for clip in project.clips if clip.source_id in drop_ids}
    for source_id in drop_ids:
        forget_source(project, source_id)
    project.sources = [src for src in project.sources if src.id not in drop_ids]
    project.clips = [clip for clip in project.clips if clip.source_id not in drop_ids]
    prefix = f"{session_id}/{take}/"
    gone = set(drop_ids)
    emptied: set[str] = set()
    for cam in project.timeline.cameras:
        kept_media = []
        for media in cam.media:
            owner = segment_media_take_id(media)
            if owner is not None and owner.startswith(prefix):
                gone.add(media.source_id)
            else:
                kept_media.append(media)
        if len(kept_media) != len(cam.media):
            cam.media = kept_media
            if not kept_media:
                emptied.add(cam.id)
    project.sources = [src for src in project.sources if src.id not in gone]
    for cam in project.timeline.cameras:
        for media in cam.media:
            media.sync = [row for row in media.sync if row.lead_source_id not in gone]
    named: set[str] = set()
    for shot in project.timeline.program.shots:
        named.add(shot.cam)
        named.update(shot.also)
    project.timeline.cameras = [
        cam
        for cam in project.timeline.cameras
        if not (
            cam.id.startswith(CAMERA_PREFIX)
            and not cam.media
            and cam.id not in named
            and (cam.id in emptied or cam.follows_track_id in drop_tracks)
        )
    ]
    return drop_tracks, {cam.follows_track_id for cam in project.timeline.cameras}


def drop_take_tracks(
    project: EpisodeProject, drop_tracks: set[str], camera_tracks: set[str]
) -> None:
    kept = {clip.track_id for clip in project.clips}
    for track in project.tracks:
        if track.id in drop_tracks and track.id in camera_tracks and track.id not in kept:
            track.timeline_empty = True
    kept |= camera_tracks
    project.tracks = [
        track for track in project.tracks if track.id not in drop_tracks or track.id in kept
    ]
