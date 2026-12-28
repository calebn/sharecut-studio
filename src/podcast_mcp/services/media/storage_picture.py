"""Which originals the picture still needs on this computer, so freeing space leaves them (#6785)."""

from __future__ import annotations

from collections.abc import Mapping

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.media.video_project_cameras import project_camera_sources
from podcast_mcp.services.media.video_proxies import VideoProxyService
from podcast_mcp.util.coded_error import CodedValueError

IN_PICTURE = "storage_release_in_picture"
NO_PREVIEWS = "storage_release_no_previews"


def _overlay_sources(project: EpisodeProject) -> set[str]:
    overlays = project.timeline.program.overlays
    return {overlay.ref for overlay in overlays if overlay.kind != "lower_third"}


def _with_previews(project: EpisodeProject, wanted: set[str | None] | None) -> set[str]:
    """The ``quick_fp`` of each camera file that plays without the file itself."""
    workspace = project.workspace_path()
    service = VideoProxyService(workspace)
    ready = set()
    for source in project_camera_sources(project, workspace):
        if wanted is not None and source.quick_fp not in wanted:
            continue
        try:
            done, total = service.preview_counts(source)
        except (CodedValueError, OSError):
            done, total = 0, 1
        if done >= total:
            ready.add(source.quick_fp)
    return ready


def kept_for_picture(project: EpisodeProject, path: str | None = None) -> Mapping[str, str]:
    """By path, why an original has to stay: the picture is made from the file itself.

    *path* asks for one original only.
    """
    sources = [s for s in project.sources if path is None or s.path == path]
    wanted = None if path is None else {s.storage.quick_fp for s in sources if s.storage}
    overlays, ready = _overlay_sources(project), _with_previews(project, wanted)
    cameras = {media.source_id for camera in project.timeline.cameras for media in camera.media}
    kept = {}
    for source in sources:
        if source.id in overlays:
            kept[source.path] = IN_PICTURE
        elif source.id in cameras and not (source.storage and source.storage.quick_fp in ready):
            kept[source.path] = NO_PREVIEWS
    return kept


__all__ = ["IN_PICTURE", "NO_PREVIEWS", "kept_for_picture"]
