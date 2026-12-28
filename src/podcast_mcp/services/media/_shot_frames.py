"""The faces in hundreds of shots, for an auto-frame of all of them (#6037).

Starting FFmpeg for each frame takes most of the time: five exact frames for each of 600 shots is a
quarter of an hour. So shots that are near each other in a file share one read of its keyframes, and
only a shot that has too few of them gets exact ones.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from podcast_mcp.engines.camera_frame import CameraSpan
from podcast_mcp.engines.ffmpeg.video_sample_args import build_keyframe_read
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_reframe import SampledFrameDetections
from podcast_mcp.models.video import Camera, Shot
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_export_paths import camera_source_path
from podcast_mcp.services.media._video_reframe_sample import (
    FaceDetector,
    bounded_sample_dimensions,
    sample_ffmpeg_bgr_frames,
    sample_timestamps,
)
from podcast_mcp.util import process
from podcast_mcp.util.binaries import resolve_ffmpeg
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.parallel import map_in_order, spare_core_workers

logger = logging.getLogger(__name__)

#: So many frames say enough about a shot, and with fewer than ``_FEWEST`` one odd frame decides.
_MOST, _FEWEST, _EXACT = 5, 2, 3
#: Shots this near each other in a file are read in one go, up to a stretch this long.
_NEAR_SEC = 10.0
_STRETCH_SEC = 60.0
#: More than this and a file is taken to have nothing but keyframes (ProRes): no shared reads there.
_MOST_KEYFRAMES_PER_SEC = 4
_READ_TIMEOUT_SEC = 120.0
_WORKER_BYTES = 400 * 1024 * 1024

Frame = tuple[float, np.ndarray]


@dataclass(frozen=True)
class ShotPart:
    """What a shot shows of one file, in seconds from the start of the file."""

    shot_id: str
    start: float
    end: float


@dataclass(frozen=True)
class Stretch:
    """Parts of a file that are read together."""

    path: Path
    size: tuple[int, int]
    parts: tuple[ShotPart, ...]


@dataclass(frozen=True)
class ShotFaces:
    """What was seen of a shot in one stretch: no frames when the file can't be read."""

    shot_id: str
    frames: tuple[SampledFrameDetections, ...]


@dataclass(frozen=True)
class ReadingPlan:
    stretches: tuple[Stretch, ...]
    #: The shots whose camera file is missing.
    missing: frozenset[str]


@dataclass
class _Files:
    """The files of the show's cameras, each looked up once."""

    ws: ProjectWorkspace
    known: dict[str, tuple[Path, tuple[int, int], float] | None] = field(default_factory=dict)

    def of(self, camera: Camera, media_id: str) -> tuple[Path, tuple[int, int], float] | None:
        """The file, its size to read at, and the time its clock starts at."""
        media = next(m for m in camera.media if m.id == media_id)
        if media.source_id not in self.known:
            self.known[media.source_id] = self._look_up(camera, media.source_id)
        return self.known[media.source_id]

    def _look_up(
        self, camera: Camera, source_id: str
    ) -> tuple[Path, tuple[int, int], float] | None:
        source = self.ws.project.source_by_id(source_id)
        if source is None or source.video is None:
            return None
        try:
            path = camera_source_path(self.ws.path.parent, source, camera.id)
        except CodedValueError as exc:
            if exc.code == "source_released":
                raise
            logger.debug("Auto-frame skips a file of camera %s (%s)", camera.id, exc.code)
            return None
        size = bounded_sample_dimensions(*source.video.shown_size)
        return path, size, source.video.start_pts_sec


def plan_reading(ws: ProjectWorkspace, shots: Sequence[Shot]) -> ReadingPlan:
    """What to read for *shots*. One whose camera has no picture there is in no stretch."""
    timeline = SessionTimeline(ws.project, frozen=True)
    cameras = {camera.id: camera for camera in ws.project.timeline.cameras}
    files = _Files(ws)
    by_file: dict[tuple[Path, tuple[int, int]], list[ShotPart]] = {}
    missing: set[str] = set()
    for shot in shots:
        camera = cameras[shot.cam]
        for span in timeline.camera_spans(camera, shot.start, shot.end):
            if not isinstance(span, CameraSpan) or span.how == "hold":
                continue
            if (file := files.of(camera, span.media_id)) is None:
                missing.add(shot.id)
                continue
            path, size, clock = file
            first, last = span.pts_at(span.timeline_start), span.pts_at(span.timeline_end)
            part = ShotPart(shot.id, max(0.0, first - clock), last - clock)
            if part.end > part.start:
                by_file.setdefault((path, size), []).append(part)
    stretches = tuple(
        Stretch(path, size, parts)
        for (path, size), found in by_file.items()
        for parts in _together(sorted(found, key=lambda p: (p.start, p.end)))
    )
    seen = {part.shot_id for stretch in stretches for part in stretch.parts}
    return ReadingPlan(stretches, frozenset(missing - seen))


