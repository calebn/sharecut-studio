"""How an export's frame rate fits the cameras (VID-10, #6037)."""

from __future__ import annotations

from collections import defaultdict

from podcast_mcp.engines.video_export_presets import FrameRate, parse_frame_rate
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.video import VideoStreamInfo

_SNAP = 0.005  # a phone's average rate drifts a little, such as 29.98 for 29.97
_VFR_SNAP = 0.1  # a webcam that drops frames averages this much under the rate it aims for
_COMMON_RATES = (23.976, 24, 25, 29.97, 30, 50, 59.94, 60)


def camera_frame_rate(project: EpisodeProject) -> FrameRate | None:
    """The rate most of the camera footage runs at, or None when that cannot be told."""
    seconds: defaultdict[FrameRate | None, float] = defaultdict(float)
    for camera in project.timeline.cameras:
        for media in camera.media:
            source = project.source_by_id(media.source_id)
            video = source.video if source is not None else None
            if video is not None:
                seconds[footage_frame_rate(video)] += video.duration_sec
    return max(seconds, key=lambda rate: (seconds[rate], rate.fps if rate else 0.0), default=None)


def frame_rate_warning(camera: FrameRate | None, export: FrameRate) -> str | None:
    """Say when motion will not look even: the export repeats or drops some camera frames.

    Showing every frame the same number of times, or every second one, is even, and so is a
    difference of a frame every half a minute, as between 29.97 and 30.
    """
    if camera is None:
        return None
    faster, slower = max(camera.fps, export.fps), min(camera.fps, export.fps)
    times = faster / slower
    if abs(times - round(times)) <= _SNAP * times:
        return None
    what = "repeats" if export.fps > camera.fps else "skips"
    return (
        f"Most of the footage runs at {camera.fps:.5g} fps and this export at {export.fps:.5g}, so it "
        f"{what} some frames and movement can look uneven."
    )


def footage_frame_rate(video: VideoStreamInfo) -> FrameRate | None:
    """The usual rate a file was made at, a constant one's own, or None for an unclear one."""
    rate = FrameRate(video.fps_num, video.fps_den)
    nearest = min(_COMMON_RATES, key=lambda common: abs(common - rate.fps))
    if abs(nearest - rate.fps) <= _SNAP * nearest:
        return parse_frame_rate(nearest)
    if not video.vfr:
        return rate
    # Dropped frames only ever lower the average, so it is the next usual rate up.
    above = next((common for common in _COMMON_RATES if common > rate.fps), None)
    near = above is not None and above - rate.fps <= _VFR_SNAP * above
    return parse_frame_rate(above) if above is not None and near else None
