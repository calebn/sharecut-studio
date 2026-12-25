"""Unit tests for the pure FFprobe video stream metadata parser and classifiers."""

from __future__ import annotations

import json
from fractions import Fraction
from typing import Any

import pytest

from podcast_mcp.engines.video_probe_parser import (
    MAX_REASONABLE_CFR_FPS,
    RAW_REFUSAL_MESSAGE,
    UNSUPPORTED_RAW_CODEC_TAGS,
    UNSUPPORTED_RAW_CODECS,
    VFR_DIVERGENCE_THRESHOLD,
    AudioStreamInfo,
    CameraTags,
    ColorProfile,
    FrameRateClassification,
    ProbeTimecode,
    VideoProbeMetadata,
    classify_color_profile,
    classify_frame_rate,
    effective_display_dimensions,
    extract_camera_tags,
    extract_probe_timecode,
    extract_video_rotation_deg,
    parse_ffprobe_fraction,
    parse_video_probe_payload,
)
from podcast_mcp.util.coded_error import CodedValueError


def _make_video_stream(**overrides: Any) -> dict[str, Any]:
    stream: dict[str, Any] = {
        "index": 0,
        "codec_type": "video",
        "codec_name": "h264",
        "codec_tag_string": "avc1",
        "width": 1920,
        "height": 1080,
        "pix_fmt": "yuv420p",
        "r_frame_rate": "30000/1001",
        "avg_frame_rate": "30000/1001",
        "duration": "120.0",
        "start_time": "0.000000",
    }
    stream.update(overrides)
    return stream


def _make_audio_stream(**overrides: Any) -> dict[str, Any]:
    stream: dict[str, Any] = {
        "index": 1,
        "codec_type": "audio",
        "codec_name": "aac",
        "sample_rate": "48000",
        "channels": 2,
        "channel_layout": "stereo",
        "duration": "120.0",
        "start_time": "-0.023220",
    }
    stream.update(overrides)
    return stream


class TestConstants:
    def test_exported_constants(self) -> None:
        assert VFR_DIVERGENCE_THRESHOLD == 0.01
        assert MAX_REASONABLE_CFR_FPS == 240.0
        assert "ProRes" in RAW_REFUSAL_MESSAGE
        assert {"prores_raw", "braw", "r3d", "arriraw", "crm", "cinema_dng"} <= (
            UNSUPPORTED_RAW_CODECS
        )
        assert {"aprn", "aprh"} == UNSUPPORTED_RAW_CODEC_TAGS


class TestParseFfprobeFraction:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (None, None),
            ("0/0", None),
            ("0/1", None),
            ("0/1001", None),
            ("0", None),
            ("  0/0  ", None),
            ("30", Fraction(30, 1)),
            ("30/1", Fraction(30, 1)),
            (" 30000/1001 ", Fraction(30000, 1001)),
            ("60/2", Fraction(30, 1)),
            ("600/1", Fraction(600, 1)),
            ("999999999999/1", Fraction(999999999999, 1)),
        ],
    )
    def test_valid_fractions(self, raw: object, expected: Fraction | None) -> None:
        assert parse_ffprobe_fraction(raw) == expected

    @pytest.mark.parametrize(
        "bad",
        [
            True,
            False,
            30,
            29.97,
            ["30/1"],
            {"r": "30/1"},
            "",
            "   ",
            "30/0",
            "1/00",
            "-30/1",
            "+30/1",
            "30/-1",
            "30.0/1",
            "1e5/1",
            "30/1\n",
            "30/1\r",
            "\t30/1",
            "30\x00/1",
            "30/1\x7f",
            "30/1\x85",
            "30/1\x9f",
            "1234567890123/1",
            "1/1234567890123",
            "\u0663\u0660/\u0661",
            "30 / 1",
            "30/1/2",
            "N/A",
        ],
    )
    def test_invalid_fractions_rejected(self, bad: object) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            parse_ffprobe_fraction(bad)
        assert exc_info.value.code == "invalid_arguments"


