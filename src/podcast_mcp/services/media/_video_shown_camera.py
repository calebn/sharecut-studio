"""Which camera the edit shows over a stretch of the program (#6038)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from podcast_mcp.engines.camera_frame import CameraSpan
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject, Shot
from podcast_mcp.services.media._video_export_paths import camera_source_path
from podcast_mcp.util.coded_error import CodedValueError

WINDOW_EPS = 1e-9
Window = tuple[str, str | None, float, float]  # camera, fallback source, start, end


def fill_shot_gaps(
    ordered_windows: Sequence[Window],
    w_start: float,
    w_end: float,
    fallback_cam: tuple[str, str | None],
) -> list[Window]:
    fb_cam_id, fb_sid = fallback_cam
    out: list[Window] = []
    cursor = w_start
    for cam_id, sid, raw_s0, raw_s1 in ordered_windows:
        if raw_s1 <= cursor + WINDOW_EPS or raw_s0 >= w_end - WINDOW_EPS:
            continue
        s0 = max(cursor, raw_s0)
        s1 = min(w_end, raw_s1)
        if s0 > cursor + WINDOW_EPS:
            out.append((fb_cam_id, fb_sid, cursor, s0))
        if s1 > s0 + WINDOW_EPS:
            out.append((cam_id, sid, s0, s1))
            cursor = s1
    if cursor < w_end - WINDOW_EPS or not out:
        out.append((fb_cam_id, fb_sid, cursor, w_end))
    return out


def picture_windows(
    timeline: SessionTimeline, planned: Sequence[Window], start: float, end: float
) -> list[Window]:
    """The camera the edit shows over time, as the preview picks it.

    A shot whose camera has no picture for a while shows another angle. Where no camera has one,
    the *planned* windows stay, so the slice says why it is black.
    """
    out: list[Window] = []
    for shown in timeline.picture_spans(start, end):
        for cam_id, sid, s0, s1 in planned:
            a, b = max(s0, shown.start), min(s1, shown.end)
            if b > a + WINDOW_EPS:
                cam = shown.camera_id
                out.append((cam_id, sid, a, b) if cam is None else (cam, None, a, b))
    return out or list(planned)


def active_shot(project: EpisodeProject, cam_id: str, w0: float, w1: float) -> Shot | None:
    for sh in sorted(project.timeline.program.shots, key=lambda s: (s.start, s.end, s.id)):
        if sh.cam == cam_id and sh.start < w1 - WINDOW_EPS and sh.end > w0 + WINDOW_EPS:
            return sh
    return None


def shown_windows(project: EpisodeProject, timeline: SessionTimeline, end: float) -> list[Window]:
    """The camera shown from the start to *end*, cut at every shot. Needs at least one camera."""
    shots = sorted(project.timeline.program.shots, key=lambda s: (s.start, s.end, s.id))
    planned = fill_shot_gaps(
        [(shot.cam, None, shot.start, shot.end) for shot in shots],
        0.0,
        max(end, *(shot.end for shot in shots)) if shots else end,
        (project.timeline.cameras[0].id, None),
    )
    return picture_windows(timeline, planned, planned[0][2], planned[-1][3])


@dataclass(frozen=True)
class CameraFiles:
    """The camera files of an episode, by source id."""

    found: dict[str, Path] = field(default_factory=dict)
    missing: dict[str, CodedValueError] = field(default_factory=dict)  # only those shown


def _shown_sources(project: EpisodeProject, start: float, end: float) -> set[str]:
    timeline = SessionTimeline(project, frozen=True)
    cameras = {camera.id: camera for camera in project.timeline.cameras}
    media = {row.id: row.source_id for camera in cameras.values() for row in camera.media}
    return {
        media[span.media_id]
        for shown in timeline.picture_spans(start, end)
        for camera_id in (shown.camera_id, *shown.also)
        if camera_id in cameras
        for span in timeline.camera_spans(cameras[camera_id], shown.start, shown.end)
        if isinstance(span, CameraSpan)
    }


def find_camera_files(
    project: EpisodeProject, ws_root: Path, start: float, end: float
) -> CameraFiles:
    """Every camera file that is there, and why one that *start* to *end* shows is not.

    A camera on a disk that is not connected only matters where the show has its picture.
    """
    files = CameraFiles()
    shown = _shown_sources(project, start, end)
    for camera in project.timeline.cameras:
        for source_id in dict.fromkeys(row.source_id for row in camera.media):
            source = project.source_by_id(source_id)
            try:
                if source is None:
                    raise CodedValueError(
                        f"Camera source {source_id!r} is missing.", code="missing_media"
                    )
                files.found[source_id] = camera_source_path(ws_root, source, camera.id)
            except CodedValueError as exc:
                if source_id in shown:
                    files.missing[source_id] = exc
    return files
