from __future__ import annotations

from dataclasses import replace
from fractions import Fraction

import pytest

from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.engines.video_export_presets import (
    PHONE_STEP_DOWN_LABEL,
    VIDEO_EXPORT_PRESETS,
    FrameRate,
    parse_frame_rate,
    plan_export_chunks,
    resolve_h264_level,
    resolve_preset_availability,
)
from podcast_mcp.util.coded_error import CodedValueError


def _hw_probe() -> VideoEncoderProbe:
    return VideoEncoderProbe(
        tier="hw",
        encoder="h264_videotoolbox",
        hw_status="hw: h264_videotoolbox",
        candidates_listed=("h264_videotoolbox",),
        failed_candidates=(),
        ffmpeg_sha256="abc123",
    )


@pytest.mark.parametrize(("num", "den"), [(0, 1), (-24, 1), (24, 0), (30, -1001)])
def test_frame_rate_rejects_non_positive_components(num: int, den: int) -> None:
    with pytest.raises(CodedValueError, match="frame rate must be positive") as excinfo:
        FrameRate(num, den)

    assert excinfo.value.code == "invalid_frame_rate"


def test_frame_rate_ffmpeg_r_and_dict_use_fraction_only_for_rational_rates() -> None:
    ntsc = FrameRate(30000, 1001)
    assert ntsc.ffmpeg_r() == "30000/1001"
    assert ntsc.to_dict() == {"num": 30000, "den": 1001, "fps": 30000 / 1001}
    assert FrameRate(25).ffmpeg_r() == "25"


def test_parse_frame_rate_accepts_fractions_and_arbitrary_floats() -> None:
    assert parse_frame_rate(Fraction(60000, 1001)) == FrameRate(60000, 1001)
    assert parse_frame_rate(Fraction(48, 2)) == FrameRate(24, 1)
    assert parse_frame_rate(12.5) == FrameRate(25, 2)
    assert parse_frame_rate(14.285714) == FrameRate(100, 7)
    assert parse_frame_rate(29.97) == FrameRate(30000, 1001)


def test_parse_frame_rate_rejects_malformed_tuples_and_unsupported_types() -> None:
    for bad in ((24,), (1, 2, 3), ()):
        with pytest.raises(CodedValueError, match=r"must be \(num, den\)") as excinfo:
            parse_frame_rate(bad)  # type: ignore[arg-type]
        assert excinfo.value.code == "invalid_frame_rate"
    with pytest.raises(CodedValueError, match="unsupported frame rate") as excinfo:
        parse_frame_rate("24")  # type: ignore[arg-type]
    assert excinfo.value.code == "invalid_frame_rate"
    with pytest.raises(CodedValueError, match="unsupported frame rate"):
        parse_frame_rate(True)


def test_h264_level_spec_to_dict_reports_every_field() -> None:
    spec = resolve_h264_level(1920, 1080, 30, tier="openh264")

    assert spec.to_dict() == {
        "level": "4.0",
        "level_idc": 0x28,
        "profile": "constrained_baseline",
        "codec_string": "avc1.42e028",
        "max_bitrate_kbps": 12_000,
    }
    assert resolve_h264_level(3840, 2160, 60).to_dict()["codec_string"] == "avc1.640034"


@pytest.mark.parametrize(("width", "height"), [(0, 1080), (1920, 0), (-1, -1)])
def test_h264_level_rejects_non_positive_dimensions(width: int, height: int) -> None:
    with pytest.raises(CodedValueError, match="export dimensions must be positive") as excinfo:
        resolve_h264_level(width, height, 30)

    assert excinfo.value.code == "invalid_frame_dimensions"


@pytest.mark.parametrize(
    ("preset_id", "fps", "level", "codec_string"),
    [
        ("youtube_1080p", 30, "4.0", "hvc1.1.6.L120.B0"),
        ("youtube_1080p", 60, "4.1", "hvc1.1.6.L123.B0"),
        ("youtube_4k", 30, "5.0", "hvc1.1.6.L150.B0"),
        ("youtube_4k", 60, "5.1", "hvc1.1.6.L153.B0"),
    ],
)
def test_hevc_levels_follow_resolution_and_frame_rate(
    preset_id: str, fps: int, level: str, codec_string: str
) -> None:
    hevc = replace(VIDEO_EXPORT_PRESETS[preset_id], codec="hevc")  # type: ignore[index]

    availability = resolve_preset_availability(hevc, _hw_probe(), fps=fps, hevc_allowed=True)

    assert availability.available is True
    assert availability.profile == "main"
    assert availability.h264_level == level
    assert availability.codec_string == codec_string
    assert availability.stepped_down is False


def test_phone_leaves_presets_within_the_limit_untouched() -> None:
    preset = VIDEO_EXPORT_PRESETS["social_square"]

    availability = resolve_preset_availability(preset, _hw_probe(), is_phone=True)

    assert availability.available is True
    assert (availability.effective_width, availability.effective_height) == (1080, 1080)
    assert availability.effective_bitrate_kbps == preset.video_bitrate_kbps
    assert availability.effective_maxrate_kbps == preset.video_maxrate_kbps
    assert availability.stepped_down is False
    assert availability.step_down_label is None


def test_phone_steps_portrait_4k_down_to_1080_by_1920() -> None:
    portrait_4k = replace(
        VIDEO_EXPORT_PRESETS["youtube_4k"],
        width=2160,
        height=3840,
        aspect="9:16",
        video_bitrate_kbps=30_000,
        video_maxrate_kbps=40_000,
    )

    availability = resolve_preset_availability(portrait_4k, _hw_probe(), is_phone=True)

    assert (availability.effective_width, availability.effective_height) == (1080, 1920)
    assert availability.effective_bitrate_kbps == 10_000
    assert availability.effective_maxrate_kbps == 12_000
    assert availability.stepped_down is True
    assert availability.step_down_label == PHONE_STEP_DOWN_LABEL


def test_chunk_plan_stops_when_sub_frame_chunks_run_out_of_frames() -> None:
    plan = plan_export_chunks(2.0, 1, chunk_duration_sec=0.5)

    assert plan.total_frames == 2
    assert [(c.start_frame, c.end_frame) for c in plan.chunks] == [(0, 1), (1, 2)]
    assert [c.index for c in plan.chunks] == [0, 1]
    assert sum(c.frame_count for c in plan.chunks) == plan.total_frames
