"""Validation, decode, and session-cache edge cases for the YuNet face pass (VID-10)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, ClassVar

import numpy as np
import pytest

from podcast_mcp.engines import video_face_yunet as yunet
from podcast_mcp.engines.video_face_yunet import (
    YUNET_INPUT_SIZE,
    YUNET_STRIDES,
    FaceDetection,
    FaceLandmarks,
    Point2D,
    YuNetSession,
    compute_letterbox,
    decode_yunet_outputs,
)
from podcast_mcp.util.coded_error import CodedValueError


def _blank_yunet_outputs(input_size: int = YUNET_INPUT_SIZE) -> list[np.ndarray]:
    cls_list: list[np.ndarray] = []
    obj_list: list[np.ndarray] = []
    bbox_list: list[np.ndarray] = []
    kps_list: list[np.ndarray] = []
    for stride in YUNET_STRIDES:
        cells = (input_size // stride) ** 2
        cls_list.append(np.zeros((1, cells, 1), dtype=np.float32))
        obj_list.append(np.zeros((1, cells, 1), dtype=np.float32))
        bbox_list.append(np.zeros((1, cells, 4), dtype=np.float32))
        kps_list.append(np.zeros((1, cells, 10), dtype=np.float32))
    return [*cls_list, *obj_list, *bbox_list, *kps_list]


def _plant(
    outputs: list[np.ndarray],
    *,
    stride_idx: int,
    cx: float,
    cy: float,
    bw: float,
    bh: float,
    score: float,
    input_size: int = YUNET_INPUT_SIZE,
) -> None:
    stride = YUNET_STRIDES[stride_idx]
    cols = input_size // stride
    gx = int(cx // stride)
    gy = int(cy // stride)
    cell = gy * cols + gx
    outputs[stride_idx][0, cell, 0] = score
    outputs[stride_idx + 3][0, cell, 0] = score
    outputs[stride_idx + 6][0, cell, 0] = (cx / stride) - gx
    outputs[stride_idx + 6][0, cell, 1] = (cy / stride) - gy
    outputs[stride_idx + 6][0, cell, 2] = math.log(bw / stride)
    outputs[stride_idx + 6][0, cell, 3] = math.log(bh / stride)
    for pt_idx in range(5):
        outputs[stride_idx + 9][0, cell, 2 * pt_idx] = (cx / stride) - gx
        outputs[stride_idx + 9][0, cell, 2 * pt_idx + 1] = (cy / stride) - gy


def _code(factory: Any) -> str:
    with pytest.raises(CodedValueError) as exc:
        factory()
    return str(exc.value.code)


class _FakeInput:
    name = "images"


class _FakeOnnxModel:
    instances: ClassVar[list[_FakeOnnxModel]] = []
    inputs: ClassVar[list[Any]] = [_FakeInput()]

    def __init__(self, path: Path, **_kwargs: Any) -> None:
        self.feeds: list[dict[str, np.ndarray]] = []
        _FakeOnnxModel.instances.append(self)

    def get_inputs(self) -> list[Any]:
        return type(self).inputs

    def run(self, _out: Any, feed: dict[str, np.ndarray]) -> list[np.ndarray]:
        self.feeds.append(feed)
        return _blank_yunet_outputs(640)


@pytest.fixture
def fake_onnx(monkeypatch: pytest.MonkeyPatch) -> type[_FakeOnnxModel]:
    _FakeOnnxModel.instances = []
    _FakeOnnxModel.inputs = [_FakeInput()]
    monkeypatch.setattr(yunet, "OnnxModel", _FakeOnnxModel)
    return _FakeOnnxModel


class TestGeometryHelpers:
    def test_face_landmarks_mouth_center_is_midpoint(self) -> None:
        landmarks = FaceLandmarks(
            right_eye=Point2D(0.4, 0.3),
            left_eye=Point2D(0.6, 0.3),
            nose_tip=Point2D(0.5, 0.4),
            right_mouth=Point2D(0.44, 0.5),
            left_mouth=Point2D(0.56, 0.54),
        )
        assert landmarks.mouth_center == Point2D(x=pytest.approx(0.5), y=pytest.approx(0.52))
        assert landmarks.to_dict()["nose_tip"] == {"x": 0.5, "y": 0.4}

    def test_face_detection_bottom_edge_clamps_to_frame(self) -> None:
        pt = Point2D(0.5, 0.5)
        landmarks = FaceLandmarks(pt, pt, pt, pt, pt)
        face = FaceDetection(x=0.1, y=0.8, width=0.2, height=0.4, score=0.9, landmarks=landmarks)
        assert face.y2 == 1.0
        assert face.x2 == pytest.approx(0.3)

    def test_letterbox_rejects_non_positive_source(self) -> None:
        assert _code(lambda: compute_letterbox(0, 1080)) == "invalid_frame_dimensions"
        assert _code(lambda: compute_letterbox(1920, -5)) == "invalid_frame_dimensions"

    @pytest.mark.parametrize("input_size", [0, -32, 100])
    def test_letterbox_rejects_input_size_not_multiple_of_largest_stride(
        self, input_size: int
    ) -> None:
        assert _code(lambda: compute_letterbox(1920, 1080, input_size=input_size)) == (
            "invalid_model_input"
        )


class TestDecodeValidation:
    def test_score_tensor_size_mismatch_is_rejected(self) -> None:
        outputs = _blank_yunet_outputs(640)
        outputs[0] = np.zeros((1, 10, 1), dtype=np.float32)
        transform = compute_letterbox(1920, 1080, input_size=640)
        assert _code(lambda: decode_yunet_outputs(outputs, transform=transform)) == (
            "invalid_yunet_outputs"
        )

    def test_geometry_tensor_size_mismatch_is_rejected(self) -> None:
        outputs = _blank_yunet_outputs(640)
        outputs[6] = np.zeros((1, 10, 4), dtype=np.float32)
        transform = compute_letterbox(1920, 1080, input_size=640)
        assert _code(lambda: decode_yunet_outputs(outputs, transform=transform)) == (
            "invalid_yunet_outputs"
        )

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"score_threshold": 1.5},
            {"score_threshold": -0.1},
            {"nms_iou_threshold": 2.0},
            {"top_k": 0},
        ],
    )
    def test_out_of_range_thresholds_are_rejected(self, kwargs: dict[str, Any]) -> None:
        transform = compute_letterbox(1920, 1080, input_size=640)
        assert _code(
            lambda: decode_yunet_outputs(_blank_yunet_outputs(640), transform=transform, **kwargs)
        ) == ("invalid_threshold")


class TestDecodeResults:
    def test_blank_outputs_yield_no_detections(self) -> None:
        transform = compute_letterbox(1920, 1080, input_size=640)
        assert decode_yunet_outputs(_blank_yunet_outputs(640), transform=transform) == ()

    def test_box_lying_entirely_in_letterbox_padding_is_dropped(self) -> None:
        transform = compute_letterbox(1920, 1080, input_size=640)
        outputs = _blank_yunet_outputs(640)
        _plant(outputs, stride_idx=0, cx=320.0, cy=50.0, bw=40.0, bh=40.0, score=0.95)
        _plant(outputs, stride_idx=1, cx=320.0, cy=320.0, bw=96.0, bh=96.0, score=0.9)
        dets = decode_yunet_outputs(outputs, transform=transform, score_threshold=0.6)
        assert len(dets) == 1
        assert dets[0].score == pytest.approx(0.9, abs=1e-4)

    def test_top_k_limits_results_to_highest_scores(self) -> None:
        transform = compute_letterbox(1920, 1080, input_size=640)
        outputs = _blank_yunet_outputs(640)
        _plant(outputs, stride_idx=1, cx=104.0, cy=320.0, bw=32.0, bh=32.0, score=0.7)
        _plant(outputs, stride_idx=1, cx=312.0, cy=320.0, bw=32.0, bh=32.0, score=0.9)
        _plant(outputs, stride_idx=1, cx=520.0, cy=320.0, bw=32.0, bh=32.0, score=0.8)
        dets = decode_yunet_outputs(outputs, transform=transform, top_k=2)
        assert [round(d.score, 2) for d in dets] == [0.9, 0.8]


class TestYuNetSessionCaching:
    def test_model_path_is_exposed(self, tmp_path: Path) -> None:
        path = tmp_path / "yunet.onnx"
        assert YuNetSession(path).model_path == path

    def test_model_loads_once_and_reuses_discovered_input_name(
        self, tmp_path: Path, fake_onnx: type[_FakeOnnxModel]
    ) -> None:
        model = tmp_path / "yunet.onnx"
        model.write_bytes(b"x")
        session = YuNetSession(model)
        frame = np.zeros((360, 640, 3), dtype=np.uint8)
        assert session.detect_bgr(frame) == ()
        assert session.detect_bgr(frame) == ()
        assert len(fake_onnx.instances) == 1
        assert [list(feed) for feed in fake_onnx.instances[0].feeds] == [["images"], ["images"]]

    def test_model_without_declared_inputs_keeps_default_input_name(
        self, tmp_path: Path, fake_onnx: type[_FakeOnnxModel]
    ) -> None:
        model = tmp_path / "yunet.onnx"
        model.write_bytes(b"x")
        fake_onnx.inputs = []
        session = YuNetSession(model)
        assert session.detect_bgr(np.zeros((360, 640, 3), dtype=np.uint8)) == ()
        assert list(fake_onnx.instances[0].feeds[0]) == ["input"]

    def test_load_reuses_model_published_by_a_concurrent_loader(
        self, tmp_path: Path, fake_onnx: type[_FakeOnnxModel]
    ) -> None:
        model = tmp_path / "yunet.onnx"
        model.write_bytes(b"x")
        session = YuNetSession(model)
        winner = _FakeOnnxModel(model)

        class _RacingLock:
            def __enter__(self) -> None:
                session._session = winner  # type: ignore[assignment]

            def __exit__(self, *_exc: object) -> None:
                return None

        session._lock = _RacingLock()  # type: ignore[assignment]
        assert session._load() is winner
        assert len(fake_onnx.instances) == 1

    def test_detect_nchw_rejects_wrong_tensor_shape(self) -> None:
        session = YuNetSession(Path("unused.onnx"))
        transform = compute_letterbox(640, 360)
        wrong = np.zeros((1, 3, 320, 320), dtype=np.float32)
        assert _code(lambda: session.detect_nchw(wrong, transform=transform)) == (
            "invalid_frame_shape"
        )