class TestRotationAndDisplayDimensions:
    def test_default_zero_when_absent(self) -> None:
        assert extract_video_rotation_deg({}) == 0
        assert extract_video_rotation_deg({"side_data_list": None, "tags": None}) == 0

    @pytest.mark.parametrize(
        ("raw_rot", "expected"),
        [
            (0, 0),
            (90, 90),
            (180, 180),
            (270, 270),
            (360, 0),
            (-90, 270),
            (-180, 180),
            (-270, 90),
            (-360, 0),
            (89.995, 90),
            (-90.005, 270),
            ("-90", 270),
            (" 180.0 ", 180),
        ],
    )
    def test_display_matrix_and_legacy_tag_normalization(
        self, raw_rot: object, expected: int
    ) -> None:
        stream_sd = {
            "side_data_list": [
                {"side_data_type": "Mastering display metadata"},
                {"side_data_type": "Display Matrix", "rotation": raw_rot},
            ]
        }
        assert extract_video_rotation_deg(stream_sd) == expected
        assert extract_video_rotation_deg({"tags": {"ROTATE": raw_rot}}) == expected

    def test_display_matrix_precedence_and_fallback(self) -> None:
        # Display Matrix wins over legacy rotate tag even when 0.
        stream = {
            "side_data_list": [{"side_data_type": "display matrix", "rotation": 0}],
            "tags": {"rotate": "90"},
        }
        assert extract_video_rotation_deg(stream) == 0

        # Display Matrix entry without rotation falls back to legacy tag.
        fallback_stream = {
            "side_data_list": [{"side_data_type": "Display Matrix"}],
            "tags": {"rotate": None, "ROTATE": "270"},
        }
        assert extract_video_rotation_deg(fallback_stream) == 270

        # Duplicate tag where first value is present keeps first value.
        dup_stream = {"tags": {"rotate": "90", "ROTATE": "180"}}
        assert extract_video_rotation_deg(dup_stream) == 90

    @pytest.mark.parametrize(
        "bad_stream",
        [
            "not-a-mapping",
            {"side_data_list": "not-a-sequence"},
            {"side_data_list": b"bytes"},
            {"side_data_list": ["not-a-mapping"]},
            {"side_data_list": [{"side_data_type": 123}]},
            {"side_data_list": [{"side_data_type": "Display Matrix\x00", "rotation": 90}]},
            {"side_data_list": [{"side_data_type": "Display Matrix", "rotation": 45}]},
            {"side_data_list": [{"side_data_type": "Display Matrix", "rotation": 90.02}]},
            {"side_data_list": [{"side_data_type": "Display Matrix", "rotation": True}]},
            {"side_data_list": [{"side_data_type": "Display Matrix", "rotation": float("nan")}]},
            {"side_data_list": [{"side_data_type": "Display Matrix", "rotation": float("inf")}]},
            {"side_data_list": [{"side_data_type": "Display Matrix", "rotation": 10**400}]},
            {"side_data_list": [{"side_data_type": "Display Matrix", "rotation": 1_000_000.0}]},
            {"side_data_list": [{"side_data_type": "Display Matrix", "rotation": "1e500"}]},
            {"side_data_list": [{"side_data_type": "Display Matrix", "rotation": "bogus"}]},
            {"side_data_list": [{"side_data_type": "Display Matrix", "rotation": "90\n"}]},
            {"side_data_list": [{"side_data_type": "Display Matrix", "rotation": ["90"]}]},
            {"tags": "not-a-mapping"},
            {"tags": {123: "90"}},
            {"tags": {"rotate\x00": "90"}},
            {"tags": {"rotate": "0" * 65}},
        ],
    )
    def test_invalid_rotation_inputs(self, bad_stream: Any) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            extract_video_rotation_deg(bad_stream)
        assert exc_info.value.code == "invalid_arguments"

    def test_effective_display_dimensions(self) -> None:
        assert effective_display_dimensions(1920, 1080, 0) == (1920, 1080)
        assert effective_display_dimensions(1920, 1080, 180) == (1920, 1080)
        assert effective_display_dimensions(1920, 1080, 90) == (1080, 1920)
        assert effective_display_dimensions(1920, 1080, 270) == (1080, 1920)

    @pytest.mark.parametrize(
        ("w", "h", "rot"),
        [
            (0, 1080, 0),
            (1920, 0, 0),
            (-1920, 1080, 0),
            (True, 1080, 0),
            (1920, False, 0),
            ("1920", 1080, 0),
            (1920, 1080, 45),
            (1920, 1080, True),
            (1920, 1080, "90"),
            (1920, 1080, [90]),
        ],
    )
    def test_effective_display_dimensions_invalid(self, w: Any, h: Any, rot: Any) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            effective_display_dimensions(w, h, rot)
        assert exc_info.value.code == "invalid_arguments"