def _together(parts: Iterable[ShotPart]) -> Iterator[tuple[ShotPart, ...]]:
    held: list[ShotPart] = []
    for part in parts:
        if held and (
            part.start - max(p.end for p in held) > _NEAR_SEC
            or part.end - held[0].start > _STRETCH_SEC
        ):
            yield tuple(held)
            held = []
        held.append(part)
    if held:
        yield tuple(held)


def _keyframes(stretch: Stretch, all_keyframes: set[Path]) -> list[Frame]:
    """The keyframes of a stretch, or none when it can't be read or the file has nothing else.

    Such a file goes into *all_keyframes*, so that only its first read is for nothing.
    """
    start, end = stretch.parts[0].start, max(part.end for part in stretch.parts)
    if stretch.path in all_keyframes:
        return []
    if end - start > _STRETCH_SEC:
        return []  # one long shot: a few exact frames of it say as much
    width, height = stretch.size
    most = _MOST_KEYFRAMES_PER_SEC * math.ceil(end - start + 2)
    read = build_keyframe_read(
        stretch.path, start, end, stretch.size, most=most, ffmpeg_bin=resolve_ffmpeg()
    )
    try:
        done = process.run(read.argv, capture_output=True, check=True, timeout=_READ_TIMEOUT_SEC)
    except (process.CalledProcessError, process.TimeoutExpired, OSError) as exc:
        logger.debug("Reading keyframes failed (%s)", type(exc).__name__)
        return []
    if len(done.stdout) >= most * width * height * 3:
        # It stopped early, so the last shot would be judged by its first second. Seeking is quick.
        all_keyframes.add(stretch.path)
        return []
    times = read.times(done.stderr)
    if len(done.stdout) != len(times) * width * height * 3:
        return []
    pictures = np.frombuffer(done.stdout, dtype=np.uint8).reshape((-1, height, width, 3))
    return list(zip(times, pictures, strict=True))


def _spread(frames: Sequence[Frame], count: int) -> Sequence[Frame]:
    if len(frames) <= count:
        return frames
    return [frames[round(n * (len(frames) - 1) / (count - 1))] for n in range(count)]


def _exact(stretch: Stretch, parts: Sequence[ShotPart]) -> Sequence[Frame]:
    """A few frames spread over the *parts* of one shot."""
    length = sum(part.end - part.start for part in parts)
    times = []
    for at in sample_timestamps(length, _MOST if length > _STRETCH_SEC else _EXACT):
        for part in parts:
            if at <= part.end - part.start or part is parts[-1]:
                times.append(part.start + at)
                break
            at -= part.end - part.start
    return sample_ffmpeg_bgr_frames(stretch.path, times, stretch.size)


def _look(
    stretch: Stretch,
    detect: FaceDetector,
    check: Callable[[], None],
    all_keyframes: set[Path],
) -> list[ShotFaces]:
    check()
    keyframes = _keyframes(stretch, all_keyframes)
    by_shot: dict[str, list[ShotPart]] = {}
    for part in stretch.parts:
        by_shot.setdefault(part.shot_id, []).append(part)
    seen: list[ShotFaces] = []
    readable = True
    for shot_id, parts in by_shot.items():
        check()
        frames = _spread(
            [f for f in keyframes if any(part.start <= f[0] < part.end for part in parts)], _MOST
        )
        if len(frames) < _FEWEST and readable:
            frames = [*frames, *_exact(stretch, parts)]
            # A file that gives neither won't for the next shot, and each try takes a while.
            readable = bool(frames or keyframes)
        found = tuple(
            SampledFrameDetections(time_sec=at, detections=tuple(detect(picture)))
            for at, picture in frames
        )
        seen.append(ShotFaces(shot_id, found))
    return seen


def look_at_shots(
    stretches: Sequence[Stretch],
    detect: FaceDetector,
    *,
    check: Callable[[], None],
    on_seen: Callable[[Sequence[ShotFaces]], None],
) -> None:
    """Find the faces in each stretch, a few at a time, and give them to *on_seen* in order.

    *check* raises once it is to stop. It runs before every shot, on any thread.
    """
    all_keyframes: set[Path] = set()
    map_in_order(
        stretches,
        lambda stretch: _look(stretch, detect, check, all_keyframes),
        max_workers=spare_core_workers(
            2, item_count=len(stretches), bytes_per_worker=_WORKER_BYTES
        ),
        on_result=on_seen,
    )
