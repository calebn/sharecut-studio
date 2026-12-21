"""Display-oriented FFmpeg frame sampling & local YuNet detection helper (VID-10)."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Sequence
from pathlib import Path

import numpy as np

from podcast_mcp import settings
from podcast_mcp.config.defaults import _cache_root
from podcast_mcp.engines.media_seek import MediaSeek
from podcast_mcp.engines.video_face_yunet import (
    YUNET_INPUT_SIZE,
    YUNET_MODEL_NAME,
    FaceDetection,
    YuNetSession,
)
from podcast_mcp.engines.video_reframe import SampledFrameDetections
from podcast_mcp.models.video import Camera
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_export_paths import _resolve_contained_path
from podcast_mcp.util import process
from podcast_mcp.util.binaries import FFmpegPairResolutionError, resolve_ffmpeg
from podcast_mcp.util.coded_error import CodedValueError

logger = logging.getLogger(__name__)

_DEFAULT_SAMPLE_COUNT = 5
_MAX_SAMPLE_COUNT = 20
_MAX_SAMPLE_DIM = YUNET_INPUT_SIZE
_FFMPEG_FRAME_TIMEOUT_SEC = 15.0

FrameSampler = Callable[
    [Path, tuple[float, ...], tuple[int, int]], Sequence[tuple[float, np.ndarray]]
]
FaceDetector = Callable[[np.ndarray], Sequence[FaceDetection]]


def resolve_yunet_model_path(model_path: Path | str | None = None) -> Path | None:
    """Locate ``face_detection_yunet_2023mar.onnx`` read-only on disk; never downloads."""
    if model_path is not None:
        if isinstance(model_path, bool) or not isinstance(model_path, Path | str):
            raise CodedValueError(
                "model_path must be a Path, str, or None.", code="invalid_arguments"
            )
        cand = Path(model_path).expanduser()
        return cand if cand.is_file() else None

    candidates: list[Path] = []
    override = settings.raw("PODCAST_MCP_YUNET_MODEL")
    if isinstance(override, str) and override.strip():
        candidates.append(Path(override.strip()).expanduser())
    cache_root = _cache_root()
    candidates.append(cache_root / "models" / YUNET_MODEL_NAME)
    candidates.append(cache_root / "models" / "video" / YUNET_MODEL_NAME)
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def sample_timestamps(
    duration_sec: float, sample_count: int = _DEFAULT_SAMPLE_COUNT
) -> tuple[float, ...]:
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


def _camera_media_path_and_duration(
    ws: ProjectWorkspace, camera: Camera
) -> tuple[Path, float] | None:
    ws_root = ws.path.parent
    for media in camera.media:
        src = ws.project.source_by_id(media.source_id)
        if src is None or not src.path:
            continue
        try:
            resolved = _resolve_contained_path(ws_root, src.path, label=f"camera {camera.id}")
        except CodedValueError as exc:
            logger.debug("Skipping uncontained camera media for auto-reframe (%s)", exc.code)
            return None
        if not resolved.is_file():
            return None
        raw_dur = (
            src.duration_sec or (src.video.duration_sec if src.video is not None else 0.0) or 0.0
        )
        dur = float(raw_dur) if math.isfinite(float(raw_dur)) and float(raw_dur) > 0.0 else 0.0
        return resolved, dur
    return None


def sample_camera_face_detections(
    ws: ProjectWorkspace,
    *,
    camera: Camera,
    display_size: tuple[int, int],
    sample_count: int = _DEFAULT_SAMPLE_COUNT,
    model_path: Path | str | None = None,
    frame_sampler: FrameSampler | None = None,
    face_detector: FaceDetector | None = None,
) -> tuple[SampledFrameDetections, ...]:
    """Sample camera frames and run local YuNet face detection, failing closed to ``()``."""
    detect: FaceDetector
    if face_detector is not None:
        detect = face_detector
    else:
        resolved_model = resolve_yunet_model_path(model_path)
        if resolved_model is None:
            return ()
        try:
            detect = YuNetSession(resolved_model).detect_bgr
        except (CodedValueError, OSError, ValueError, RuntimeError) as exc:
            logger.debug("Local YuNet initialization failed closed (%s)", type(exc).__name__)
            return ()

    media_info = _camera_media_path_and_duration(ws, camera)
    if media_info is None:
        return ()
    media_path, duration_sec = media_info
    timestamps = sample_timestamps(duration_sec, sample_count)
    sample_size = bounded_sample_dimensions(display_size[0], display_size[1])

    try:
        sampled_frames = (
            frame_sampler(media_path, timestamps, sample_size)
            if frame_sampler is not None
            else sample_ffmpeg_bgr_frames(media_path, timestamps, sample_size)
        )
    except (FFmpegPairResolutionError, OSError, ValueError, RuntimeError, CodedValueError) as exc:
        logger.debug("Camera frame sampler failed closed (%s)", type(exc).__name__)
        return ()

    if not sampled_frames:
        return ()

    results: list[SampledFrameDetections] = []
    for ts, frame_bgr in sampled_frames:
        if not isinstance(frame_bgr, np.ndarray) or frame_bgr.ndim != 3 or frame_bgr.shape[2] != 3:
            continue
        try:
            faces = tuple(detect(frame_bgr))
        except (CodedValueError, OSError, ValueError, RuntimeError) as exc:
            logger.debug("Local YuNet face detection failed closed (%s)", type(exc).__name__)
            return ()
        results.append(SampledFrameDetections(time_sec=float(ts), detections=faces))
    return tuple(results)