class TestClassifyFrameRate:
    def test_cfr_exact_and_within_tolerance(self) -> None:
        res = classify_frame_rate(
            r_frame_rate="30000/1001",
            avg_frame_rate="30000/1001",
            nb_frames="300",
            duration_sec="10.01",
        )
        assert isinstance(res, FrameRateClassification)
        assert res.is_vfr is False
        assert res.requires_cfr_normalize is False
        assert res.reason == "cfr"
        assert res.nominal_fps == pytest.approx(30000 / 1001)
        assert res.to_dict()["reason"] == "cfr"

        # 29.97 vs 30.0 is ~0.1% (< 1%) -> stays CFR.
        ntsc = classify_frame_rate(r_frame_rate="30/1", avg_frame_rate="30000/1001")
        assert ntsc.is_vfr is False
        assert ntsc.reason == "cfr"

    def test_cfr_single_source_fallbacks(self) -> None:
        # r_frame_rate only
        r_only = classify_frame_rate(r_frame_rate="24/1", avg_frame_rate="0/0")
        assert r_only.is_vfr is False
        assert r_only.nominal_fps == 24.0
        assert r_only.avg_frame_rate is None

        # avg_frame_rate only
        avg_only = classify_frame_rate(r_frame_rate=None, avg_frame_rate="25/1")
        assert avg_only.is_vfr is False
        assert avg_only.nominal_fps == 25.0
        assert avg_only.r_frame_rate is None

        # derived_fps only
        derived_only = classify_frame_rate(
            r_frame_rate="0/0",
            avg_frame_rate=None,
            nb_frames=240,
            duration_sec=10.0,
        )
        assert derived_only.is_vfr is False
        assert derived_only.nominal_fps == 24.0

    def test_vfr_timebase_exceeds_cfr_ceiling(self) -> None:
        # Prefers avg_fps when <= ceiling
        iphone = classify_frame_rate(r_frame_rate="600/1", avg_frame_rate="2997/100")
        assert iphone.is_vfr is True
        assert iphone.requires_cfr_normalize is True
        assert iphone.nominal_fps == pytest.approx(29.97)
        assert iphone.reason == "timebase_exceeds_cfr_ceiling"

        # Falls back to derived_fps when avg_fps is absent or above ceiling
        derived_fb = classify_frame_rate(
            r_frame_rate="90000/1",
            avg_frame_rate="600/1",
            nb_frames="300",
            duration_sec="10.0",
        )
        assert derived_fb.is_vfr is True
        assert derived_fb.nominal_fps == pytest.approx(30.0)
        assert derived_fb.reason == "timebase_exceeds_cfr_ceiling"

        # Falls back to r_fps when neither avg_fps nor derived_fps is <= ceiling
        r_fb = classify_frame_rate(
            r_frame_rate="600/1",
            avg_frame_rate="0/0",
            nb_frames=3000,
            duration_sec=10.0,
        )
        assert r_fb.is_vfr is True
        assert r_fb.nominal_fps == 600.0
        assert r_fb.reason == "timebase_exceeds_cfr_ceiling"

    def test_vfr_avg_and_r_diverged(self) -> None:
        res = classify_frame_rate(r_frame_rate="30/1", avg_frame_rate="285/10")
        assert res.is_vfr is True
        assert res.requires_cfr_normalize is True
        assert res.nominal_fps == pytest.approx(28.5)
        assert res.reason == "avg_r_frame_rate_diverged"

    def test_vfr_nb_frames_duration_diverged(self) -> None:
        # Using avg_fps as reference
        res = classify_frame_rate(
            r_frame_rate="30/1",
            avg_frame_rate="30/1",
            nb_frames=250,
            duration_sec=10.0,
        )
        assert res.is_vfr is True
        assert res.nominal_fps == pytest.approx(25.0)
        assert res.reason == "nb_frames_duration_diverged"

        # Using r_fps as reference when avg_fps is None
        res_r = classify_frame_rate(
            r_frame_rate="30/1",
            avg_frame_rate="0/0",
            nb_frames="250",
            duration_sec="10.0",
        )
        assert res_r.is_vfr is True
        assert res_r.nominal_fps == pytest.approx(25.0)
        assert res_r.reason == "nb_frames_duration_diverged"

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"r_frame_rate": "0/0", "avg_frame_rate": None},
            {"r_frame_rate": None, "avg_frame_rate": None, "nb_frames": 300},
            {"r_frame_rate": None, "avg_frame_rate": None, "duration_sec": 10.0},
            {"r_frame_rate": "30/1", "avg_frame_rate": "30/1", "nb_frames": 0},
            {"r_frame_rate": "30/1", "avg_frame_rate": "30/1", "nb_frames": True},
            {"r_frame_rate": "30/1", "avg_frame_rate": "30/1", "nb_frames": "30\n"},
            {"r_frame_rate": "30/1", "avg_frame_rate": "30/1", "nb_frames": "-5"},
            {"r_frame_rate": "30/1", "avg_frame_rate": "30/1", "duration_sec": 0.0},
            {"r_frame_rate": "30/1", "avg_frame_rate": "30/1", "duration_sec": -1.0},
            {"r_frame_rate": "30/1", "avg_frame_rate": "30/1", "duration_sec": float("nan")},
            {
                "r_frame_rate": "30/1",
                "avg_frame_rate": "30/1",
                "nb_frames": 1000,
                "duration_sec": 1e-308,
            },
        ],
    )
    def test_invalid_frame_rate_inputs(self, kwargs: dict[str, Any]) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            classify_frame_rate(**kwargs)
        assert exc_info.value.code == "invalid_arguments"


