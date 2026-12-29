"""Previews of the files that b-roll shows, so that it plays in the app's picture (#6045).

A b-roll file gets the same playback files as a camera's, only for the parts that the show
uses and without a filmstrip. Its ``quick_fp`` is read from the file, since the project keeps none.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from podcast_mcp.engines.video_preview_room import PreviewPlace
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.video import Overlay
from podcast_mcp.services.media._video_export_paths import _resolve_contained_path
from podcast_mcp.services.media._video_file_check import file_quick_fp
from podcast_mcp.services.media._video_proxies_build import CameraVideoSource, video_source
from podcast_mcp.services.media.camera_timeline import (
    CameraTimeline,
    camera_places_from_timelines,
    camera_timelines,
)
from podcast_mcp.services.media.video_project_cameras import (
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


@dataclass(frozen=True, slots=True)
class BrollPreviewEntry:
    """Sorted b-roll timeline uses for one ``quick_fp`` without retaining ``EpisodeProject``."""

    quick_fp: str
    spans: tuple[tuple[float, float, float], ...]
    max_end: float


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


def clip_files_here(
    project: EpisodeProject, workspace: Path
) -> tuple[frozenset[str], frozenset[str]]:
    """The files that b-roll shows and that are here, and the ids of the sources that aren't."""
    here = {ref: clip.quick_fp for ref, clip, _overlays in _clips(project, workspace)}
    used = {ref for ref in _uses(project) if (source := project.source_by_id(ref)) and source.video}
    return frozenset(here.values()), frozenset(used - here.keys())


def broll_watch_paths(project: EpisodeProject, workspace: Path) -> tuple[Path, ...]:
    """Contained b-roll media file paths referenced by *project* for stat invalidation."""
    paths: list[Path] = []
    seen: set[Path] = set()
    for ref in _uses(project):
        source = project.source_by_id(ref)
        if source is None or source.video is None:
            continue
        try:
            resolved = _resolve_contained_path(workspace, source.path, label="b-roll")
        except (CodedValueError, OSError):
            continue
        if resolved not in seen:
            seen.add(resolved)
            paths.append(resolved)
    return tuple(paths)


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


def collect_preview_inputs(
    project: EpisodeProject, workspace: Path
) -> tuple[tuple[CameraVideoSource, ...], tuple[BrollPreviewEntry, ...], tuple[Path, ...]]:
    """Build preview sources, compact b-roll place spans, and b-roll watch paths in one pass."""
    cameras = project_camera_sources(project, workspace)
    ours = {source.quick_fp for source in cameras}
    clips: dict[str, CameraVideoSource] = {}
    uses_by_fp: dict[str, list[Overlay]] = {}
    for _ref, clip, overlays in _clips(project, workspace):
        uses_by_fp.setdefault(clip.quick_fp, []).extend(overlays)
        if clip.quick_fp in ours:
            continue
        # The same file can be in the project more than once.
        last = clips.get(clip.quick_fp)
        spans = (*(last.only_spans or ()), *(clip.only_spans or ())) if last else clip.only_spans
        clips[clip.quick_fp] = replace(clip, only_spans=spans)
    entries = tuple(
        BrollPreviewEntry(
            quick_fp=fp,
            spans=tuple(
                (ov.start, ov.end, ov.source_start)
                for ov in sorted(overlays, key=lambda item: (item.start, item.id))
            ),
            max_end=max(ov.end for ov in overlays),
        )
        for fp, overlays in uses_by_fp.items()
    )
    return (*cameras, *clips.values()), entries, broll_watch_paths(project, workspace)


def project_preview_sources(project: EpisodeProject, workspace: Path) -> list[CameraVideoSource]:
    """Every file previews are built from: the cameras', then b-roll."""
    sources, _entries, _watch = collect_preview_inputs(project, workspace)
    return list(sources)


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


def places_from_preview_inputs(
    broll_entries: Sequence[BrollPreviewEntry],
    timelines: Sequence[CameraTimeline],
    show_sec: float,
) -> Mapping[str, PreviewPlace]:
    """Compute closest ``PreviewPlace`` per ``quick_fp`` from precomputed preview indices."""
    places: dict[str, PreviewPlace] = {}
    for entry in broll_entries:
        use = next((span for span in entry.spans if span[1] > show_sec), None)
        if use is not None:
            start, _end, source_start = use
            into = max(0.0, show_sec - start)
            places[entry.quick_fp] = PreviewPlace(source_start + into, max(0.0, start - show_sec))
        else:
            places[entry.quick_fp] = PreviewPlace(entry.spans[0][2], show_sec - entry.max_end)
    return {**places, **camera_places_from_timelines(timelines, show_sec)}


def preview_places(
    project: EpisodeProject, workspace: Path, show_sec: float
) -> Mapping[str, PreviewPlace]:
    """By ``quick_fp``, where to build outward from: what shows at *show_sec* or next."""
    _sources, broll_entries, _watch = collect_preview_inputs(project, workspace)
    return places_from_preview_inputs(broll_entries, camera_timelines(project), show_sec)


__all__ = [
    "ClipFile",
    "preview_places",
    "project_clip_files",
    "project_clip_quick_fps",
    "project_preview_quick_fps",
    "project_preview_sources",
    "resolve_preview_source",
]
