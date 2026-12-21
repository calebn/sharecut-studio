"""Unit tests for YuNet face-pass decoding and shot-level reframe planning (VID-10, #6037)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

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
    prepare_bgr_nchw,
)
from podcast_mcp.engines.video_reframe import (
    ASPECT_RATIO_VALUES,
    AspectRatio,
    NormalizedRect,
    ReframeConfig,
    SampledFrameDetections,
    center_crop_rect,
    crop_dimensions_for_aspect,
    parse_aspect_ratio,
    plan_shot_reframe,
    rect_for_anchor,
)
from podcast_mcp.util.coded_error import CodedFileNotFoundError, CodedValueError


def _make_face(
    cx: float,
    eye_y: float,
    *,
    width: float = 0.14,
    height: float = 0.24,
    score: float = 0.92,
) -> FaceDetection:
    x = max(0.0, min(1.0 - width, cx - 0.5 * width))
    y = max(0.0, min(1.0 - height, eye_y - 0.35 * height))
    eye_dx = 0.18 * width
    mouth_y = min(1.0, eye_y + 0.35 * height)
    landmarks = FaceLandmarks(
        right_eye=Point2D(max(0.0, cx - eye_dx), eye_y),
        left_eye=Point2D(min(1.0, cx + eye_dx), eye_y),
        nose_tip=Point2D(cx, min(1.0, eye_y + 0.18 * height)),
        right_mouth=Point2D(max(0.0, cx - 0.15 * width), mouth_y),
        left_mouth=Point2D(min(1.0, cx + 0.15 * width), mouth_y),
    )
    return FaceDetection(
        x=x,
        y=y,
        width=width,
        height=height,
        score=score,
        landmarks=landmarks,
    )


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


def _plant_yunet_detection(
    outputs: list[np.ndarray],
    *,
    stride_idx: int,
    cx: float,
    cy: float,
    bw: float,
    bh: float,
    landmarks_px: list[tuple[float, float]],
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
    for pt_idx, (lx, ly) in enumerate(landmarks_px):
        outputs[stride_idx + 9][0, cell, 2 * pt_idx] = (lx / stride) - gx
        outputs[stride_idx + 9][0, cell, 2 * pt_idx + 1] = (ly / stride) - gy


class TestAspectRatioAndPixelCrops:
    @pytest.mark.parametrize("aspect", ["16:9", "9:16", "1:1", "4:5"])
    @pytest.mark.parametrize(
        ("src_w", "src_h"),
        [(3840, 2160), (4096, 2160), (1920, 1080), (960, 540)],
    )
    def test_even_pixel_crops_stay_within_bounds_and_match_aspect(
        self, aspect: AspectRatio, src_w: int, src_h: int
    ) -> None:
        rect = center_crop_rect(src_w, src_h, aspect)
        px = rect.to_pixel_crop(src_w, src_h)

        assert px.x >= 0 and px.y >= 0
        assert px.x + px.width <= src_w
        assert px.y + px.height <= src_h
        assert px.x % 2 == 0 and px.y % 2 == 0
        assert px.width % 2 == 0 and px.height % 2 == 0

        aw, ah = ASPECT_RATIO_VALUES[aspect]
        expected_w = px.height * (aw / ah)
        assert abs(px.width - expected_w) <= 2.0
        assert px.ffmpeg_filter() == f"crop={px.width}:{px.height}:{px.x}:{px.y}"

    def test_parse_aspect_ratio_and_invalid_inputs_raise_coded_error(self) -> None:
        assert parse_aspect_ratio(" 9:16 ") == "9:16"
        with pytest.raises(CodedValueError) as exc_info:
            parse_aspect_ratio("21:9")
        assert exc_info.value.code == "invalid_aspect_ratio"

        with pytest.raises(CodedValueError) as zoom_exc:
            crop_dimensions_for_aspect(3840, 2160, "9:16", zoom=0.5)
        assert zoom_exc.value.code == "invalid_zoom"

        with pytest.raises(CodedValueError) as rect_exc:
            NormalizedRect(x=0.8, y=0.0, width=0.5, height=0.5)
        assert rect_exc.value.code == "invalid_crop_rect"

    def test_normalized_rect_round_trip(self) -> None:
        rect = center_crop_rect(3840, 2160, "9:16")
        restored = NormalizedRect.from_dict(rect.to_dict())
        assert restored == rect

        with pytest.raises(CodedValueError) as exc_info:
            NormalizedRect.from_dict({"x": 0.0})
        assert exc_info.value.code == "invalid_crop_rect"


class TestAnchorHeadroomAndClamping:
    def test_eye_line_places_eyes_at_upper_third_when_vertical_slack_exists(self) -> None:
        anchor = Point2D(x=0.45, y=0.48)
        rect = rect_for_anchor(3840, 2160, "9:16", anchor, eye_line_ratio=0.35, zoom=1.4)
        assert math.isclose(rect.center_x, anchor.x, abs_tol=1e-6)
        eye_in_crop = (anchor.y - rect.y) / rect.height
        assert math.isclose(eye_in_crop, 0.35, abs_tol=1e-6)

    @pytest.mark.parametrize(
        "anchor",
        [
            Point2D(0.01, 0.5),
            Point2D(0.99, 0.5),
            Point2D(0.5, 0.01),
            Point2D(0.5, 0.99),
        ],
    )
    def test_edge_anchors_clamp_strictly_inside_frame(self, anchor: Point2D) -> None:
        rect = rect_for_anchor(3840, 2160, "9:16", anchor, zoom=1.3)
        assert rect.x >= 0.0 and rect.x + rect.width <= 1.0 + 1e-9
        assert rect.y >= 0.0 and rect.y + rect.height <= 1.0 + 1e-9
        px = rect.to_pixel_crop(3840, 2160)
        assert px.x >= 0 and px.x + px.width <= 3840
        assert px.y >= 0 and px.y + px.height <= 2160


class TestShotReframePlanner:
    def test_single_speaker_with_outlier_frame_stays_locked_on_speaker(self) -> None:
        frames = [
            SampledFrameDetections(t * 0.25, (_make_face(0.28 + (t % 3) * 0.005, 0.34),))
            for t in range(9)
        ]
        # Single-frame false positive at the far right edge
        frames.append(SampledFrameDetections(2.5, (_make_face(0.94, 0.72, score=0.95),)))

        plan = plan_shot_reframe(frames, src_width=3840, src_height=2160, aspect="9:16")
        assert plan.source == "face"
        assert plan.sampled_frames == 10
        assert plan.face_frames == 10
        assert plan.face_count_median == 1
        assert plan.split_recommended is False
        assert plan.primary_anchor is not None
        assert math.isclose(plan.primary_anchor.x, 0.285, abs_tol=0.01)
        assert math.isclose(plan.crop.center_x, plan.primary_anchor.x, abs_tol=0.01)
        payload = plan.to_dict()
        assert payload["source"] == "face"
        assert payload["aspect"] == "9:16"

    def test_deadband_holds_previous_crop_on_minor_head_nod_and_moves_on_shift(self) -> None:
        frames_a = [SampledFrameDetections(0.25 * i, (_make_face(0.40, 0.36),)) for i in range(4)]
        plan_a = plan_shot_reframe(frames_a, src_width=1920, src_height=1080, aspect="9:16")

        # Small 1.5% nod stays inside default 4% deadband
        frames_nod = [
            SampledFrameDetections(0.25 * i, (_make_face(0.415, 0.36),)) for i in range(4)
        ]
        plan_nod = plan_shot_reframe(
            frames_nod,
            src_width=1920,
            src_height=1080,
            aspect="9:16",
            previous_crop=plan_a.crop,
        )
        assert plan_nod.crop == plan_a.crop

        # Larger 12% shift moves to the new framing
        frames_shift = [
            SampledFrameDetections(0.25 * i, (_make_face(0.54, 0.36),)) for i in range(4)
        ]
        plan_shift = plan_shot_reframe(
            frames_shift,
            src_width=1920,
            src_height=1080,
            aspect="9:16",
            previous_crop=plan_a.crop,
        )
        assert math.isclose(plan_shift.crop.center_x, 0.54, abs_tol=1e-5)

    def test_two_wide_speakers_in_portrait_recommend_split_and_respect_speaker_hint(self) -> None:
        frames = [
            SampledFrameDetections(
                0.25 * i,
                (
                    _make_face(0.22, 0.35, width=0.14, height=0.24, score=0.95),
                    _make_face(0.78, 0.36, width=0.13, height=0.23, score=0.93),
                ),
            )
            for i in range(5)
        ]
        plan_default = plan_shot_reframe(frames, src_width=3840, src_height=2160, aspect="9:16")
        assert plan_default.split_recommended is True
        assert plan_default.face_count_median == 2
        assert plan_default.primary_anchor is not None
        assert math.isclose(plan_default.primary_anchor.x, 0.22, abs_tol=1e-5)

        plan_right = plan_shot_reframe(
            frames,
            src_width=3840,
            src_height=2160,
            aspect="9:16",
            speaker_hint_x=0.76,
        )
        assert plan_right.split_recommended is True
        assert plan_right.primary_anchor is not None
        assert math.isclose(plan_right.primary_anchor.x, 0.78, abs_tol=1e-5)

    def test_two_close_speakers_fitting_inside_square_frame_midpoint_without_split(self) -> None:
        frames = [
            SampledFrameDetections(
                0.25 * i,
                (
                    _make_face(0.42, 0.35, width=0.10, height=0.18),
                    _make_face(0.58, 0.37, width=0.10, height=0.18),
                ),
            )
            for i in range(4)
        ]
        plan = plan_shot_reframe(frames, src_width=1920, src_height=1080, aspect="1:1")
        assert plan.split_recommended is False
        assert plan.primary_anchor is not None
        assert math.isclose(plan.primary_anchor.x, 0.50, abs_tol=1e-5)
        assert math.isclose(plan.primary_anchor.y, 0.36, abs_tol=1e-5)

    def test_empty_or_low_confidence_detections_fall_back_to_center_crop(self) -> None:
        low_conf = [
            SampledFrameDetections(0.0, (_make_face(0.2, 0.3, score=0.35),)),
            SampledFrameDetections(0.25, ()),
        ]
        plan = plan_shot_reframe(
            low_conf,
            src_width=3840,
            src_height=2160,
            aspect="9:16",
            config=ReframeConfig(min_confidence=0.6),
        )
        assert plan.source == "fallback"
        assert plan.crop == center_crop_rect(3840, 2160, "9:16")
        assert plan.primary_anchor is None
        assert plan.confidence == 0.0
        assert plan.split_recommended is False


class TestYuNetDecodeAndSession:
    def test_multi_stride_decode_unmaps_letterbox_boxes_and_landmarks(self) -> None:
        transform = compute_letterbox(1920, 1080, input_size=640)
        assert transform.scaled_width == 640
        assert transform.scaled_height == 360
        assert math.isclose(transform.pad_x, 0.0, abs_tol=1e-6)
        assert math.isclose(transform.pad_y, 140.0, abs_tol=1e-6)

        outputs = _blank_yunet_outputs(640)
        # Plant one small face on stride 8 (left), one medium on stride 16 (center), one large on stride 32 (right)
        _plant_yunet_detection(
            outputs,
            stride_idx=0,
            cx=128.0,
            cy=320.0,
            bw=64.0,
            bh=90.0,
            landmarks_px=[
                (112.0, 302.0),
                (144.0, 302.0),
                (128.0, 320.0),
                (116.0, 342.0),
                (140.0, 342.0),
            ],
            score=0.91,
        )
        _plant_yunet_detection(
            outputs,
            stride_idx=1,
            cx=320.0,
            cy=260.0,
            bw=96.0,
            bh=120.0,
            landmarks_px=[
                (296.0, 240.0),
                (344.0, 240.0),
                (320.0, 262.0),
                (302.0, 290.0),
                (338.0, 290.0),
            ],
            score=0.88,
        )
        _plant_yunet_detection(
            outputs,
            stride_idx=2,
            cx=512.0,
            cy=320.0,
            bw=128.0,
            bh=144.0,
            landmarks_px=[
                (480.0, 296.0),
                (544.0, 296.0),
                (512.0, 324.0),
                (488.0, 356.0),
                (536.0, 356.0),
            ],
            score=0.96,
        )

        dets = decode_yunet_outputs(outputs, transform=transform, score_threshold=0.6)
        assert len(dets) == 3
        # Sorted descending by score: stride 32 (0.96) -> stride 8 (0.91) -> stride 16 (0.88)
        assert [round(d.score, 2) for d in dets] == [0.96, 0.91, 0.88]

        # Stride 32 face: cx=512/640 = 0.8, cy=(320-140)/360 = 0.5
        right_face = dets[0]
        assert math.isclose(right_face.center_x, 0.8, abs_tol=1e-4)
        assert math.isclose(right_face.center_y, 0.5, abs_tol=1e-4)
        assert math.isclose(right_face.landmarks.eye_center_x, 0.8, abs_tol=1e-4)
        assert math.isclose(right_face.landmarks.eye_line_y, (296.0 - 140.0) / 360.0, abs_tol=1e-4)
        assert right_face.landmarks.mouth_width > 0.0
        assert right_face.to_dict()["score"] == right_face.score

    def test_nms_suppresses_overlapping_lower_score_duplicate_across_strides(self) -> None:
        transform = compute_letterbox(1920, 1080, input_size=640)
        outputs = _blank_yunet_outputs(640)
        lm = [(300.0, 300.0), (340.0, 300.0), (320.0, 320.0), (305.0, 345.0), (335.0, 345.0)]
        _plant_yunet_detection(
            outputs,
            stride_idx=1,
            cx=320.0,
            cy=320.0,
            bw=100.0,
            bh=120.0,
            landmarks_px=lm,
            score=0.94,
        )
        _plant_yunet_detection(
            outputs,
            stride_idx=2,
            cx=324.0,
            cy=322.0,
            bw=102.0,
            bh=122.0,
            landmarks_px=lm,
            score=0.78,
        )
        dets = decode_yunet_outputs(
            outputs, transform=transform, score_threshold=0.6, nms_iou_threshold=0.3
        )
        assert len(dets) == 1
        assert math.isclose(dets[0].score, 0.94, abs_tol=1e-4)

    def test_prepare_bgr_nchw_and_invalid_outputs_raise_coded_errors(self) -> None:
        frame = np.full((1080, 1920, 3), 128, dtype=np.uint8)
        tensor, transform = prepare_bgr_nchw(frame)
        assert tensor.shape == (1, 3, 640, 640)
        assert tensor.dtype == np.float32
        # Top and bottom letterbox bars are zero-padded; center band is 128
        assert float(tensor[0, 0, 10, 320]) == 0.0
        assert float(tensor[0, 0, 320, 320]) == 128.0
        assert transform.scaled_height == 360

        with pytest.raises(CodedValueError) as bad_shape:
            prepare_bgr_nchw(np.zeros((100, 100), dtype=np.uint8))
        assert bad_shape.value.code == "invalid_frame_shape"

        with pytest.raises(CodedValueError) as bad_count:
            decode_yunet_outputs([], transform=transform)
        assert bad_count.value.code == "invalid_yunet_outputs"

    def test_yunet_session_missing_and_corrupt_model_fail_closed_and_fake_session_runs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        missing_sess = YuNetSession(tmp_path / "absent.onnx")
        with pytest.raises(CodedFileNotFoundError) as missing_exc:
            missing_sess.detect_bgr(np.zeros((360, 640, 3), dtype=np.uint8))
        assert missing_exc.value.code == "face_model_missing"

        corrupt = tmp_path / "corrupt.onnx"
        corrupt.write_bytes(b"not-a-valid-onnx-protobuf")
        corrupt_sess = YuNetSession(corrupt)
        with pytest.raises(CodedValueError) as corrupt_exc:
            corrupt_sess.detect_bgr(np.zeros((360, 640, 3), dtype=np.uint8))
        assert corrupt_exc.value.code == "face_model_invalid"

        # Inject fake OnnxModel to prove end-to-end session -> decode wiring
        fake_outputs = _blank_yunet_outputs(640)
        lm = [(300.0, 300.0), (340.0, 300.0), (320.0, 320.0), (305.0, 345.0), (335.0, 345.0)]
        _plant_yunet_detection(
            fake_outputs,
            stride_idx=1,
            cx=320.0,
            cy=320.0,
            bw=100.0,
            bh=120.0,
            landmarks_px=lm,
            score=0.93,
        )

        class _FakeInput:
            name = "input"

        class _FakeOnnxModel:
            def __init__(self, path: Path, **_kwargs: Any) -> None:
                self.path = path

            def get_inputs(self) -> list[_FakeInput]:
                return [_FakeInput()]

            def run(self, _out: Any, feed: dict[str, np.ndarray]) -> list[np.ndarray]:
                assert feed["input"].shape == (1, 3, 640, 640)
                return fake_outputs

        monkeypatch.setattr(yunet, "OnnxModel", _FakeOnnxModel)
        ok_sess = YuNetSession(corrupt)
        dets = ok_sess.detect_bgr(np.zeros((1080, 1920, 3), dtype=np.uint8))
        assert len(dets) == 1
        assert math.isclose(dets[0].center_x, 0.5, abs_tol=1e-4)
        assert math.isclose(dets[0].center_y, 0.5, abs_tol=1e-4)

    def test_yunet_session_inference_exception_maps_to_face_model_invalid(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class _FakeOrtInvalidArgument(Exception):
            pass

        class _FakeInput:
            name = "input"

        class _BadRunOnnxModel:
            def __init__(self, path: Path, **_kwargs: Any) -> None:
                self.path = path

            def get_inputs(self) -> list[_FakeInput]:
                return [_FakeInput()]

            def run(self, _out: Any, _feed: dict[str, np.ndarray]) -> list[np.ndarray]:
                raise _FakeOrtInvalidArgument("ORT invalid graph input shape")

        onnx_file = tmp_path / "nested/yunet_bad_op.onnx"
        onnx_file.parent.mkdir(parents=True, exist_ok=True)
        onnx_file.write_bytes(b"fake-onnx")
        monkeypatch.setattr(yunet, "OnnxModel", _BadRunOnnxModel)

        sess = YuNetSession(onnx_file)
        with pytest.raises(CodedValueError) as exc:
            sess.detect_bgr(np.zeros((360, 640, 3), dtype=np.uint8))
        assert exc.value.code == "face_model_invalid"
        assert onnx_file.name in str(exc.value)
        assert str(onnx_file.parent) not in str(exc.value)
