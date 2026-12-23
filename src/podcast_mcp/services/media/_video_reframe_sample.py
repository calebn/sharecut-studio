"""Display-oriented FFmpeg frame sampling & local YuNet detection helper (VID-10)."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from podcast_mcp.engines.camera_frame import CameraSpan
from podcast_mcp.engines.media_seek import MediaSeek
from podcast_mcp.engines.models.registry import require_model
from podcast_mcp.engines.models.video_faces import VIDEO_FACES_ASSET, yunet_path
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.engines.video_face_yunet import (
    YUNET_INPUT_SIZE,
    FaceDetection,
    YuNetSession,
)
from podcast_mcp.engines.video_probe_parser import effective_display_dimensions
from podcast_mcp.engines.video_reframe import SampledFrameDetections
from podcast_mcp.models.video import Camera, Shot
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_export_paths import camera_source_path
from podcast_mcp.util import process
from podcast_mcp.util.binaries import FFmpegPairResolutionError, resolve_ffmpeg
from podcast_mcp.util.coded_error import CodedValueError

logger = logging.getLogger(__name__)

_SHOT_SAMPLES = 5
_CAMERA_SAMPLES = 9
_MAX_SAMPLE_COUNT = 20
_MAX_SAMPLE_DIM = YUNET_INPUT_SIZE
_FFMPEG_FRAME_TIMEOUT_SEC = 15.0

FrameSampler = Callable[
    [Path, tuple[float, ...], tuple[int, int]], Sequence[tuple[float, np.ndarray]]
]
FaceDetector = Callable[[np.ndarray], Sequence[FaceDetection]]


def sample_timestamps(duration_sec: float, sample_count: int) -> tuple[float, ...]:
    """Return bounded, evenly spaced timestamps across ``[0.1 * dur, 0.9 * dur]``."""
    if isinstance(sample_count, bool) or not isinstance(sample_count, int):
        raise CodedValueError("sample_count must be an int.", code="invalid_arguments")
    count = max(1, min(_MAX_SAMPLE_COUNT, sample_count))
    if not math.isfinite(duration_sec) or duration_sec <= 0.0:
        return (0.0,)
    if count == 1:
        return (round(0.5 * duration_sec, 3),)
    return tuple(round(duration_sec * (0.1 + 0.8 * idx / (count - 1)), 3) for idx in range(count))


def bounded_sample_dimensions(
    disp_w: int, disp_h: int, max_dim: int = _MAX_SAMPLE_DIM
) -> tuple[int, int]:
    """Scale positive display dimensions to even integers with longest side ``<= max_dim``."""
    if disp_w <= 0 or disp_h <= 0:
        raise CodedValueError(
            f"display dimensions must be positive, got {disp_w}x{disp_h}",
            code="invalid_frame_dimensions",
        )
    long_side = max(disp_w, disp_h)
    if long_side <= max_dim:
        return max(2, disp_w - (disp_w % 2)), max(2, disp_h - (disp_h % 2))
    scale = max_dim / long_side
    sw = max(2, round(disp_w * scale) & ~1)
    sh = max(2, round(disp_h * scale) & ~1)
    return sw, sh


def sample_ffmpeg_bgr_frames(
    media_path: Path,
    timestamps: Sequence[float],
    sample_size: tuple[int, int],
    *,
    ffmpeg_bin: str | None = None,
    timeout_sec: float = _FFMPEG_FRAME_TIMEOUT_SEC,
) -> tuple[tuple[float, np.ndarray], ...]:
    """Extract display-oriented ``(H, W, 3)`` uint8 BGR frames via bounded FFmpeg calls."""
    sw, sh = sample_size
    if sw <= 0 or sh <= 0 or sw > _MAX_SAMPLE_DIM or sh > _MAX_SAMPLE_DIM:
        return ()
    bin_path = ffmpeg_bin if ffmpeg_bin is not None else resolve_ffmpeg()
    expected_bytes = sw * sh * 3
    extracted: list[tuple[float, np.ndarray]] = []
    for ts in timestamps:
        seek = MediaSeek.at(max(0.0, float(ts)), lead_sec=0.0)
        argv = (
            bin_path,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            *seek.input_args(),
            "-i",
            str(media_path),
            *seek.output_args(),
            "-frames:v",
            "1",
            "-vf",
            f"scale={sw}:{sh},setsar=1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "pipe:1",
        )
        try:
            proc = process.run(argv, capture_output=True, check=True, timeout=timeout_sec)
        except (process.CalledProcessError, process.TimeoutExpired, OSError) as exc:
            logger.debug("FFmpeg frame sample failed cleanly (%s)", type(exc).__name__)
            continue
        raw = proc.stdout if isinstance(proc.stdout, bytes | bytearray) else b""
        if len(raw) != expected_bytes:
            logger.debug(
                "FFmpeg frame byte mismatch: expected %d, got %d", expected_bytes, len(raw)
            )
            continue
        frame = np.frombuffer(raw, dtype=np.uint8).reshape((sh, sw, 3)).copy()
        extracted.append((float(ts), frame))
    return tuple(extracted)


@dataclass(frozen=True)
class _CameraFile:
    path: Path
    size: tuple[int, int]
    seconds: tuple[float, ...]


def _shown_spans(ws: ProjectWorkspace, camera: Camera, shot: Shot | None) -> list[CameraSpan]:
    """The parts of the camera's files that *shot* shows, or without one that the show does."""
    timeline = SessionTimeline(ws.project, frozen=True)
    shots = [shot] if shot else ws.project.timeline.program.shots
    whole = [(0.0, timeline_duration_sec(ws.project))]
    for ranges in ([(s.start, s.end) for s in shots if camera.id in (s.cam, *s.also)], whole):
        spans = [
            span
            for start, end in ranges
            for span in timeline.camera_spans(camera, start, end)
            if isinstance(span, CameraSpan) and span.how != "hold"
        ]
        if spans:
            return spans
    return []


