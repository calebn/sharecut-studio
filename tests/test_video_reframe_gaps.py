"""Validation, alignment, and planner edge cases for shot-level reframing (VID-10)."""

from __future__ import annotations

import math
from typing import Any

import pytest

from podcast_mcp.engines.video_face_yunet import (
    FaceDetection,
    FaceLandmarks,
    Point2D,
)
from podcast_mcp.engines.video_reframe import (
    NormalizedRect,
    PixelCrop,
    ReframeConfig,
    SampledFrameDetections,
    center_crop_rect,
    crop_dimensions_for_aspect,
    plan_shot_reframe,
    rect_for_anchor,
)
from podcast_mcp.util.coded_error import CodedValueError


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
    return FaceDetection(x=x, y=y, width=width, height=height, score=score, landmarks=landmarks)


def _code(factory: Any) -> str:
    with pytest.raises(CodedValueError) as exc:
        factory()
    return str(exc.value.code)


class TestFrameDimensionGuards:
    def test_pixel_crop_rejects_non_positive_source_dimensions(self) -> None:
        rect = NormalizedRect(0.0, 0.0, 0.5, 0.5)
        assert _code(lambda: rect.to_pixel_crop(0, 100)) == "invalid_frame_dimensions"
        assert _code(lambda: center_crop_rect(1920, -1, "16:9")) == "invalid_frame_dimensions"

    def test_pixel_crop_rejects_non_positive_alignment(self) -> None:
        rect = NormalizedRect(0.0, 0.0, 0.5, 0.5)
        assert _code(lambda: rect.to_pixel_crop(100, 100, align=0)) == "invalid_crop_rect"


class TestNormalizedRectValidation:
    def test_rejects_non_finite_values(self) -> None:
        assert _code(lambda: NormalizedRect(math.nan, 0.0, 0.5, 0.5)) == "invalid_crop_rect"

    def test_rejects_non_positive_size(self) -> None:
        assert _code(lambda: NormalizedRect(0.0, 0.0, 0.0, 0.5)) == "invalid_crop_rect"

    def test_rejects_negative_origin(self) -> None:
        assert _code(lambda: NormalizedRect(-0.1, 0.0, 0.5, 0.5)) == "invalid_crop_rect"

    def test_from_dict_reports_missing_key(self) -> None:
        assert _code(lambda: NormalizedRect.from_dict({"x": 0.0})) == "invalid_crop_rect"


class TestPixelAlignment:
    def test_align_one_keeps_exact_pixel_coordinates(self) -> None:
        crop = NormalizedRect(0.25, 0.25, 0.5, 0.5).to_pixel_crop(100, 50, align=1)
        assert crop == PixelCrop(x=25, y=12, width=50, height=25)

    def test_alignment_larger_than_frame_keeps_full_frame_size(self) -> None:
        crop = NormalizedRect(0.0, 0.0, 1.0, 1.0).to_pixel_crop(3, 3, align=4)
        assert crop == PixelCrop(x=0, y=0, width=3, height=3)

    def test_pixel_crop_to_dict(self) -> None:
        assert PixelCrop(x=2, y=4, width=6, height=8).to_dict() == {
            "x": 2,
            "y": 4,
            "width": 6,
            "height": 8,
        }


class TestCropGeometry:
    def test_portrait_source_with_wide_target_uses_full_width(self) -> None:
        norm_w, norm_h = crop_dimensions_for_aspect(1080, 1920, "16:9")
        assert norm_w == pytest.approx(1.0)
        assert norm_h == pytest.approx((1080 / 1920) / (16 / 9))

    @pytest.mark.parametrize("ratio", [0.0, 1.0, -0.2])
    def test_rect_for_anchor_rejects_eye_line_outside_open_interval(self, ratio: float) -> None:
        anchor = Point2D(0.5, 0.5)
        code = _code(lambda: rect_for_anchor(1920, 1080, "9:16", anchor, eye_line_ratio=ratio))
        assert code == "invalid_reframe_config"


class TestReframeConfigValidation:
    @pytest.mark.parametrize(
        "kwargs",
        [
            {"eye_line_ratio": 0.0},
            {"min_confidence": 1.5},
            {"deadband_x": -0.01},
            {"deadband_y": -0.01},
            {"min_valid_frames": 0},
            {"zoom": 0.5},
            {"zoom": math.inf},
        ],
    )
    def test_rejects_out_of_range_settings(self, kwargs: dict[str, Any]) -> None:
        assert _code(lambda: ReframeConfig(**kwargs)) == "invalid_reframe_config"


class TestPlannerEdges:
    def test_speaker_hint_outside_unit_range_is_rejected(self) -> None:
        frames = [SampledFrameDetections(0.0, (_make_face(0.4, 0.35),))]
        code = _code(
            lambda: plan_shot_reframe(
                frames, src_width=1920, src_height=1080, aspect="9:16", speaker_hint_x=1.5
            )
        )
        assert code == "invalid_reframe_config"

    def test_two_frames_use_plain_median_of_anchors(self) -> None:
        frames = [
            SampledFrameDetections(0.0, (_make_face(0.30, 0.35),)),
            SampledFrameDetections(0.25, (_make_face(0.40, 0.35),)),
        ]
        plan = plan_shot_reframe(frames, src_width=1920, src_height=1080, aspect="9:16")
        assert plan.source == "face"
        assert plan.primary_anchor is not None
        assert plan.primary_anchor.x == pytest.approx(0.35)

    def test_close_pair_with_speaker_hint_follows_hint_without_split(self) -> None:
        frames = [
            SampledFrameDetections(
                0.25 * i,
                (
                    _make_face(0.42, 0.35, width=0.10, height=0.18),
                    _make_face(0.58, 0.37, width=0.10, height=0.18),
                ),
            )
            for i in range(3)
        ]
        plan = plan_shot_reframe(
            frames, src_width=1920, src_height=1080, aspect="1:1", speaker_hint_x=0.6
        )
        assert plan.split_recommended is False
        assert plan.primary_anchor is not None
        assert plan.primary_anchor.x == pytest.approx(0.58)

    def test_previous_crop_of_different_size_is_not_held(self) -> None:
        frames = [SampledFrameDetections(0.25 * i, (_make_face(0.40, 0.36),)) for i in range(3)]
        previous = center_crop_rect(1920, 1080, "9:16", zoom=1.5)
        plan = plan_shot_reframe(
            frames,
            src_width=1920,
            src_height=1080,
            aspect="9:16",
            previous_crop=previous,
        )
        assert plan.crop != previous
        assert plan.crop.width == pytest.approx(previous.width * 1.5)

    def test_plan_pixel_crop_delegates_to_crop_rect(self) -> None:
        frames = [SampledFrameDetections(0.0, (_make_face(0.4, 0.35),))]
        plan = plan_shot_reframe(frames, src_width=1920, src_height=1080, aspect="1:1")
        assert plan.to_pixel_crop(1920, 1080, align=4) == plan.crop.to_pixel_crop(
            1920, 1080, align=4
        )
