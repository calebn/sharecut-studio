"""Take a camera, or one of its files, out of the project (#6033)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

from podcast_mcp.edits.camera_drop import drop_camera_media
from podcast_mcp.models import EpisodeProject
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
    removed = drop_camera_media(project, camera, going)
    return RemoveCameraResult(camera.id, camera.label, tuple(m.id for m in going), removed)