def _camera_files(
    ws: ProjectWorkspace, camera: Camera, shot: Shot | None, count: int
) -> list[_CameraFile]:
    """The files of the camera to look at, each with its sampling times spread over the show."""
    spans = _shown_spans(ws, camera, shot)
    picked: dict[str, list[float]] = {}
    lengths = [span.timeline_end - span.timeline_start for span in spans]
    for at in sample_timestamps(sum(lengths), count) if spans else ():
        for span, length in zip(spans, lengths, strict=True):
            if at <= length or span is spans[-1]:
                pts = span.pts_at(span.timeline_start + min(at, length))
                picked.setdefault(span.media_id, []).append(pts)
                break
            at -= length
    files: list[_CameraFile] = []
    for media in camera.media:
        source = ws.project.source_by_id(media.source_id)
        if source is None or source.video is None or (spans and media.id not in picked):
            continue
        video = source.video
        # FFmpeg seeks from the start of the file, whatever time its first frame has.
        seconds = [
            max(0.0, pts - video.start_pts_sec) for pts in picked.get(media.id, ())
        ] or sample_timestamps(float(source.duration_sec or video.duration_sec or 0.0), count)
        size = effective_display_dimensions(video.width, video.height, video.rotation)
        try:
            path = camera_source_path(ws.path.parent, source, camera.id)
        except CodedValueError as exc:
            logger.debug("Auto-frame skips a file of camera %s (%s)", camera.id, exc.code)
            continue
        files.append(_CameraFile(path, bounded_sample_dimensions(*size), tuple(seconds)))
        if not spans:  # a camera that isn't in step yet: its first file says enough
            break
    return files


def sample_camera_face_detections(
    ws: ProjectWorkspace,
    *,
    camera: Camera,
    shot: Shot | None = None,
    frame_sampler: FrameSampler | None = None,
    face_detector: FaceDetector | None = None,
) -> tuple[SampledFrameDetections, ...]:
    """Find faces in sampled frames of the camera, or ``()`` when no frame can be read.

    A missing face model raises ``ModelMissing``, so that Studio and agents can offer it. One
    that does not run raises too, because "no face" would be a guess.
    """
    detect: FaceDetector
    if face_detector is not None:
        detect = face_detector
    else:
        require_model(VIDEO_FACES_ASSET)
        detect = YuNetSession(yunet_path()).detect_bgr

    sampled_frames: list[tuple[float, np.ndarray]] = []
    sampler = frame_sampler if frame_sampler is not None else sample_ffmpeg_bgr_frames
    for file in _camera_files(ws, camera, shot, _SHOT_SAMPLES if shot else _CAMERA_SAMPLES):
        try:
            sampled_frames.extend(sampler(file.path, file.seconds, file.size))
        except (FFmpegPairResolutionError, OSError, ValueError, RuntimeError) as exc:
            logger.debug("Camera frame sampler failed closed (%s)", type(exc).__name__)

    results: list[SampledFrameDetections] = []
    for ts, frame_bgr in sampled_frames:
        if not isinstance(frame_bgr, np.ndarray) or frame_bgr.ndim != 3 or frame_bgr.shape[2] != 3:
            continue
        faces = tuple(detect(frame_bgr))
        results.append(SampledFrameDetections(time_sec=float(ts), detections=faces))
    return tuple(results)
