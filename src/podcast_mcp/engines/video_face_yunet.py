"""Pure-NumPy YuNet 5-point face detection decoder and local ONNX runner (VID-10, #6037).

Built from Spike S11 (#6052): OpenCV Zoo YuNet FP32 (``face_detection_yunet_2023mar.onnx``,
MIT license, 227.1 KiB) runs on the existing ``onnxruntime`` + ``numpy`` stack with zero
OpenCV/PyTorch/MediaPipe dependency and outputs bounding boxes plus 5-point facial landmarks
(right eye, left eye, nose tip, right mouth corner, left mouth corner) for eye-line headroom
framing and lip-sync calibration.

Nothing downloads on import or during a run; callers pass a local model file path.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from podcast_mcp.engines.onnx_session import OnnxModel
from podcast_mcp.util.coded_error import CodedFileNotFoundError, CodedValueError

YUNET_MODEL_NAME = "face_detection_yunet_2023mar.onnx"
YUNET_MODEL_LICENSE = "MIT"
YUNET_MODEL_BYTES = 232_589
YUNET_MODEL_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
YUNET_INPUT_SIZE = 640
YUNET_STRIDES: tuple[int, int, int] = (8, 16, 32)
YUNET_OUTPUT_COUNT = 12


@dataclass(frozen=True)
class Point2D:
    """Normalized ``[0.0, 1.0]`` point inside the source video frame."""

    x: float
    y: float

    def to_dict(self) -> dict[str, float]:
        return {"x": self.x, "y": self.y}


@dataclass(frozen=True)
class FaceLandmarks:
    """YuNet 5-point facial landmarks in normalized ``[0.0, 1.0]`` source-frame coordinates."""

    right_eye: Point2D
    left_eye: Point2D
    nose_tip: Point2D
    right_mouth: Point2D
    left_mouth: Point2D

    @property
    def eye_line_y(self) -> float:
        return 0.5 * (self.right_eye.y + self.left_eye.y)

    @property
    def eye_center_x(self) -> float:
        return 0.5 * (self.right_eye.x + self.left_eye.x)

    @property
    def mouth_center(self) -> Point2D:
        return Point2D(
            x=0.5 * (self.right_mouth.x + self.left_mouth.x),
            y=0.5 * (self.right_mouth.y + self.left_mouth.y),
        )

    @property
    def mouth_width(self) -> float:
        dx = self.left_mouth.x - self.right_mouth.x
        dy = self.left_mouth.y - self.right_mouth.y
        return float(np.hypot(dx, dy))

    def to_dict(self) -> dict[str, dict[str, float]]:
        return {
            "right_eye": self.right_eye.to_dict(),
            "left_eye": self.left_eye.to_dict(),
            "nose_tip": self.nose_tip.to_dict(),
            "right_mouth": self.right_mouth.to_dict(),
            "left_mouth": self.left_mouth.to_dict(),
        }


@dataclass(frozen=True)
class FaceDetection:
    """Single detected face in normalized ``[0.0, 1.0]`` source-frame coordinates."""

    x: float
    y: float
    width: float
    height: float
    score: float
    landmarks: FaceLandmarks

    @property
    def x2(self) -> float:
        return min(1.0, self.x + self.width)

    @property
    def y2(self) -> float:
        return min(1.0, self.y + self.height)

    @property
    def center_x(self) -> float:
        return self.x + 0.5 * self.width

    @property
    def center_y(self) -> float:
        return self.y + 0.5 * self.height

    @property
    def area(self) -> float:
        return max(0.0, self.width) * max(0.0, self.height)

    def to_dict(self) -> dict[str, Any]:
        return {
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "score": self.score,
            "landmarks": self.landmarks.to_dict(),
        }


@dataclass(frozen=True)
class LetterboxTransform:
    """Aspect-preserving scale + symmetric pad from ``(src_width, src_height)`` into ``input_size``."""

    src_width: int
    src_height: int
    input_size: int
    scale: float
    pad_x: float
    pad_y: float
    scaled_width: int
    scaled_height: int

    def unmap_point(self, px: float, py: float) -> Point2D:
        """Map an input-canvas pixel coordinate back to normalized ``[0.0, 1.0]`` source space."""
        sx = (px - self.pad_x) / self.scale
        sy = (py - self.pad_y) / self.scale
        return Point2D(
            x=_clamp01(sx / self.src_width),
            y=_clamp01(sy / self.src_height),
        )

    def unmap_box(
        self, x1: float, y1: float, x2: float, y2: float
    ) -> tuple[float, float, float, float]:
        """Map input-canvas ``(x1, y1, x2, y2)`` to normalized ``(x, y, width, height)``."""
        nx1 = _clamp01(((x1 - self.pad_x) / self.scale) / self.src_width)
        ny1 = _clamp01(((y1 - self.pad_y) / self.scale) / self.src_height)
        nx2 = _clamp01(((x2 - self.pad_x) / self.scale) / self.src_width)
        ny2 = _clamp01(((y2 - self.pad_y) / self.scale) / self.src_height)
        return nx1, ny1, max(0.0, nx2 - nx1), max(0.0, ny2 - ny1)


def _clamp01(value: float) -> float:
    return float(min(1.0, max(0.0, value)))


def compute_letterbox(
    src_width: int,
    src_height: int,
    *,
    input_size: int = YUNET_INPUT_SIZE,
) -> LetterboxTransform:
    """Compute centered aspect-preserving letterbox parameters for YuNet's square input."""
    if src_width <= 0 or src_height <= 0:
        raise CodedValueError(
            f"source dimensions must be positive, got {src_width}x{src_height}",
            code="invalid_frame_dimensions",
        )
    if input_size <= 0 or input_size % max(YUNET_STRIDES) != 0:
        raise CodedValueError(
            f"YuNet input_size must be a positive multiple of {max(YUNET_STRIDES)}, got {input_size}",
            code="invalid_model_input",
        )
    scale = min(input_size / src_width, input_size / src_height)
    scaled_w = max(1, min(input_size, round(src_width * scale)))
    scaled_h = max(1, min(input_size, round(src_height * scale)))
    pad_x = 0.5 * (input_size - scaled_w)
    pad_y = 0.5 * (input_size - scaled_h)
    return LetterboxTransform(
        src_width=src_width,
        src_height=src_height,
        input_size=input_size,
        scale=scale,
        pad_x=pad_x,
        pad_y=pad_y,
        scaled_width=scaled_w,
        scaled_height=scaled_h,
    )


