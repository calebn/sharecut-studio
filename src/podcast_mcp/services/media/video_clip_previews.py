"""Previews of the files that b-roll shows, so that it plays in the app's picture (#6045).

A b-roll file gets the same playback files as a camera's, only for the parts that the show
uses and without a filmstrip. Its ``quick_fp`` is read from the file, since the project keeps none.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from podcast_mcp.engines.video_preview_room import PreviewPlace
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.video import Overlay
from podcast_mcp.services.media._video_export_paths import _resolve_contained_path
from podcast_mcp.services.media._video_file_check import file_quick_fp
from podcast_mcp.services.media._video_proxies_build import CameraVideoSource, video_source
from podcast_mcp.services.media.camera_timeline import camera_places
from podcast_mcp.services.media.video_proxies import (
    project_camera_quick_fps,
    project_camera_sources,
    project_has_cameras,
    resolve_project_camera_source,
)
from podcast_mcp.util.coded_error import CodedValueError


@dataclass(frozen=True, slots=True)
class ClipFile:
    """The file a b-roll overlay plays, for a screen that shows it."""

    quick_fp: str
    width: int
    height: int
    duration_sec: float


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
            fp = file_quick_fp(path)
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
        width, height = video.shown_size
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
    """The files whose previews the show needs; without a camera it has no picture at all."""
    if not project_has_cameras(project):
        return ()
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


def preview_places(
    project: EpisodeProject, workspace: Path, show_sec: float
) -> Mapping[str, PreviewPlace]:
    """By ``quick_fp``, where to build outward from: what shows at *show_sec* or next."""
    uses: dict[str, list[Overlay]] = {}
    for _ref, clip, overlays in _clips(project, workspace):
        uses.setdefault(clip.quick_fp, []).extend(overlays)
    places = {}
    for fp, overlays in uses.items():
        overlays.sort(key=lambda ov: (ov.start, ov.id))
        use = next((ov for ov in overlays if ov.end > show_sec), None)
        if use is not None:
            into = max(0.0, show_sec - use.start)
            places[fp] = PreviewPlace(use.source_start + into, max(0.0, use.start - show_sec))
        else:
            past = show_sec - max(ov.end for ov in overlays)
            places[fp] = PreviewPlace(overlays[0].source_start, past)
    return {**places, **camera_places(project, show_sec)}


__all__ = [
    "ClipFile",
    "preview_places",
    "project_clip_files",
    "project_clip_quick_fps",
    "project_preview_quick_fps",
    "project_preview_sources",
    "resolve_preview_source",
]