class TestClassifyColorProfile:
    def test_sdr_8bit_and_empty_stream(self) -> None:
        sdr = classify_color_profile(
            {
                "pix_fmt": "YUV420P",
                "color_transfer": "bt709",
                "color_primaries": "bt709",
                "color_space": "bt709",
            }
        )
        assert isinstance(sdr, ColorProfile)
        assert sdr.pix_fmt == "yuv420p"
        assert sdr.is_10bit is False
        assert sdr.hdr_kind == "sdr"
        assert sdr.requires_tonemap_for_proxy is False
        assert sdr.to_dict()["hdr_kind"] == "sdr"

        empty = classify_color_profile({"pix_fmt": "   "})
        assert empty.pix_fmt is None
        assert empty.is_10bit is False
        assert empty.hdr_kind == "sdr"

    @pytest.mark.parametrize(
        "pix_fmt",
        [
            "p010le",
            "yuv420p10le",
            "yuv422p10be",
            "yuv444p12le",
            "yuv420p12be",
            "gray16le",
            "gray16be",
            "gbrp10",
            "yuv420p10",
            "yuv422p10",
            "yuv444p10",
        ],
    )
    def test_high_bit_depth_detection(self, pix_fmt: str) -> None:
        profile = classify_color_profile({"pix_fmt": pix_fmt})
        assert profile.is_10bit is True

    def test_hdr_classifications_and_precedence(self) -> None:
        pq = classify_color_profile(
            {
                "pix_fmt": "yuv420p10le",
                "color_transfer": "SMPTE2084",
                "color_primaries": "bt2020",
                "color_space": "bt2020nc",
            }
        )
        assert pq.hdr_kind == "hdr10_pq"
        assert pq.is_10bit is True
        assert pq.requires_tonemap_for_proxy is True

        hlg = classify_color_profile(
            {
                "pix_fmt": "p010le",
                "color_transfer": "arib-std-b67",
                "side_data_list": [{"side_data_type": "Display Matrix"}],
            }
        )
        assert hlg.hdr_kind == "hlg"
        assert hlg.requires_tonemap_for_proxy is True

        # Dolby Vision side data wins over HLG/PQ transfer.
        dovi = classify_color_profile(
            {
                "pix_fmt": "yuv420p10le",
                "color_transfer": "arib-std-b67",
                "side_data_list": [
                    {"side_data_type": None},
                    {"side_data_type": "DOVI configuration record"},
                ],
            }
        )
        assert dovi.hdr_kind == "dolby_vision"
        assert dovi.requires_tonemap_for_proxy is True

        dv_text = classify_color_profile(
            {
                "side_data_list": [{"side_data_type": "Dolby Vision RPU Data"}],
            }
        )
        assert dv_text.hdr_kind == "dolby_vision"

    @pytest.mark.parametrize(
        "bad_stream",
        [
            [],
            {"pix_fmt": 10},
            {"pix_fmt": "yuv420p\x00"},
            {"color_transfer": ["bt709"]},
            {"side_data_list": "bad"},
        ],
    )
    def test_color_profile_invalid_inputs(self, bad_stream: Any) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            classify_color_profile(bad_stream)
        assert exc_info.value.code == "invalid_arguments"


