"""Take camera files out of a project in memory: by the host, or because a file is gone."""

from __future__ import annotations

import json
from collections.abc import Sequence, Set

from podcast_mcp.edits.program_direct import redirect_program
from podcast_mcp.edits.program_remap import shot_on
from podcast_mcp.engines.camera_frame import CameraSpan, camera_syncs
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject, Shot
from podcast_mcp.models.video import Camera, CameraMedia

_SEGMENTS = "media/video_segments/"


def drop_camera_media(
    project: EpisodeProject, camera: Camera, going: Sequence[CameraMedia]
) -> bool:
    """Remove the files *going* from *camera*. True when none was left and the camera went too."""
    last = len(going) == len(camera.media)
    seen = _seen_in(project, camera, None if last else {media.id for media in going})
    camera.media = [media for media in camera.media if media not in going]
    program = project.timeline.program
    if last:
        project.timeline.cameras.remove(camera)
        program.shots = _without(project, camera.id)
    _drop_unused_sources(project, {media.source_id for media in going})
    if not project.timeline.cameras:
        # The next camera's Auto then makes the first cuts.
        program.director = program.director.model_copy(update={"enabled": False})
    elif program.director.enabled and seen:
        redirect_program(project, seen, 0.0, cuts=False)
    return last


def leave_out_gone_video(
    project: EpisodeProject, held_before: Set[str], only: Set[str] | None = None
) -> set[str]:
    """After a history move, leave out guest camera files the move brought back that are gone.

    The host can delete a segment's file once no source names it, but history still names it.
    *held_before* are the source paths of the project before the move, and *only* limits what
    may go. Answers the paths left out. Does nothing without the media folder, since the drive
    may only be unmounted.
    """
    root = project.workspace_path()
    if not (root / "media").is_dir():
        return set()
    gone = {
        source.id: source.path
        for source in project.sources
        if source.path.startswith(_SEGMENTS)
        and source.path not in held_before
        and (only is None or source.path in only)
        and (source.storage is None or source.storage.remote is None)
        and not (root / source.path).is_file()
    }
    if not gone:
        return set()
    project.timeline.clips = [c for c in project.timeline.clips if c.source_id not in gone]
    for camera in list(project.timeline.cameras):
        going = [media for media in camera.media if media.source_id in gone]
        if going:
            drop_camera_media(project, camera, going)
    _drop_unused_sources(project, set(gone))
    return set(gone.values())


def _seen_in(
    project: EpisodeProject, camera: Camera, media_ids: set[str] | None
) -> list[tuple[float, float]]:
    """The shots that show the camera, or just its files *media_ids*. The others stay as cut."""
    timeline = SessionTimeline(project, frozen=True)
    return [
        (shot.start, shot.end)
        for shot in project.timeline.program.shots
        if camera.id in (shot.cam, *shot.also)
        and (
            media_ids is None
            or any(
                isinstance(span, CameraSpan) and span.media_id in media_ids
                for span in timeline.camera_spans(camera, shot.start, shot.end)
            )
        )
    ]


def _without(project: EpisodeProject, camera_id: str) -> list[Shot]:
    """The shots with another camera where they showed *camera_id*: one that was beside it, or
    that of the shot before."""
    shots = sorted(project.timeline.program.shots, key=lambda s: (s.start, s.end))
    # One in sync first: the show can't be exported with a shot of another.
    left = sorted(project.timeline.cameras, key=lambda camera: not camera_syncs(project, camera))
    if not left:
        return []
    shown = [cam for shot in shots for cam in (shot.cam, *shot.also) if cam != camera_id]
    stand_in = (shown or [left[0].id])[0]
    kept = {camera.id for camera in project.timeline.cameras} - {camera_id}
    out: list[Shot] = []
    for shot in shots:
        out.append(shot_on(shot, kept, stand_in))
        stand_in = out[-1].cam
    return out


def _drop_unused_sources(project: EpisodeProject, source_ids: set[str]) -> None:
    """Forget recordings that nothing else in the project names, such as a clip of their sound.

    One with a copy in the bucket stays, since only its record says where that is.
    """
    rest = project.model_dump_json(exclude={"sources", "history"})
    project.sources = [
        source
        for source in project.sources
        if source.id not in source_ids
        or json.dumps(source.id) in rest
        or (source.storage is not None and source.storage.remote is not None)
    ]