def prepare_bgr_nchw(
    frame_bgr: np.ndarray,
    *,
    input_size: int = YUNET_INPUT_SIZE,
) -> tuple[np.ndarray, LetterboxTransform]:
    """Letterbox an ``(H, W, 3)`` BGR image into a ``(1, 3, S, S)`` float32 YuNet input tensor."""
    if frame_bgr.ndim != 3 or frame_bgr.shape[2] != 3:
        raise CodedValueError(
            f"expected BGR image with shape (H, W, 3), got {tuple(frame_bgr.shape)}",
            code="invalid_frame_shape",
        )
    src_h, src_w = int(frame_bgr.shape[0]), int(frame_bgr.shape[1])
    transform = compute_letterbox(src_w, src_h, input_size=input_size)
    y_idx = np.linspace(0, src_h - 1, transform.scaled_height).round().astype(np.intp)
    x_idx = np.linspace(0, src_w - 1, transform.scaled_width).round().astype(np.intp)
    resized = frame_bgr[np.ix_(y_idx, x_idx)]
    canvas = np.zeros((input_size, input_size, 3), dtype=np.float32)
    y0 = round(transform.pad_y)
    x0 = round(transform.pad_x)
    canvas[y0 : y0 + transform.scaled_height, x0 : x0 + transform.scaled_width, :] = resized
    tensor = np.ascontiguousarray(np.transpose(canvas, (2, 0, 1))[None, ...], dtype=np.float32)
    return tensor, transform


def _nms_indices(boxes_xyxy: np.ndarray, scores: np.ndarray, iou_threshold: float) -> list[int]:
    """Greedy IoU non-maximum suppression over ``(N, 4)`` boxes sorted by descending score."""
    if boxes_xyxy.shape[0] == 0:
        return []
    order = np.argsort(-scores, kind="mergesort")
    x1, y1, x2, y2 = boxes_xyxy[:, 0], boxes_xyxy[:, 1], boxes_xyxy[:, 2], boxes_xyxy[:, 3]
    areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
    kept: list[int] = []
    while order.size > 0:
        idx = int(order[0])
        kept.append(idx)
        if order.size == 1:
            break
        rest = order[1:]
        inter_x1 = np.maximum(x1[idx], x1[rest])
        inter_y1 = np.maximum(y1[idx], y1[rest])
        inter_x2 = np.minimum(x2[idx], x2[rest])
        inter_y2 = np.minimum(y2[idx], y2[rest])
        inter = np.maximum(0.0, inter_x2 - inter_x1) * np.maximum(0.0, inter_y2 - inter_y1)
        union = areas[idx] + areas[rest] - inter
        iou = np.where(union > 0.0, inter / union, 0.0)
        order = rest[iou <= iou_threshold]
    return kept


