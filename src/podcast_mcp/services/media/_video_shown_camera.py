"""Which camera the edit shows over a stretch of the program (#6038)."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from podcast_mcp.engines.camera_frame import CameraSpan, HoleSpan, camera_syncs
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject, Shot
from podcast_mcp.models.video import Aspect, Camera, CameraMedia, FrameBox, camera_name
from podcast_mcp.services.media._video_export_paths import (
    _episode_duration_sec,
    camera_source_path,
    normalize_shot_cameras,
)
from podcast_mcp.services.media.camera_sync import camera_file_name
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.workspace_paths import resolve_under_workspace

WINDOW_EPS = 1e-9
_SEEN_SEC = 0.05  # a clip that only grazes a shot does not show it
PlannedWindow = tuple[str, str | None, float, float]  # camera, fallback source, start, end
Window = tuple[tuple[str, ...], str | None, float, float]  # the same for all cameras on screen


def fill_shot_gaps(
    ordered_windows: Sequence[PlannedWindow],
    w_start: float,
    w_end: float,
    fallback_cam: tuple[str, str | None],
) -> list[PlannedWindow]:
    fb_cam_id, fb_sid = fallback_cam
    out: list[PlannedWindow] = []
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
    timeline: SessionTimeline, planned: Sequence[PlannedWindow], start: float, end: float
) -> list[Window]:
    """The cameras the edit shows over time, as the preview picks them.

    Where no camera has a picture, the *planned* one stays, so the slice says why it is black.
    """
    out: list[Window] = []
    for shown in timeline.picture_spans(start, end):
        lead = shown.camera_id
        cameras = None if lead is None else normalize_shot_cameras(lead, shown.also)
        for cam_id, sid, s0, s1 in planned:
            a, b = max(s0, shown.start), min(s1, shown.end)
            if b > a + WINDOW_EPS:
                out.append(((cam_id,), sid, a, b) if cameras is None else (cameras, None, a, b))
    return out or [((cam_id,), sid, a, b) for cam_id, sid, a, b in planned]


def active_shot(project: EpisodeProject, w0: float, w1: float) -> Shot | None:
    there = (
        shot
        for shot in project.timeline.program.shots
        if shot.start < w1 - WINDOW_EPS and shot.end > w0 + WINDOW_EPS
    )
    return min(there, key=lambda s: (s.start, s.end, s.id), default=None)


def shot_framing(shot: Shot | None, cam_id: str) -> Mapping[Aspect, FrameBox] | None:
    """The crops of *shot*, which are for its own camera and no other."""
    return shot.framing if shot is not None and shot.cam == cam_id else None


def shown_windows(project: EpisodeProject, timeline: SessionTimeline, end: float) -> list[Window]:
    """The cameras shown from the start to *end*, cut at every shot. Needs at least one camera."""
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
    #: The camera's name, for each file that the show needs and that isn't there.
    missing: dict[str, str] = field(default_factory=dict)
    #: The same for each one that is only in the bucket. It is in ``found`` too: an export fetches
    #: it before it starts.
    in_bucket: dict[str, str] = field(default_factory=dict)

    @property
    def refusal(self) -> str | None:
        """What to tell someone whose export can't start, or ``None`` when it can."""
        if self.missing:
            return (
                f"Files of {listed(self.missing.values())} are missing, offline or changed since "
                "the import. Find them again in Cameras."
            )
        return None if self.found else "No camera has a file. Import one in Cameras."

    @property
    def not_fetched(self) -> str | None:
        """What to tell someone whose render would read a file that was freed."""
        if not self.in_bucket:
            return None
        return (
            f"Files of {listed(self.in_bucket.values())} are only in your bucket. Export again to "
            "fetch them. If that fails, check the bucket in Storage."
        )


def listed(labels: Iterable[str]) -> str:
    names = tuple(dict.fromkeys(labels))
    return " and ".join(filter(None, (", ".join(names[:-1]), *names[-1:])))


def _name_to_sync(project: EpisodeProject, camera: Camera) -> str:
    """The camera's name, with its files that need a sync when the others don't."""
    name = camera_name(camera, project.timeline.cameras)
    files = unsynced_files(project, camera)
    if len(files) == len(camera.media):
        return name
    return f"{name} ({', '.join(camera_file_name(camera, media) for media in files)})"


def unsynced_files(project: EpisodeProject, camera: Camera) -> list[CameraMedia]:
    """The camera's files that can't show a picture, since nothing says where they belong."""
    in_sync = camera_syncs(project, camera)
    return [media for media in camera.media if media.id not in in_sync]


def _lacks_picture(
    project: EpisodeProject, timeline: SessionTimeline, camera: Camera, start: float, end: float
) -> bool:
    """Whether *camera* has no picture of its own for a shot somewhere from *start* to *end*."""
    shots = [
        (shot.start, shot.end)
        for shot in project.timeline.program.shots
        if camera.id in (shot.cam, *shot.also)
    ]
    if not project.timeline.program.shots and camera is project.timeline.cameras[0]:
        shots = [
            (0.0, _episode_duration_sec(project))
        ]  # without a cut the first camera is the show
    return any(
        isinstance(span, HoleSpan) and span.hole.reason in ("unsynced", "outside_media")
        for lo, hi in shots
        if min(hi, end) - max(lo, start) > _SEEN_SEC
        for span in timeline.camera_spans(camera, max(lo, start), min(hi, end))
    )


