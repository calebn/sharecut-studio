"""Unit tests for video export presets, H.264 levels, and 60s chunk partitioner (VID-11)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe, degraded_none_probe
from podcast_mcp.engines.video_export_presets import (
    OPENH264_MAX_BITRATE_KBPS,
    PHONE_STEP_DOWN_LABEL,
    VIDEO_EXPORT_PRESETS,
    VideoExportPreset,
    get_export_preset,
    parse_frame_rate,
    resolve_h264_level,
    resolve_preset_availability,
)
from podcast_mcp.util.coded_error import CodedValueError


def _hw_probe(encoder: str = "h264_videotoolbox") -> VideoEncoderProbe:
    return VideoEncoderProbe(
        tier="hw",
        encoder=encoder,
        hw_status=f"hw: {encoder}",
        candidates_listed=(encoder,),
        failed_candidates=(),
        ffmpeg_sha256="abc123",
    )


def _openh264_probe() -> VideoEncoderProbe:
    return VideoEncoderProbe(
        tier="openh264",
        encoder="libopenh264",
        hw_status="hw: none",
        candidates_listed=("libopenh264",),
        failed_candidates=(),
        ffmpeg_sha256="abc123",
    )


class TestPresetCatalog:
    def test_catalog_contains_all_five_presets_with_expected_geometry(self) -> None:
        assert [p.id for p in VIDEO_EXPORT_PRESETS.values()] == [
            "youtube_4k",
            "youtube_1080p",
            "social_vertical",
            "social_square",
            "social_portrait",
        ]
        assert (
            VIDEO_EXPORT_PRESETS["youtube_4k"].width,
            VIDEO_EXPORT_PRESETS["youtube_4k"].height,
        ) == (
            3840,
            2160,
        )
        assert (
            VIDEO_EXPORT_PRESETS["youtube_1080p"].width,
            VIDEO_EXPORT_PRESETS["youtube_1080p"].height,
        ) == (1920, 1080)
        assert (
            VIDEO_EXPORT_PRESETS["social_vertical"].width,
            VIDEO_EXPORT_PRESETS["social_vertical"].height,
        ) == (1080, 1920)
        assert (
            VIDEO_EXPORT_PRESETS["social_square"].width,
            VIDEO_EXPORT_PRESETS["social_square"].height,
        ) == (1080, 1080)
        assert (
            VIDEO_EXPORT_PRESETS["social_portrait"].width,
            VIDEO_EXPORT_PRESETS["social_portrait"].height,
        ) == (1080, 1350)
        assert get_export_preset(" youtube_4k ").to_dict()["aspect"] == "16:9"

        with pytest.raises(CodedValueError) as exc_info:
            get_export_preset("cinema_8k")
        assert exc_info.value.code == "unknown_export_preset"


class TestH264LevelAndCodecResolver:
    @pytest.mark.parametrize(
        ("w", "h", "fps", "expected_level", "expected_codec"),
        [
            (3840, 2160, 24, "5.1", "avc1.640033"),
            (3840, 2160, 29.97, "5.1", "avc1.640033"),
            (3840, 2160, 30, "5.1", "avc1.640033"),
            (3840, 2160, 50, "5.2", "avc1.640034"),
            (3840, 2160, 59.94, "5.2", "avc1.640034"),
            (3840, 2160, 60, "5.2", "avc1.640034"),
            (1920, 1080, 30, "4.0", "avc1.640028"),
            (1920, 1080, 60, "4.2", "avc1.64002a"),
            (1080, 1920, 30, "4.0", "avc1.640028"),
            (1080, 1920, 60, "4.2", "avc1.64002a"),
        ],
    )
    def test_hw_high_profile_level_table(
        self,
        w: int,
        h: int,
        fps: float,
        expected_level: str,
        expected_codec: str,
    ) -> None:
        spec = resolve_h264_level(w, h, fps, tier="hw")
        assert spec.level == expected_level
        assert spec.codec_string == expected_codec
        assert spec.profile == "high"
        assert spec.max_bitrate_kbps is None

    def test_openh264_enforces_constrained_baseline_and_1080p_ceiling(self) -> None:
        spec30 = resolve_h264_level(1920, 1080, 30, tier="openh264")
        assert spec30.profile == "constrained_baseline"
        assert spec30.level == "4.0"
        assert spec30.codec_string == "avc1.42e028"
        assert spec30.max_bitrate_kbps == OPENH264_MAX_BITRATE_KBPS

        spec60 = resolve_h264_level(1920, 1080, 60, tier="openh264")
        assert spec60.codec_string == "avc1.42e02a"

        with pytest.raises(CodedValueError) as too_big:
            resolve_h264_level(3840, 2160, 30, tier="openh264")
        assert too_big.value.code == "openh264_resolution_unsupported"

        with pytest.raises(CodedValueError) as no_enc:
            resolve_h264_level(1920, 1080, 30, tier="none")
        assert no_enc.value.code == "video_encoder_unavailable"


class TestPresetAvailability:
    def test_hw_probe_enables_all_h264_presets_and_phone_steps_down_4k(self) -> None:
        hw = _hw_probe()
        for preset in VIDEO_EXPORT_PRESETS.values():
            avail = resolve_preset_availability(preset, hw)
            assert avail.available is True
            assert avail.unavailable_reason is None
            assert avail.stepped_down is False
            assert avail.encoder_tier == "hw"
            assert avail.encoder_name == "h264_videotoolbox"

        yt4k = get_export_preset("youtube_4k")
        desktop60 = resolve_preset_availability(yt4k, hw, fps=60)
        assert desktop60.codec_string == "avc1.640034"
        assert desktop60.h264_level == "5.2"

        phone4k = resolve_preset_availability(yt4k, hw, is_phone=True)
        assert phone4k.available is True
        assert phone4k.stepped_down is True
        assert phone4k.step_down_label == PHONE_STEP_DOWN_LABEL
        assert (phone4k.effective_width, phone4k.effective_height) == (1920, 1080)
        assert phone4k.codec_string == "avc1.640028"
        assert phone4k.h264_level == "4.0"

    def test_openh264_blocks_desktop_4k_allows_1080p_and_phone_stepdown(self) -> None:
        sw = _openh264_probe()
        yt4k = get_export_preset("youtube_4k")
        desk = resolve_preset_availability(yt4k, sw)
        assert desk.available is False
        assert desk.unavailable_reason == (
            "This computer makes video up to 1080p only. Choose YouTube 1080p."
        )

        phone = resolve_preset_availability(yt4k, sw, is_phone=True)
        assert phone.available is True
        assert phone.stepped_down is True
        assert phone.profile == "constrained_baseline"
        assert phone.codec_string == "avc1.42e028"
        assert phone.effective_maxrate_kbps <= OPENH264_MAX_BITRATE_KBPS

        yt1080 = get_export_preset("youtube_1080p")
        ok1080 = resolve_preset_availability(yt1080, sw)
        assert ok1080.available is True
        assert ok1080.codec_string == "avc1.42e028"

    def test_none_tier_and_gpl_encoders_and_hevc_gate_fail_closed(self) -> None:
        yt1080 = get_export_preset("youtube_1080p")
        none_res = resolve_preset_availability(yt1080, degraded_none_probe())
        assert none_res.available is False
        assert none_res.codec_string is None

        gpl_probe = _hw_probe("libx264")
        gpl_res = resolve_preset_availability(yt1080, gpl_probe)
        assert gpl_res.available is False
        assert gpl_res.unavailable_reason is not None and "GPL" in gpl_res.unavailable_reason

        hevc_preset: VideoExportPreset = replace(get_export_preset("youtube_4k"), codec="hevc")
        hw = _hw_probe("hevc_videotoolbox")
        blocked_legal = resolve_preset_availability(hevc_preset, hw, hevc_allowed=False)
        assert blocked_legal.available is False
        assert (
            blocked_legal.unavailable_reason is not None
            and "legal" in blocked_legal.unavailable_reason
        )

        blocked_sw = resolve_preset_availability(hevc_preset, _openh264_probe(), hevc_allowed=True)
        assert blocked_sw.available is False

        allowed_hw = resolve_preset_availability(hevc_preset, hw, fps=60, hevc_allowed=True)
        assert allowed_hw.available is True
        assert allowed_hw.codec_string == "hvc1.1.6.L153.B0"
        assert allowed_hw.to_dict()["available"] is True


def test_a_frame_rate_of_zero_is_refused() -> None:
    with pytest.raises(CodedValueError) as bad_fps:
        parse_frame_rate(0.0)
    assert bad_fps.value.code == "invalid_frame_rate"