class TestTimecodeAndCameraTags:
    def test_timecode_priority_and_drop_frame(self) -> None:
        v_stream = {"tags": {"Timecode": " 01:02:03;29 "}}
        fmt = {"tags": {"timecode": "00:00:00:00"}}
        tmcd = {
            "codec_type": "data",
            "codec_tag_string": "tmcd",
            "tags": {"timecode": "10:00:00:00"},
        }

        tc1 = extract_probe_timecode(v_stream, fmt=fmt, streams=[tmcd])
        assert tc1 == ProbeTimecode(value="01:02:03;29", drop_frame=True, source="video_stream")
        assert tc1.to_dict() == {
            "value": "01:02:03;29",
            "drop_frame": True,
            "source": "video_stream",
        }

        tc2 = extract_probe_timecode({}, fmt=fmt, streams=[tmcd])
        assert tc2 == ProbeTimecode(value="00:00:00:00", drop_frame=False, source="format")

        non_tmcd = {
            "codec_type": "data",
            "codec_name": "bin_data",
            "tags": {"timecode": "02:00:00:00"},
        }
        empty_tmcd = {"codec_type": "data", "codec_name": "tmcd", "tags": {}}
        audio = {"codec_type": "audio", "tags": {"timecode": "03:00:00:00"}}
        tc3 = extract_probe_timecode({}, fmt={}, streams=[audio, non_tmcd, empty_tmcd, tmcd])
        assert tc3 == ProbeTimecode(value="10:00:00:00", drop_frame=False, source="tmcd_stream")

        # Match tmcd by codec_name alone when codec_tag_string is absent.
        tmcd_by_name = {
            "codec_type": "data",
            "codec_name": "tmcd",
            "tags": {"timecode": "23:59:59;00"},
        }
        tc4 = extract_probe_timecode({}, streams=[tmcd_by_name])
        assert tc4 == ProbeTimecode(value="23:59:59;00", drop_frame=True, source="tmcd_stream")

        # Absent everywhere -> None
        assert extract_probe_timecode({}, fmt={}, streams=[audio, empty_tmcd]) is None

    @pytest.mark.parametrize(
        "bad_tc",
        [
            "",
            "   ",
            12345678,
            ["01:02:03:04"],
            "01:02:03:04\n",
            "01:02:03:04\x80",
            "24:00:00:00",
            "01:60:00:00",
            "01:02:60:00",
            "01:02:03:60",
            "01-02-03-04",
            "\u0660\u0661:\u0660\u0662:\u0660\u0663:\u0660\u0664",
        ],
    )
    def test_invalid_timecode_rejected(self, bad_tc: Any) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            extract_probe_timecode({"tags": {"timecode": bad_tc}})
        assert exc_info.value.code == "invalid_arguments"

    def test_camera_tags_lookup_and_priority(self) -> None:
        v_stream = {
            "tags": {
                "creation_time": "2026-05-01T21:30:00.000000Z",
                "MAKE": "  ",
                "software": "StreamSW",
            }
        }
        fmt = {
            "tags": {
                "com.apple.quicktime.creationdate": "2026-05-01T14:30:00-0700",
                "com.apple.quicktime.make": "Apple",
                "com.apple.quicktime.model": "iPhone 15 Pro",
                "encoder": "Lavf61.1.100",
            }
        }
        tags = extract_camera_tags(v_stream, fmt=fmt)
        assert tags == CameraTags(
            creation_time="2026-05-01T14:30:00-0700",
            make="Apple",
            model="iPhone 15 Pro",
            encoder="Lavf61.1.100",
        )
        assert tags.to_dict()["model"] == "iPhone 15 Pro"

        # Empty tags -> all None
        empty = extract_camera_tags({})
        assert empty == CameraTags(creation_time=None, make=None, model=None, encoder=None)

        # Whitespace-only higher-priority tag falls through to next candidate.
        fallback = extract_camera_tags(
            {"tags": {"com.apple.quicktime.make": "   "}},
            fmt={"tags": {"manufacturer": "Sony", "camera_model_name": "FX3"}},
        )
        assert fallback == CameraTags(
            creation_time=None,
            make="Sony",
            model="FX3",
            encoder=None,
        )

    def test_camera_tags_rejects_bad_values(self) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            extract_camera_tags({"tags": {"make": "Sony\x07"}})
        assert exc_info.value.code == "invalid_arguments"

        with pytest.raises(CodedValueError) as exc_info:
            extract_camera_tags({"tags": {"model": ["FX3"]}})
        assert exc_info.value.code == "invalid_arguments"