def _to_sync(project: EpisodeProject) -> list[Camera]:
    """The cameras chosen for the show that have no file, or one without a sync."""
    shots = project.timeline.program.shots
    chosen = {camera_id for shot in shots for camera_id in (shot.cam, *shot.also)}
    return [
        camera
        for camera in project.timeline.cameras
        if (camera.id in chosen or (camera.media and not shots))
        and (not camera.media or unsynced_files(project, camera))
    ]


def unsynced_cameras(project: EpisodeProject) -> list[Camera]:
    """The cameras of the show that need a sync or a file before it can be exported.

    A camera with files in sync needs the others only where its shots have no picture, so a
    test recording among its files is no obstacle.
    """
    timeline = SessionTimeline(project, frozen=True)
    return [
        camera
        for camera in _to_sync(project)
        if len(unsynced_files(project, camera)) == len(camera.media)
        or _lacks_picture(project, timeline, camera, 0.0, math.inf)
    ]


def unsynced_cameras_in(project: EpisodeProject, start: float, end: float) -> list[Camera]:
    """The cameras without a sync or a file whose own picture *start* to *end* lacks for it.

    Another angle would stand in for such a camera, and a clip would show it without a word.
    """
    timeline = SessionTimeline(project, frozen=True)
    return [
        camera
        for camera in _to_sync(project)
        if _lacks_picture(project, timeline, camera, start, end)
    ]


def sync_refusal(project: EpisodeProject, cameras: Sequence[Camera]) -> str | None:
    """Why an export can't start with these ``unsynced_cameras``, or ``None`` without any."""
    empty = [
        camera_name(camera, project.timeline.cameras) for camera in cameras if not camera.media
    ]
    if empty:
        return f"{listed(empty)} has no video. Choose another camera for those shots."
    to_sync = [_name_to_sync(project, camera) for camera in cameras]
    return f"First sync {listed(to_sync)} in Cameras." if to_sync else None


def _shown_sources(project: EpisodeProject, start: float, end: float) -> Mapping[str, str]:
    """The files on screen from *start* to *end*, each with the name of a camera it is seen in."""
    timeline = SessionTimeline(project, frozen=True)
    cameras = {camera.id: camera for camera in project.timeline.cameras}
    media = {row.id: row.source_id for camera in cameras.values() for row in camera.media}
    return {
        media[span.media_id]: camera_name(cameras[camera_id], project.timeline.cameras)
        for shown in timeline.picture_spans(start, end)
        for camera_id in (shown.camera_id, *shown.also)
        if camera_id in cameras
        for span in timeline.camera_spans(cameras[camera_id], shown.start, shown.end)
        if isinstance(span, CameraSpan)
    }


def program_picture_paths(project: EpisodeProject) -> set[str]:
    """The files, by stored path, that an export of the whole episode reads.

    A camera that runs on after the end is not read there, but every overlay is.
    """
    overlays = {overlay.ref for overlay in project.timeline.program.overlays}
    return shown_picture_paths(project, 0.0, _episode_duration_sec(project)) | {
        source.path for source in project.sources if source.id in overlays
    }


def shown_picture_paths(project: EpisodeProject, start: float, end: float) -> set[str]:
    """The files, by stored path, that a picture of *start* to *end* is made from."""
    overlays = project.timeline.program.overlays
    ids = {*_shown_sources(project, start, end)} | {
        overlay.ref for overlay in overlays if overlay.start < end and overlay.end > start
    }
    return {source.path for source in project.sources if source.id in ids}


def not_fetched_text(
    project: EpisodeProject, spans: Iterable[tuple[float, float]], why: Mapping[str, str]
) -> str:
    """One sentence for each cause in *why*, by stored path, with the pictures of *spans* it kept
    in the bucket. Empty when *why* has none of them."""
    names: dict[str, list[str]] = {}
    for start, end in spans:
        shown = _shown_sources(project, start, end)
        paths = why.keys() & shown_picture_paths(project, start, end)
        for source in project.sources:
            if source.path in paths:
                name = shown.get(source.id) or source.label or Path(source.path).name
                names.setdefault(why[source.path], []).append(name)
    return " ".join(
        f"{listed(kept)} couldn't be fetched from your bucket: {cause}."
        for cause, kept in names.items()
    )


def find_camera_files(
    project: EpisodeProject, ws_root: Path, start: float, end: float
) -> CameraFiles:
    """The camera files that are there, and those that *start* to *end* shows but are not.

    A camera on a disk that is not connected only matters where the show has its picture.
    """
    files = CameraFiles()
    away: dict[str, str] = {}
    shown = _shown_sources(project, start, end)
    for camera in project.timeline.cameras:
        for source_id in dict.fromkeys(row.source_id for row in camera.media):
            source = project.source_by_id(source_id)
            if source is None:
                continue  # such a file never gives a picture
            try:
                files.found[source_id] = camera_source_path(ws_root, source, camera.id)
            except CodedValueError as exc:
                if exc.code == "source_released":
                    files.found[source_id] = resolve_under_workspace(project, source.path)
                    if source_id in shown:
                        files.in_bucket[source_id] = shown[source_id]
                elif source_id in shown:
                    files.missing[source_id] = shown[source_id]
                else:
                    away[source_id] = camera_name(camera, project.timeline.cameras)
    if not files.found and not files.missing:
        files.missing.update(away)
    return files
