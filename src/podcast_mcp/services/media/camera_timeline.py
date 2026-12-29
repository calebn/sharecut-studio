"""Where the edited show reads each camera file, for the video monitor and its previews (#6035)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from podcast_mcp.edits.program_direct import duration_of
from podcast_mcp.engines.camera_frame import CameraSpan, camera_syncs
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.engines.video_preview_room import PreviewPlace
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.video import Camera
from podcast_mcp.services.media._video_export_paths import normalize_shot_cameras

# (show start, show end, index into ``files``, second in that file at the start, file seconds
# per show second). A held frame has rate 0. Stretches with no picture are left out.
FileSpan = tuple[float, float, int, float, float]
# (show start, show end, lead camera or None for no picture, the cameras tiled beside it).
PictureRow = tuple[float, float, str | None, tuple[str, ...]]
# (show start, show end, the camera to show for ones without a picture, None without any).
StandInRow = tuple[float, float, str | None]


@dataclass(frozen=True, slots=True)
class CameraTimeline:
    camera_id: str
    synced: bool
    files: tuple[str, ...]
    spans: tuple[FileSpan, ...]


@dataclass(frozen=True, slots=True)
class _File:
    media_id: str
    quick_fp: str
    start_pts_sec: float


def _files(project: EpisodeProject, camera: Camera) -> tuple[_File, ...]:
    files: list[_File] = []
    for media in camera.media:
        source = project.source_by_id(media.source_id)
        if source and source.video and source.storage and source.storage.quick_fp:
            files.append(_File(media.id, source.storage.quick_fp, source.video.start_pts_sec))
    return tuple(files)


def _show_end(project: EpisodeProject) -> float:
    """Where the show ends, also when no lane has clips yet."""
    return duration_of(project) or timeline_duration_sec(project)


def camera_timelines(project: EpisodeProject) -> tuple[CameraTimeline, ...]:
    """Every camera's file seconds across the whole show, after cuts, moves and sync."""
    timeline = SessionTimeline(project)
    end = _show_end(project)
    out = []
    for camera in project.timeline.cameras:
        files = _files(project, camera)
        order = {file.media_id: index for index, file in enumerate(files)}
        spans = tuple(
            (
                span.timeline_start,
                span.timeline_end,
                order[span.media_id],
                max(0.0, span.pts_start - files[order[span.media_id]].start_pts_sec),
                span.scale,
            )
            for span in timeline.camera_spans(camera, 0.0, end)
            if isinstance(span, CameraSpan) and span.media_id in order
        )
        synced = bool(camera_syncs(project, camera))
        out.append(CameraTimeline(camera.id, synced, tuple(f.quick_fp for f in files), spans))
    return tuple(out)


def picture_rows(project: EpisodeProject) -> tuple[PictureRow, ...]:
    """The cameras on screen across the whole show."""
    rows: list[PictureRow] = []
    timeline = SessionTimeline(project, frozen=True)
    for span in timeline.picture_spans(0.0, _show_end(project)):
        lead = span.camera_id
        also = normalize_shot_cameras(lead, span.also)[1:] if lead is not None else ()
        if rows and rows[-1][2:] == (lead, also):
            rows[-1] = (rows[-1][0], span.end, lead, also)
        else:
            rows.append((span.start, span.end, lead, also))
    return tuple(rows)


def stand_in_rows(project: EpisodeProject) -> tuple[StandInRow, ...]:
    """What a live switch to cameras without a picture shows, as its saved shot will.

    Only where some camera has none.
    """
    rows: list[StandInRow] = []
    timeline = SessionTimeline(project, frozen=True)
    for span in timeline.stand_in_spans(0.0, _show_end(project)):
        if rows and rows[-1][1:] == (span.start, span.camera_id):
            rows[-1] = (rows[-1][0], span.end, span.camera_id)
        else:
            rows.append((span.start, span.end, span.camera_id))
    return tuple(rows)


def camera_places_from_timelines(
    timelines: Sequence[CameraTimeline], show_sec: float
) -> Mapping[str, PreviewPlace]:
    """Compute closest ``PreviewPlace`` per ``quick_fp`` from precomputed camera timelines."""
    places: dict[str, PreviewPlace] = {}
    for camera in timelines:
        for start, end, index, at_start, rate in camera.spans:
            at = min(max(show_sec, start), end)
            away = abs(show_sec - at)
            fp = camera.files[index]
            if fp not in places or away < places[fp].away_sec:
                places[fp] = PreviewPlace(at_start + (at - start) * rate, away)
    return places


def camera_places(project: EpisodeProject, show_sec: float) -> Mapping[str, PreviewPlace]:
    """By ``quick_fp``, where each camera file stands when the show is at *show_sec*.

    For a file that the show reads elsewhere it is the moment closest to that. A file that the
    show never reads is left out.
    """
    return camera_places_from_timelines(camera_timelines(project), show_sec)
