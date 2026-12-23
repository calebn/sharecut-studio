"""Previews of the files that b-roll shows, so that it plays in the app's picture (#6045).

A b-roll file gets the same playback files as a camera's, only for the parts that the show
uses and without a filmstrip. Its ``quick_fp`` is read from the file, since the project keeps none.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.engines.video_probe_parser import effective_display_dimensions
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.video import Overlay
from podcast_mcp.services.media._video_export_paths import _resolve_contained_path
from podcast_mcp.services.media._video_proxies_build import CameraVideoSource, video_source
from podcast_mcp.services.media.camera_timeline import camera_file_seconds
from podcast_mcp.services.media.video_proxies import (
    project_camera_quick_fps,
    project_camera_sources,
    resolve_project_camera_source,
)
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import FileStamp, file_stamp

_QUICK_FP: BoundedCache[tuple[str, FileStamp], str] = BoundedCache(maxsize=256)


@dataclass(frozen=True, slots=True)
class ClipFile:
    """The file a b-roll overlay plays, for a screen that shows it."""

    quick_fp: str
    width: int
    height: int
    duration_sec: float


def _file_quick_fp(path: Path) -> str:
    key = (str(path), file_stamp(path))
    digest = _QUICK_FP.get(key)
    if digest is None:
        digest = compute_quick_fp(path).digest
        _QUICK_FP.put(key, digest)
    return digest


def _uses(project: EpisodeProject) -> Mapping[str, list[Overlay]]:
    """The b-roll overlays of each media source, in show order."""
    uses: dict[str, list[Overlay]] = {}
    for overlay in sorted(project.timeline.program.overlays, key=lambda ov: (ov.start, ov.id)):
        if overlay.kind == "broll":
            uses.setdefault(overlay.ref, []).append(overlay)
    return uses


def project_clip_quick_fps(project: EpisodeProject, workspace: Path) -> tuple[str, ...]:
    """The files that b-roll shows and that are here."""
    return tuple(clip.quick_fp for _ref, clip, _overlays in _clips(project, workspace))


def _clips(
    project: EpisodeProject, workspace: Path
) -> Iterator[tuple[str, CameraVideoSource, list[Overlay]]]:
    """Each b-roll source that is here and can be read, and where the show uses it."""
    for ref, overlays in _uses(project).items():
        source = project.source_by_id(ref)
        if source is None or source.video is None:
            continue
        spans = tuple((ov.source_start, ov.source_start + ov.end - ov.start) for ov in overlays)
        try:
            path = _resolve_contained_path(workspace, source.path, label="b-roll")
            fp = _file_quick_fp(path)
            yield ref, video_source(source, path, fp, spans), overlays
        except (CodedValueError, OSError):
            continue


def project_clip_files(project: EpisodeProject, workspace: Path) -> Mapping[str, ClipFile]:
    """By media source id, the file each b-roll plays. One that is missing is left out."""
    files = {}
    for ref, clip, _overlays in _clips(project, workspace):
        source = project.source_by_id(ref)
        if source is None or source.video is None:
            continue
        video = source.video
        width, height = effective_display_dimensions(video.width, video.height, video.rotation)
        files[ref] = ClipFile(clip.quick_fp, width, height, clip.duration_sec)
    return files


def project_preview_sources(project: EpisodeProject, workspace: Path) -> list[CameraVideoSource]:
    """Every file previews are built from: the cameras', then b-roll."""
    cameras = project_camera_sources(project, workspace)
    ours = {source.quick_fp for source in cameras}
    clips: dict[str, CameraVideoSource] = {}
    for _ref, clip, _overlays in _clips(project, workspace):
        if clip.quick_fp in ours:
            continue
        # The same file can be in the project more than once.
        last = clips.get(clip.quick_fp)
        spans = (*(last.only_spans or ()), *(clip.only_spans or ())) if last else clip.only_spans
        clips[clip.quick_fp] = replace(clip, only_spans=spans)
    return [*cameras, *clips.values()]


def project_preview_quick_fps(project: EpisodeProject, workspace: Path) -> tuple[str, ...]:
    """The files whose previews the show needs."""
    clips = project_clip_quick_fps(project, workspace)
    return tuple(dict.fromkeys((*project_camera_quick_fps(project), *clips)))


def resolve_preview_source(
    project: EpisodeProject, workspace: Path, quick_fp: str
) -> CameraVideoSource:
    """The camera or b-roll file *quick_fp*, refused like an unknown camera file."""
    try:
        return resolve_project_camera_source(project, workspace, quick_fp)
    except CodedValueError as exc:
        if exc.code != "camera_media_missing":
            raise
        for _ref, clip, _overlays in _clips(project, workspace):
            if clip.quick_fp == quick_fp:
                return clip
        raise


def preview_file_seconds(
    project: EpisodeProject, workspace: Path, show_sec: float
) -> Mapping[str, float]:
    """By ``quick_fp``, the second to build outward from: what shows at *show_sec* or next."""
    uses: dict[str, list[Overlay]] = {}
    for _ref, clip, overlays in _clips(project, workspace):
        uses.setdefault(clip.quick_fp, []).extend(overlays)
    seconds = {}
    for fp, overlays in uses.items():
        overlays.sort(key=lambda ov: (ov.start, ov.id))
        use = next((ov for ov in overlays if ov.end > show_sec), None)
        seconds[fp] = (
            use.source_start + max(0.0, show_sec - use.start)
            if use is not None
            else overlays[0].source_start
        )
    return {**seconds, **dict(camera_file_seconds(project, show_sec))}


__all__ = [
    "ClipFile",
    "preview_file_seconds",
    "project_clip_files",
    "project_clip_quick_fps",
    "project_preview_quick_fps",
    "project_preview_sources",
    "resolve_preview_source",
]
