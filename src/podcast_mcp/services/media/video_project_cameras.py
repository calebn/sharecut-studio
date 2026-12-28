"""The camera files of a project, by the key that their previews are stored under."""

from __future__ import annotations

from pathlib import Path

from podcast_mcp.engines.video_cache import validate_quick_fp
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.services.media._video_proxies_build import (
    CameraVideoSource,
    _plain_path,
    video_source,
)
from podcast_mcp.util.coded_error import CodedValueError


def project_has_cameras(project: EpisodeProject) -> bool:
    """Return whether *project* has any registered cameras on its timeline."""
    return bool(project.timeline.cameras)


def project_camera_quick_fps(project: EpisodeProject) -> tuple[str, ...]:
    """Return unique valid ``quick_fp`` keys for camera media referenced by *project*."""
    ids = {media.source_id for cam in project.timeline.cameras for media in cam.media}
    fps: list[str] = []
    for src in project.sources:
        raw = src.storage.quick_fp if src.id in ids and src.storage is not None else None
        if raw:
            try:
                fps.append(validate_quick_fp(raw))
            except CodedValueError:
                continue
    return tuple(dict.fromkeys(fps))


def resolve_project_camera_source(
    project: EpisodeProject, workspace: Path, quick_fp: str
) -> CameraVideoSource:
    """Resolve one camera-referenced ``SourceRecording`` in *project* into a ``CameraVideoSource``."""
    fp = validate_quick_fp(quick_fp)
    if not project.timeline.cameras:
        raise CodedValueError("This project has no video.", code="no_video")
    ids = {media.source_id for cam in project.timeline.cameras for media in cam.media}
    src = next(
        (s for s in project.sources if s.id in ids and s.storage and s.storage.quick_fp == fp),
        None,
    )
    if src is None:
        raise CodedValueError("Camera media missing from project.", code="camera_media_missing")
    raw_path = _plain_path(src.path)
    return video_source(src, raw_path if raw_path.is_absolute() else workspace / raw_path, fp)


def project_camera_sources(project: EpisodeProject, workspace: Path) -> list[CameraVideoSource]:
    """Every camera file previews can be built from; one without video metadata is left out."""
    sources = []
    for fp in project_camera_quick_fps(project):
        try:
            sources.append(resolve_project_camera_source(project, workspace, fp))
        except CodedValueError:
            continue
    return sources
