"""Take a camera, or one of its files, out of the project (#6033)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

from podcast_mcp.edits.program_direct import redirect_program
from podcast_mcp.engines.camera_frame import CameraSpan, camera_syncs
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject, Shot
from podcast_mcp.models.video import Camera, CameraMedia
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.camera_sync import locate_camera_media, submit_camera_mutation
from podcast_mcp.services.media.video_ingest import known_camera

__all__ = ["RemoveCameraResult", "remove_camera"]


@dataclass(frozen=True)
class RemoveCameraResult:
    camera_id: str
    label: str
    #: The files that went, by media id.
    media_ids: tuple[str, ...]
    #: The camera went too, since it has no file left.
    camera_removed: bool

    def to_dict(self) -> Mapping[str, Any]:
        return {**asdict(self), "media_ids": list(self.media_ids)}


def remove_camera(
    ws: ProjectWorkspace, *, camera_id: str, media_id: str | None = None
) -> RemoveCameraResult:
    """Take out one file of a camera, or without ``media_id`` the camera with all of them.

    One undoable step. The files themselves stay on disk, so an undo has them back. Shots of a
    camera that goes get another one.
    """
    _files_to_go(ws.project, camera_id, media_id)
    return submit_camera_mutation(
        ws,
        f"remove from camera {camera_id}",
        f"removed from camera {camera_id}",
        lambda project: _apply(project, camera_id, media_id),
        operation="remove_camera",
    )


def _files_to_go(
    project: EpisodeProject, camera_id: str, media_id: str | None
) -> tuple[Camera, list[CameraMedia]]:
    if media_id is not None:
        camera, media, _source = locate_camera_media(project, camera_id, media_id)
        return camera, [media]
    camera = known_camera(project, camera_id)
    return camera, list(camera.media)


def _apply(project: EpisodeProject, camera_id: str, media_id: str | None) -> RemoveCameraResult:
    camera, going = _files_to_go(project, camera_id, media_id)
    last = len(going) == len(camera.media)
    seen = _seen_in(project, camera, None if last else going[0].id)
    camera.media = [media for media in camera.media if media not in going]
    program = project.timeline.program
    if last:
        project.timeline.cameras.remove(camera)
        program.shots = _without(project, camera_id)
    _drop_unused_sources(project, {media.source_id for media in going})
    if not project.timeline.cameras:
        # The next camera's Auto then makes the first cuts.
        program.director = program.director.model_copy(update={"enabled": False})
    elif program.director.enabled and seen:
        redirect_program(project, seen, 0.0, cuts=False)
    return RemoveCameraResult(camera.id, camera.label, tuple(m.id for m in going), last)


def _seen_in(
    project: EpisodeProject, camera: Camera, media_id: str | None
) -> list[tuple[float, float]]:
    """The shots that show the camera, or just its file *media_id*. The others stay as cut."""
    timeline = SessionTimeline(project, frozen=True)
    return [
        (shot.start, shot.end)
        for shot in project.timeline.program.shots
        if camera.id in (shot.cam, *shot.also)
        and (
            media_id is None
            or any(
                isinstance(span, CameraSpan) and span.media_id == media_id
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
    out: list[Shot] = []
    for shot in shots:
        also = [cam for cam in shot.also if cam != camera_id]
        changes: dict[str, Any] = {}
        if shot.cam == camera_id:
            cam, *also = also or [stand_in]
            # Its framing, pin and check were for the picture that went.
            changes = {"cam": cam, "framing": None, "source": "auto", "reviewed": False}
            changes["reason"] = None
        elif also != shot.also and shot.reason == "layout_override" and not also:
            changes["reason"] = "manual_pin"
        kept = shot.model_copy(update={**changes, "also": also})
        out.append(kept)
        stand_in = kept.cam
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
