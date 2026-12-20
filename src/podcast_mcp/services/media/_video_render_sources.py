"""Camera-source, SessionTimeline slice, master-audio, and cache path helpers (VID-11)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

from podcast_mcp.engines.camera_frame import CameraFrame
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.video_export import (
    _master_audio_file,
    _resolve_contained_path,
)
from podcast_mcp.util.coded_error import CodedValueError

_CACHE_DIR_RE = re.compile(
    r"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,63}(?:/[A-Za-z0-9][A-Za-z0-9_.-]{0,63})*\Z"
)


def validate_cache_dir_rel(cache_dir_rel: str) -> str:
    """Validate and return a safe workspace-relative chunk cache directory path."""
    if (
        not isinstance(cache_dir_rel, str)
        or not _CACHE_DIR_RE.fullmatch(cache_dir_rel)
        or any(seg in {".", ".."} for seg in cache_dir_rel.split("/"))
    ):
        raise CodedValueError(
            "cache_dir_rel must be a safe relative directory path.", code="invalid_path"
        )
    return cache_dir_rel


def concat_line(chunk_path: Path) -> str:
    """Format one single-quoted FFmpeg concat demuxer line for *chunk_path*."""
    escaped = chunk_path.resolve().as_posix().replace("'", "'\\''")
    return f"file '{escaped}'\n"


def resolve_camera_sources(ws: ProjectWorkspace, ws_root: Path) -> Mapping[str, Path]:
    """Validate and map every camera media ``source_id`` to its contained file path."""
    sources: dict[str, Path] = {}
    for cam in ws.project.timeline.cameras:
        if not cam.media:
            raise CodedValueError(
                f"Camera {cam.id!r} has no media for render.", code="missing_media"
            )
        for media in cam.media:
            if media.source_id in sources:
                continue
            src = ws.project.source_by_id(media.source_id)
            if src is None:
                raise CodedValueError(
                    f"Camera source {media.source_id!r} is missing.", code="missing_media"
                )
            resolved = _resolve_contained_path(ws_root, src.path, label=f"camera {cam.id}")
            if not resolved.is_file():
                raise CodedValueError(
                    f"Camera {cam.id!r} source file is absent on disk.", code="missing_media"
                )
            sources[media.source_id] = resolved
    return sources


def resolve_master_audio(
    ws: ProjectWorkspace,
    ws_root: Path,
    master_audio_path: Path | str | None,
    *,
    require_master_audio: bool,
) -> Path | None:
    """Resolve explicit or default master audio mix file if present or required."""
    if master_audio_path is not None:
        return _master_audio_file(ws.project, ws_root, master_audio_path, strict=True)
    resolved = _master_audio_file(ws.project, ws_root, None, strict=False)
    if resolved is None and require_master_audio:
        raise CodedValueError(
            "Master audio mix is absent on disk; render mix before video export.",
            code="missing_media",
        )
    return resolved


def resolve_camera_slice(
    project: EpisodeProject,
    sources: Mapping[str, Path],
    timeline: SessionTimeline,
    camera_id: str,
    start_sec: float,
    fallback_source_id: str | None = None,
) -> tuple[Path, float | None]:
    """Resolve camera media path and source PTS via ``SessionTimeline.camera_frame_at``."""
    cam = next((c for c in project.timeline.cameras if c.id == camera_id), None)
    if cam is not None:
        frame = timeline.camera_frame_at(cam.id, start_sec)
        if isinstance(frame, CameraFrame):
            media = next((m for m in cam.media if m.id == frame.media_id), None)
            if media is not None and media.source_id in sources:
                return sources[media.source_id], max(0.0, float(frame.pts_sec))
        if fallback_source_id is not None and fallback_source_id in sources:
            return sources[fallback_source_id], None
        if cam.media and cam.media[0].source_id in sources:
            return sources[cam.media[0].source_id], None
    if fallback_source_id is not None and fallback_source_id in sources:
        return sources[fallback_source_id], None
    return next(iter(sources.values())), None


def resolve_social_clip_slice(
    project: EpisodeProject,
    sources: Mapping[str, Path],
    timeline: SessionTimeline,
    start_sec: float,
) -> tuple[Path, float | None]:
    """Select active program-shot camera at *start_sec* and resolve its synced source slice."""
    for sh in sorted(project.timeline.program.shots, key=lambda s: (s.start, s.end, s.id)):
        if sh.start - 1e-9 <= start_sec < sh.end - 1e-9:
            return resolve_camera_slice(project, sources, timeline, sh.cam, start_sec)
    cams = project.timeline.cameras
    if cams:
        return resolve_camera_slice(project, sources, timeline, cams[0].id, start_sec)
    return next(iter(sources.values())), None