def _decode_stride_rows(
    outputs: Sequence[np.ndarray],
    stride_idx: int,
    stride: int,
    input_size: int,
    score_threshold: float,
) -> np.ndarray | None:
    cols = input_size // stride
    rows = input_size // stride
    expected_cells = rows * cols
    cls = np.asarray(outputs[stride_idx], dtype=np.float32).reshape(-1)
    obj = np.asarray(outputs[stride_idx + 3], dtype=np.float32).reshape(-1)
    bbox = np.asarray(outputs[stride_idx + 6], dtype=np.float32).reshape(-1, 4)
    kps = np.asarray(outputs[stride_idx + 9], dtype=np.float32).reshape(-1, 10)
    if cls.size != expected_cells or obj.size != expected_cells:
        raise CodedValueError(
            f"YuNet stride-{stride} score tensor size mismatch: expected {expected_cells}, "
            f"got cls={cls.size} obj={obj.size}",
            code="invalid_yunet_outputs",
        )
    if bbox.shape[0] != expected_cells or kps.shape[0] != expected_cells:
        raise CodedValueError(
            f"YuNet stride-{stride} geometry tensor size mismatch: expected {expected_cells}, "
            f"got bbox={bbox.shape[0]} kps={kps.shape[0]}",
            code="invalid_yunet_outputs",
        )
    scores = np.sqrt(np.clip(cls, 0.0, 1.0) * np.clip(obj, 0.0, 1.0))
    keep = np.flatnonzero(scores >= score_threshold)
    if keep.size == 0:
        return None
    gy = (keep // cols).astype(np.float32)
    gx = (keep % cols).astype(np.float32)
    cx = (gx + bbox[keep, 0]) * stride
    cy = (gy + bbox[keep, 1]) * stride
    bw = np.exp(np.clip(bbox[keep, 2], -20.0, 20.0)) * stride
    bh = np.exp(np.clip(bbox[keep, 3], -20.0, 20.0)) * stride
    x1 = cx - 0.5 * bw
    y1 = cy - 0.5 * bh
    x2 = cx + 0.5 * bw
    y2 = cy + 0.5 * bh
    lm = np.empty((keep.size, 10), dtype=np.float32)
    for pt in range(5):
        lm[:, 2 * pt] = (gx + kps[keep, 2 * pt]) * stride
        lm[:, 2 * pt + 1] = (gy + kps[keep, 2 * pt + 1]) * stride
    return np.column_stack([x1, y1, x2, y2, lm, scores[keep]])


def decode_yunet_outputs(
    outputs: Sequence[np.ndarray],
    *,
    transform: LetterboxTransform,
    score_threshold: float = 0.6,
    nms_iou_threshold: float = 0.3,
    top_k: int = 20,
) -> tuple[FaceDetection, ...]:
    """Decode YuNet's 12 multi-stride tensors into NMS-filtered normalized detections."""
    if len(outputs) != YUNET_OUTPUT_COUNT:
        raise CodedValueError(
            f"expected {YUNET_OUTPUT_COUNT} YuNet output tensors, got {len(outputs)}",
            code="invalid_yunet_outputs",
        )
    if not 0.0 <= score_threshold <= 1.0 or not 0.0 <= nms_iou_threshold <= 1.0:
        raise CodedValueError(
            "score_threshold and nms_iou_threshold must lie in [0.0, 1.0]",
            code="invalid_threshold",
        )
    if top_k <= 0:
        raise CodedValueError(f"top_k must be positive, got {top_k}", code="invalid_threshold")

    raw_chunks = [
        chunk
        for idx, stride in enumerate(YUNET_STRIDES)
        if (
            chunk := _decode_stride_rows(
                outputs, idx, stride, transform.input_size, score_threshold
            )
        )
        is not None
    ]
    if not raw_chunks:
        return ()

    stacked = np.vstack(raw_chunks)
    kept = _nms_indices(stacked[:, 0:4], stacked[:, 14], nms_iou_threshold)[:top_k]
    detections: list[FaceDetection] = []
    for row_idx in kept:
        row = stacked[row_idx]
        nx, ny, nw, nh = transform.unmap_box(
            float(row[0]), float(row[1]), float(row[2]), float(row[3])
        )
        if nw <= 0.0 or nh <= 0.0:
            continue
        landmarks = FaceLandmarks(
            right_eye=transform.unmap_point(float(row[4]), float(row[5])),
            left_eye=transform.unmap_point(float(row[6]), float(row[7])),
            nose_tip=transform.unmap_point(float(row[8]), float(row[9])),
            right_mouth=transform.unmap_point(float(row[10]), float(row[11])),
            left_mouth=transform.unmap_point(float(row[12]), float(row[13])),
        )
        detections.append(
            FaceDetection(
                x=nx,
                y=ny,
                width=nw,
                height=nh,
                score=float(row[14]),
                landmarks=landmarks,
            )
        )
    return tuple(detections)


class YuNetSession:
    """Thread-safe local-only ONNX runner for ``face_detection_yunet_2023mar.onnx``."""

    def __init__(
        self,
        model_path: Path | str,
        *,
        accelerate: bool = False,
        threads: int | None = None,
        input_size: int = YUNET_INPUT_SIZE,
    ) -> None:
        self._path = Path(model_path)
        self._accelerate = accelerate
        self._threads = threads
        self._input_size = input_size
        self._lock = threading.Lock()
        self._session: OnnxModel | None = None
        self._input_name: str = "input"

    @property
    def model_path(self) -> Path:
        return self._path

    def _load(self) -> OnnxModel:
        if self._session is not None:
            return self._session
        with self._lock:
            if self._session is not None:
                return self._session
            if not self._path.is_file():
                raise CodedFileNotFoundError(
                    f"YuNet face model file is missing: {self._path.name}",
                    code="face_model_missing",
                )
            try:
                model = OnnxModel(
                    self._path,
                    accelerate=self._accelerate,
                    threads=self._threads,
                    quiet=True,
                )
            except Exception as exc:
                raise CodedValueError(
                    f"YuNet face model failed to load ({self._path.name}): {exc}",
                    code="face_model_invalid",
                ) from exc
            inputs = model.get_inputs()
            if inputs:
                self._input_name = str(inputs[0].name)
            self._session = model
            return model

    def detect_nchw(
        self,
        tensor: np.ndarray,
        *,
        transform: LetterboxTransform,
        score_threshold: float = 0.6,
        nms_iou_threshold: float = 0.3,
        top_k: int = 20,
    ) -> tuple[FaceDetection, ...]:
        """Run YuNet on a prepared ``(1, 3, S, S)`` BGR float32 tensor and decode detections."""
        expected = (1, 3, self._input_size, self._input_size)
        if tuple(tensor.shape) != expected:
            raise CodedValueError(
                f"expected YuNet tensor shape {expected}, got {tuple(tensor.shape)}",
                code="invalid_frame_shape",
            )
        session = self._load()
        feed = {self._input_name: np.ascontiguousarray(tensor, dtype=np.float32)}
        try:
            raw = session.run(None, feed)
        except CodedValueError:
            raise
        except Exception as exc:
            raise CodedValueError(
                f"YuNet face model inference failed ({self._path.name}): {exc}",
                code="face_model_invalid",
            ) from exc
        return decode_yunet_outputs(
            raw,
            transform=transform,
            score_threshold=score_threshold,
            nms_iou_threshold=nms_iou_threshold,
            top_k=top_k,
        )

    def detect_bgr(
        self,
        frame_bgr: np.ndarray,
        *,
        score_threshold: float = 0.6,
        nms_iou_threshold: float = 0.3,
        top_k: int = 20,
    ) -> tuple[FaceDetection, ...]:
        """Letterbox and run YuNet on an ``(H, W, 3)`` BGR image."""
        tensor, transform = prepare_bgr_nchw(frame_bgr, input_size=self._input_size)
        return self.detect_nchw(
            tensor,
            transform=transform,
            score_threshold=score_threshold,
            nms_iou_threshold=nms_iou_threshold,
            top_k=top_k,
        )