class TestParseVideoProbePayload:
    def test_full_iphone_vfr_hdr_rotated_payload_with_attached_pic(self) -> None:
        payload = {
            "streams": [
                {
                    "index": 0,
                    "codec_type": "video",
                    "codec_name": "mjpeg",
                    "width": 600,
                    "height": 600,
                    "disposition": {"attached_pic": 1},
                },
                _make_video_stream(
                    index=1,
                    codec_name="HEVC",
                    codec_tag_string="HVC1",
                    width=3840,
                    height=2160,
                    pix_fmt="yuv420p10le",
                    color_transfer="arib-std-b67",
                    color_primaries="bt2020",
                    color_space="bt2020nc",
                    r_frame_rate="600/1",
                    avg_frame_rate="30000/1001",
                    nb_frames="3596",
                    duration=None,
                    start_time=None,
                    disposition={"attached_pic": 0},
                    side_data_list=[
                        {"side_data_type": "Display Matrix", "rotation": -90},
                        {"side_data_type": "DOVI configuration record"},
                    ],
                ),
                _make_audio_stream(index=2, sample_rate="48000", channels=2),
                _make_audio_stream(
                    index=3,
                    codec_name="pcm_s24le",
                    sample_rate=48000,
                    channels="1",
                    channel_layout="mono",
                    duration=None,
                    start_time=None,
                ),
                {
                    "index": 4,
                    "codec_type": "data",
                    "codec_tag_string": "tmcd",
                    "tags": {"timecode": "01:15:30;00"},
                },
            ],
            "format": {
                "duration": "120.0",
                "start_time": "0.0",
                "tags": {
                    "com.apple.quicktime.make": "Apple",
                    "com.apple.quicktime.model": "iPhone 16 Pro",
                    "com.apple.quicktime.creationdate": "2026-06-01T10:00:00-0700",
                    "com.apple.quicktime.software": "18.1",
                },
            },
        }

        meta = parse_video_probe_payload(payload)
        assert isinstance(meta, VideoProbeMetadata)
        assert meta.video_stream_index == 1
        assert meta.codec_name == "hevc"
        assert meta.codec_tag == "hvc1"
        assert (meta.coded_width, meta.coded_height) == (3840, 2160)
        assert meta.rotation_deg == 270
        assert (meta.display_width, meta.display_height) == (2160, 3840)
        assert meta.duration_sec == 120.0
        assert meta.start_time_sec == 0.0
        assert meta.frame_rate.is_vfr is True
        assert meta.frame_rate.reason == "timebase_exceeds_cfr_ceiling"
        assert meta.color.is_10bit is True
        assert meta.color.hdr_kind == "dolby_vision"
        assert meta.color.requires_tonemap_for_proxy is True
        assert meta.timecode == ProbeTimecode(
            value="01:15:30;00",
            drop_frame=True,
            source="tmcd_stream",
        )
        assert meta.camera_tags.make == "Apple"
        assert meta.camera_tags.model == "iPhone 16 Pro"
        assert meta.camera_tags.encoder == "18.1"
        assert len(meta.audio_streams) == 2
        assert meta.audio_streams[0] == AudioStreamInfo(
            stream_index=2,
            codec_name="aac",
            sample_rate=48000,
            channels=2,
            channel_layout="stereo",
            duration_sec=120.0,
            start_time_sec=-0.02322,
        )
        assert meta.has_sync_audio is True

        # JSON serialization roundtrip works cleanly.
        as_dict = meta.to_dict()
        dumped = json.loads(json.dumps(as_dict))
        assert dumped["video_stream_index"] == 1
        assert dumped["timecode"]["source"] == "tmcd_stream"
        assert len(dumped["audio_streams"]) == 2

    def test_a_matroska_picture_that_ends_before_the_sound(self) -> None:
        stream = _make_video_stream(duration=None, start_time="0.0")
        stream["tags"] = {"DURATION": "00:01:06.500000000"}
        fmt = {"duration": "90.0", "start_time": "2.0"}
        meta = parse_video_probe_payload({"streams": [stream], "format": fmt})
        assert meta.duration_sec == pytest.approx(64.5)
        fmt["start_time"] = "-0.023"
        meta = parse_video_probe_payload({"streams": [stream], "format": fmt})
        assert meta.duration_sec == pytest.approx(66.523)
        # mkvmerge writes how long the picture is.
        stream.update(start_time="3.0")
        stream["tags"]["_STATISTICS_WRITING_APP"] = "mkvmerge v90.0 ('X') 64-bit"
        meta = parse_video_probe_payload({"streams": [stream], "format": fmt})
        assert meta.duration_sec == pytest.approx(69.523)
        # FFmpeg keeps that name when it writes the file again.
        rewritten = {**fmt, "tags": {"ENCODER": "Lavf62.3.100"}}
        meta = parse_video_probe_payload({"streams": [stream], "format": rewritten})
        assert meta.duration_sec == pytest.approx(66.523)
        fmt["start_time"] = "0.0"
        for tag in ("n/a", 5, "00:00:00.0", "09:00:00.0"):
            stream["tags"] = {"DURATION": tag}
            meta = parse_video_probe_payload({"streams": [stream], "format": fmt})
            assert meta.duration_sec == 90.0

    def test_video_only_and_zero_audio_metadata(self) -> None:
        # Minimal payload without format, stream index, or audio streams
        stream = _make_video_stream(duration=None, start_time=None, disposition={})
        stream.pop("index")
        meta = parse_video_probe_payload({"streams": [stream]})
        assert meta.video_stream_index == 0
        assert meta.duration_sec is None
        assert meta.start_time_sec is None
        assert meta.timecode is None
        assert meta.audio_streams == ()
        assert meta.has_sync_audio is False
        assert meta.to_dict()["timecode"] is None

        # Audio stream with 0 sample_rate / None channels -> has_sync_audio is False
        no_sync = parse_video_probe_payload(
            {
                "streams": [
                    _make_video_stream(),
                    {"codec_type": "audio", "codec_name": "aac", "sample_rate": 0, "channels": 2},
                    {"codec_type": "audio", "codec_name": "aac", "sample_rate": 48000},
                ]
            }
        )
        assert len(no_sync.audio_streams) == 2
        assert no_sync.audio_streams[0].stream_index == 1
        assert no_sync.has_sync_audio is False

    @pytest.mark.parametrize("raw_codec", sorted(UNSUPPORTED_RAW_CODECS))
    def test_raw_codec_name_refused(self, raw_codec: str) -> None:
        payload = {"streams": [_make_video_stream(codec_name=raw_codec.upper())]}
        with pytest.raises(CodedValueError) as exc_info:
            parse_video_probe_payload(payload)
        assert exc_info.value.code == "unsupported_codec"
        assert str(exc_info.value) == RAW_REFUSAL_MESSAGE

    @pytest.mark.parametrize("raw_tag", sorted(UNSUPPORTED_RAW_CODEC_TAGS))
    def test_raw_codec_tag_refused(self, raw_tag: str) -> None:
        payload = {
            "streams": [_make_video_stream(codec_name="prores", codec_tag_string=raw_tag.upper())]
        }
        with pytest.raises(CodedValueError) as exc_info:
            parse_video_probe_payload(payload)
        assert exc_info.value.code == "unsupported_codec"
        assert str(exc_info.value) == RAW_REFUSAL_MESSAGE

    @pytest.mark.parametrize(
        "bad_payload",
        [
            "not-a-mapping",
            {"streams": None},
            {"streams": "not-a-sequence"},
            {"streams": []},
            {"streams": ["not-a-mapping"]},
            {"streams": [_make_video_stream()], "format": "not-a-mapping"},
            {"streams": [_make_audio_stream()]},
            {
                "streams": [
                    _make_video_stream(disposition={"attached_pic": 1}),
                ]
            },
            {"streams": [_make_video_stream(disposition="bad")]},
            {"streams": [_make_video_stream(disposition={"attached_pic": True})]},
            {"streams": [_make_video_stream(codec_name=None)]},
            {"streams": [_make_video_stream(codec_name=["h264"])]},
            {"streams": [_make_video_stream(codec_tag_string=["avc1"])]},
            {"streams": [_make_video_stream(index=-1)]},
            {"streams": [_make_video_stream(index=True)]},
            {"streams": [_make_video_stream(), {"codec_type": "audio"}]},
            {
                "streams": [
                    _make_video_stream(),
                    _make_audio_stream(sample_rate=-48000),
                ]
            },
            {"streams": [_make_video_stream(nb_frames=10**400, duration="1.0")]},
        ],
    )
    def test_invalid_payloads_rejected(self, bad_payload: Any) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            parse_video_probe_payload(bad_payload)
        assert exc_info.value.code == "invalid_arguments"
