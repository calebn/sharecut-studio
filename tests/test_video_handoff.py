"""Deterministic unit tests for pure OTIO and FCPXML v1.11 timeline hand-off engine."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import pytest

from podcast_mcp.engines.video_handoff import (
    HandoffClip,
    HandoffMarker,
    HandoffMediaAsset,
    HandoffTimelineSpec,
    HandoffVideoTrack,
    build_otio_dict,
    handoff_digest,
    render_fcpxml,
    render_otio,
    resolve_media_uri,
)
from podcast_mcp.util.coded_error import CodedValueError


def _sample_spec(
    *,
    frame_rate: Fraction = Fraction(30000, 1001),
    duration_sec: float = 12.0,
) -> HandoffTimelineSpec:
    cam_a = HandoffMediaAsset(
        asset_id="cam-a",
        name="Host Cam A",
        media_uri="/media/Episode 01/Host Cam #1.mov",
        duration_sec=30.0,
        frame_rate=frame_rate,
        width=3840,
        height=2160,
        has_video=True,
        has_audio=True,
        quick_fp="qfp-host-a",
    )
    master_wav = HandoffMediaAsset(
        asset_id="master-audio",
        name="Mastered Mix",
        media_uri="/media/Episode 01/mastered.wav",
        duration_sec=30.0,
        frame_rate=Fraction(48000, 1),
        width=0,
        height=0,
        has_video=False,
        has_audio=True,
        audio_channels=2,
        audio_sample_rate=48000,
    )
    # Leave a leading gap [0, 1.0), middle gap [5.0, 6.0), and trailing gap [10.0, 12.0).
    vclips = (
        HandoffClip(
            clip_id="v1",
            name="Shot 1",
            asset_id="cam-a",
            timeline_start_sec=1.0,
            duration_sec=4.0,
            source_start_sec=2.0,
            media_kind="video",
            camera_id="cam-a",
            layout="single",
            speaker="Host",
            metadata={"shot_origin": "auto"},
        ),
        HandoffClip(
            clip_id="v2",
            name="Shot 2",
            asset_id="cam-a",
            timeline_start_sec=6.0,
            duration_sec=4.0,
            source_start_sec=8.0,
            media_kind="video",
            camera_id="cam-a",
        ),
    )
    aclips = (
        HandoffClip(
            clip_id="a1",
            name="Mastered Dialogue",
            asset_id="master-audio",
            timeline_start_sec=0.0,
            duration_sec=duration_sec,
            source_start_sec=0.0,
            media_kind="audio",
        ),
    )
    markers = (
        HandoffMarker(
            name="Chapter 1",
            timeline_start_sec=1.5,
            duration_sec=0.5,
            color="BLUE",
            comment="Intro start",
        ),
    )
    return HandoffTimelineSpec(
        title="Episode 01 Hand-off",
        frame_rate=frame_rate,
        width=3840,
        height=2160,
        duration_sec=duration_sec,
        assets=(cam_a, master_wav),
        video_clips=vclips,
        audio_clips=aclips,
        markers=markers,
    )


@pytest.mark.parametrize(
    ("rate", "expected_frame_dur", "expected_tc", "expected_name"),
    [
        (Fraction(24, 1), "1/24s", "NDF", "24"),
        (Fraction(25, 1), "1/25s", "NDF", "25"),
        (Fraction(30, 1), "1/30s", "NDF", "30"),
        (Fraction(24000, 1001), "1001/24000s", "NDF", "2398"),
        (Fraction(30000, 1001), "1001/30000s", "DF", "2997"),
        (Fraction(60000, 1001), "1001/60000s", "DF", "5994"),
        (Fraction(50, 1), "1/50s", "NDF", "50"),
        (Fraction(60, 1), "1/60s", "NDF", "60"),
    ],
)
def test_rational_frame_rates_and_gap_conservation(
    rate: Fraction, expected_frame_dur: str, expected_tc: str, expected_name: str
) -> None:
    spec = _sample_spec(frame_rate=rate, duration_sec=12.0)

    otio = build_otio_dict(spec)
    assert otio["OTIO_SCHEMA"] == "Timeline.1"
    vtrack = otio["tracks"]["children"][0]
    atrack = otio["tracks"]["children"][1]
    assert vtrack["kind"] == "Video"
    assert atrack["kind"] == "Audio"

    # Leading gap, v1, middle gap, v2, trailing gap -> 5 children summing to exact timeline frames.
    assert [c["OTIO_SCHEMA"] for c in vtrack["children"]] == [
        "Gap.1",
        "Clip.1",
        "Gap.1",
        "Clip.1",
        "Gap.1",
    ]
    total_v_sec = Fraction(0)
    for child in vtrack["children"]:
        sr = child["source_range"]
        child_rate = (
            Fraction(str(sr["duration"]["rate"]))
            if isinstance(sr["duration"]["rate"], int)
            else rate
        )
        if child["OTIO_SCHEMA"] == "Gap.1":
            total_v_sec += Fraction(round(sr["duration"]["value"]), 1) / rate
        else:
            # Verify Clip.1 ExternalReference & source_range
            assert child["media_reference"]["OTIO_SCHEMA"] == "ExternalReference.1"
            assert child["media_reference"]["target_url"].startswith("file:///")
            total_v_sec += Fraction(round(sr["duration"]["value"]), 1) / child_rate
    assert round(float(total_v_sec * rate)) == round(12.0 * float(rate))

    xml_text = render_fcpxml(spec)
    assert xml_text.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n')
    root = ET.fromstring(xml_text)
    assert root.tag == "fcpxml"
    assert root.attrib["version"] == "1.11"
    fmt_el = root.find("./resources/format")
    assert fmt_el is not None
    assert fmt_el.attrib["frameDuration"] == expected_frame_dur
    assert fmt_el.attrib["name"].rpartition("p")[2] == expected_name
    seq_el = root.find("./library/event/project/sequence")
    assert seq_el is not None
    assert seq_el.attrib["tcFormat"] == expected_tc


def test_otio_schema_and_fcpxml_structure_details(tmp_path: Path) -> None:
    clip_path = tmp_path / "Cam A #take 1.mov"
    spec = HandoffTimelineSpec(
        title="Show Finale",
        frame_rate=Fraction(30, 1),
        width=1920,
        height=1080,
        duration_sec=10.0,
        assets=(
            HandoffMediaAsset(
                asset_id="cam-a",
                name="Cam A",
                media_uri=str(clip_path),
                duration_sec=20.0,
                frame_rate=Fraction(30, 1),
                start_tc_sec=1.0,
                quick_fp="abc123",
            ),
            HandoffMediaAsset(
                asset_id="master",
                name="Master WAV",
                media_uri="file:///audio/mastered.wav",
                duration_sec=20.0,
                frame_rate=Fraction(48000, 1),
                width=0,
                height=0,
                has_video=False,
                has_audio=True,
            ),
        ),
        video_clips=(
            HandoffClip(
                clip_id="vc1",
                name="Opening",
                asset_id="cam-a",
                timeline_start_sec=0.0,
                duration_sec=10.0,
                source_start_sec=2.0,
                media_kind="video",
                camera_id="cam-a",
                layout="single",
                speaker="Alice",
                metadata={"note": "clean"},
            ),
        ),
        audio_clips=(
            HandoffClip(
                clip_id="ac1",
                name="mastered.wav",
                asset_id="master",
                timeline_start_sec=2.0,
                duration_sec=8.0,
                source_start_sec=1.0,
                media_kind="audio",
            ),
        ),
        markers=(
            HandoffMarker(
                name="Highlight",
                timeline_start_sec=3.0,
                duration_sec=1.0,
                color="RED",
                comment="Great point",
            ),
        ),
    )

    otio_str = render_otio(spec)
    parsed = json.loads(otio_str)
    vclip = parsed["tracks"]["children"][0]["children"][0]
    assert vclip["OTIO_SCHEMA"] == "Clip.1"
    assert vclip["source_range"]["start_time"]["value"] == 90.0
    assert vclip["media_reference"]["available_range"]["start_time"]["value"] == 30.0
    assert "%20" in vclip["media_reference"]["target_url"]
    assert "%23" in vclip["media_reference"]["target_url"]
    assert vclip["metadata"]["quick_fp"] == "abc123"
    assert vclip["metadata"]["speaker"] == "Alice"
    assert vclip["metadata"]["custom"] == {"note": "clean"}
    marker = parsed["tracks"]["children"][0]["markers"][0]
    assert marker["OTIO_SCHEMA"] == "Marker.2"
    assert marker["color"] == "RED"
    assert marker["comment"] == "Great point"

    # Audio track should have leading 2s gap + 8s audio clip = 10s (48000Hz source_range -> 384000 samples).
    atrack = parsed["tracks"]["children"][1]["children"]
    assert [c["OTIO_SCHEMA"] for c in atrack] == ["Gap.1", "Clip.1"]
    assert atrack[0]["source_range"]["duration"]["value"] == 60.0
    assert atrack[1]["source_range"]["start_time"] == {
        "OTIO_SCHEMA": "RationalTime.1",
        "value": 48000.0,
        "rate": 48000.0,
    }
    assert atrack[1]["source_range"]["duration"] == {
        "OTIO_SCHEMA": "RationalTime.1",
        "value": 384000.0,
        "rate": 48000.0,
    }

    xml_str = render_fcpxml(spec)
    root = ET.fromstring(xml_str)
    spine_clip = root.find("./library/event/project/sequence/spine/asset-clip")
    assert spine_clip is not None
    assert spine_clip.attrib["offset"] == "0s"
    assert spine_clip.attrib["start"] == "3s"
    assert spine_clip.attrib["duration"] == "10s"
    attached_audio = spine_clip.find("./asset-clip[@lane='-1']")
    assert attached_audio is not None
    # Parent local start=3s + (audio timeline_start=2s - parent timeline_start=0s) => offset=5s
    assert attached_audio.attrib["offset"] == "5s"
    assert attached_audio.attrib["duration"] == "8s"
    # Only the mix is heard, and the camera's own sound when there is none.
    assert spine_clip.attrib["srcEnable"] == "video"
    assert "srcEnable" not in attached_audio.attrib
    assert "srcEnable" not in render_fcpxml(replace(spec, audio_clips=()))
    fcp_marker = spine_clip.find("./marker")
    assert fcp_marker is not None
    assert fcp_marker.attrib["value"] == "Highlight"
    assert fcp_marker.attrib["start"] == "6s"
    assert fcp_marker.attrib["duration"] == "1s"
    assert fcp_marker.attrib["note"] == "Great point"


def test_determinism_digest_and_xml_sanitization() -> None:
    spec1 = _sample_spec()
    spec2 = _sample_spec()
    assert render_otio(spec1) == render_otio(spec2)
    assert render_fcpxml(spec1) == render_fcpxml(spec2)
    assert handoff_digest(spec1, "otio") == handoff_digest(spec2, "otio")
    assert handoff_digest(spec1, "fcpxml") == handoff_digest(spec2, "fcpxml")
    assert handoff_digest(spec1, "otio") != handoff_digest(spec1, "fcpxml")

    # Control chars stripped cleanly without corrupting XML.
    dirty = HandoffTimelineSpec(
        title="Ep\x00\x07 One",
        duration_sec=5.0,
        assets=(
            HandoffMediaAsset(
                asset_id="a1",
                name="Clip\x0bName",
                media_uri="/media/a1.mov",
                duration_sec=10.0,
            ),
        ),
        video_clips=(
            HandoffClip(
                clip_id="c1",
                name="V\x1fClip",
                asset_id="a1",
                timeline_start_sec=0.0,
                duration_sec=5.0,
            ),
        ),
        markers=(HandoffMarker(name="M\x081", timeline_start_sec=1.0, comment="bad\x0cctrl"),),
    )
    xml_out = render_fcpxml(dirty)
    root = ET.fromstring(xml_out)
    evt = root.find("./library/event")
    assert evt is not None and evt.attrib["name"] == "Ep One"
    assert "\x00" not in xml_out and "\x07" not in xml_out and "\x1f" not in xml_out


def test_validation_uri_security_overlap_and_bool_rejections() -> None:
    assert resolve_media_uri("C:\\media\\clip.mp4").startswith("file:///C:/")
    assert resolve_media_uri("file:///media/test/a.mov") == "file:///media/test/a.mov"
    assert (
        resolve_media_uri("file://localhost/media/test/a.mov")
        == "file://localhost/media/test/a.mov"
    )

    for bad_uri in (
        "javascript:alert(1)",
        "data:text/plain;base64,QQ==",
        "vbscript:x",
        "file://",
        "file://evil.example/share/a.mov",
        "file:///media/Host Cam #1.mov",
        "file:///media/a.mov?token=1",
        "C:relative\\clip.mp4",
        "/tmp/bad\x00.mov",
        "\n/tmp/bad.mov",
        "/tmp/bad\x7f.mov",
        "",
    ):
        with pytest.raises(CodedValueError) as exc:
            resolve_media_uri(bad_uri)
        assert exc.value.code == "invalid_arguments"

    with pytest.raises(CodedValueError):
        HandoffMediaAsset("a", "n", "/a.mov", duration_sec=True)
    with pytest.raises(CodedValueError):
        HandoffMediaAsset("a", "n", "/a.mov", duration_sec=float("nan"))
    with pytest.raises(CodedValueError):
        HandoffMediaAsset(
            "a", "n", "/a.wav", duration_sec=5.0, width=True, has_video=False, has_audio=True
        )
    with pytest.raises(CodedValueError):
        HandoffTimelineSpec("t", width=False, duration_sec=5.0)

    asset = HandoffMediaAsset(
        "a1", "Cam", "/a1.mov", duration_sec=10.0, has_video=True, has_audio=False
    )
    # Overlap on same track rejected
    overlap_spec = HandoffTimelineSpec(
        title="Overlap",
        duration_sec=10.0,
        assets=(asset,),
        video_clips=(
            HandoffClip("c1", "1", "a1", timeline_start_sec=0.0, duration_sec=4.0),
            HandoffClip("c2", "2", "a1", timeline_start_sec=3.0, duration_sec=4.0),
        ),
    )
    with pytest.raises(CodedValueError, match="Overlapping"):
        render_otio(overlap_spec)

    # Unknown asset rejected
    with pytest.raises(CodedValueError, match="unknown asset_id"):
        render_fcpxml(
            HandoffTimelineSpec(
                title="Missing Asset",
                duration_sec=5.0,
                assets=(asset,),
                video_clips=(
                    HandoffClip("c1", "1", "nope", timeline_start_sec=0.0, duration_sec=2.0),
                ),
            )
        )

    # Source overrun rejected
    with pytest.raises(CodedValueError, match="source window exceeds"):
        render_otio(
            HandoffTimelineSpec(
                title="Overrun",
                duration_sec=10.0,
                assets=(asset,),
                video_clips=(
                    HandoffClip(
                        "c1",
                        "1",
                        "a1",
                        timeline_start_sec=0.0,
                        duration_sec=6.0,
                        source_start_sec=5.0,
                    ),
                ),
            )
        )

    # Video-only asset on audio track rejected
    with pytest.raises(CodedValueError, match="video-only"):
        render_fcpxml(
            HandoffTimelineSpec(
                title="Wrong Kind",
                duration_sec=5.0,
                assets=(asset,),
                audio_clips=(
                    HandoffClip(
                        "a1c",
                        "1",
                        "a1",
                        timeline_start_sec=0.0,
                        duration_sec=2.0,
                        media_kind="audio",
                    ),
                ),
            )
        )


def test_fcpxml_names_the_stored_size_of_a_file_with_oblong_pixels() -> None:
    spec = _sample_spec()
    hdv = replace(spec.assets[0], width=1920, height=1080, oblong=(1440, 1080, Fraction(4, 3)))
    root = ET.fromstring(render_fcpxml(replace(spec, assets=(hdv, *spec.assets[1:]))))
    formats = {row.get("id"): row for row in root.iter("format")}
    (asset,) = (row for row in root.iter("asset") if row.get("format"))
    shown = formats[asset.get("format")]
    assert [shown.get(name) for name in ("width", "height", "paspH", "paspV")] == [
        "1440", "1080", "4", "3",
    ]  # fmt: skip
    assert formats["r1"].get("paspH") is None


def test_mixed_rate_otio_zero_drift_quantized_overrun_and_formats() -> None:
    # 1) 10x 0.6s B-roll cuts of 24fps asset on 30fps timeline stay exact (6.000s == A1) without -166.7ms drift.
    broll = HandoffMediaAsset(
        asset_id="broll-24",
        name="B-Roll 24p",
        media_uri="/media/broll_24p.mov",
        duration_sec=10.0,
        frame_rate=Fraction(24, 1),
        width=1280,
        height=720,
        has_video=True,
        has_audio=False,
        start_tc_sec=3600.0,
    )
    master = HandoffMediaAsset(
        asset_id="master-48k",
        name="Master 48k",
        media_uri="/media/master.wav",
        duration_sec=6.0,
        frame_rate=Fraction(48000, 1),
        width=0,
        height=0,
        has_video=False,
        has_audio=True,
        start_tc_sec=3600.0,
    )
    vclips = tuple(
        HandoffClip(
            clip_id=f"b{i}",
            name=f"B {i}",
            asset_id="broll-24",
            timeline_start_sec=i * 0.6,
            duration_sec=0.6,
            source_start_sec=i * 0.6,
            media_kind="video",
        )
        for i in range(10)
    )
    mixed_spec = HandoffTimelineSpec(
        title="Mixed Rate Sync",
        frame_rate=Fraction(30, 1),
        width=1920,
        height=1080,
        duration_sec=6.0,
        assets=(broll, master),
        video_clips=vclips,
        audio_clips=(
            HandoffClip("aud", "Master", "master-48k", 0.0, 6.0, 0.0, media_kind="audio"),
        ),
    )
    otio = build_otio_dict(mixed_spec)
    v_children = otio["tracks"]["children"][0]["children"]
    a_children = otio["tracks"]["children"][1]["children"]
    v_sec = sum(
        c["source_range"]["duration"]["value"] / c["source_range"]["duration"]["rate"]
        for c in v_children
    )
    a_sec = sum(
        c["source_range"]["duration"]["value"] / c["source_range"]["duration"]["rate"]
        for c in a_children
    )
    assert v_sec == pytest.approx(6.0, abs=1e-9)
    assert a_sec == pytest.approx(6.0, abs=1e-9)

    # FCPXML includes distinct <format> resource for 1280x720@24 and uses asset start_tc_sec (3600s) properly.
    root = ET.fromstring(render_fcpxml(mixed_spec))
    formats = root.findall("./resources/format")
    assert len(formats) == 2
    assert {f.attrib["width"] for f in formats} == {"1920", "1280"}
    first_clip = root.find("./library/event/project/sequence/spine/asset-clip")
    assert first_clip is not None and first_clip.attrib["start"] == "3600s"

    # 2) Quantized overrun: 12.0s 48kHz audio on 12.0s 30000/1001 timeline (360f = 12.012s > 12.000s) must fail.
    short_wav = HandoffMediaAsset(
        asset_id="short-wav",
        name="Short WAV",
        media_uri="/media/short.wav",
        duration_sec=12.0,
        frame_rate=Fraction(48000, 1),
        width=0,
        height=0,
        has_video=False,
        has_audio=True,
    )
    with pytest.raises(CodedValueError, match="source window exceeds"):
        render_otio(
            HandoffTimelineSpec(
                title="Quantized Overrun",
                frame_rate=Fraction(30000, 1001),
                duration_sec=12.0,
                assets=(short_wav,),
                audio_clips=(HandoffClip("s1", "S1", "short-wav", 0.0, 12.0, media_kind="audio"),),
            )
        )


def test_extra_video_tracks_sharecut_metadata_and_timed_lower_third_markers() -> None:
    cam_a = HandoffMediaAsset("cam-a", "Cam A", "/media/cam_a.mov", duration_sec=20.0)
    cam_b = HandoffMediaAsset("cam-b", "Cam B", "/media/cam_b.mov", duration_sec=20.0)
    still = HandoffMediaAsset(
        "badge",
        "Badge PNG",
        "/media/badge.png",
        duration_sec=20.0,
        has_video=True,
        has_audio=False,
    )
    master = HandoffMediaAsset(
        "master",
        "Master WAV",
        "/media/master.wav",
        duration_sec=20.0,
        frame_rate=Fraction(48000, 1),
        width=0,
        height=0,
        has_video=False,
        has_audio=True,
    )
    spec = HandoffTimelineSpec(
        title="Multi-Cam Overlays",
        frame_rate=Fraction(30, 1),
        duration_sec=10.0,
        assets=(cam_a, cam_b, still, master),
        video_clips=(
            HandoffClip(
                "s1",
                "Host Cam",
                "cam-a",
                timeline_start_sec=0.0,
                duration_sec=10.0,
                camera_id="cam-a",
                layout="split_2up",
                speaker="Alice",
                metadata={"framing_aspect": "16:9", "framing_zoom": 1.25},
            ),
        ),
        audio_clips=(HandoffClip("a1", "Master", "master", 0.0, 10.0, media_kind="audio"),),
        markers=(
            HandoffMarker(
                name="Lower Third: Alice",
                timeline_start_sec=1.5,
                duration_sec=2.0,
                color="CYAN",
                comment="Alice (t1)",
                metadata={"overlay_kind": "lower_third", "overlay_z": 5, "speaker": "Alice"},
            ),
        ),
        extra_video_tracks=(
            HandoffVideoTrack(
                name="V2",
                lane=1,
                clips=(
                    HandoffClip(
                        "s1__also_cam-b",
                        "Cam B",
                        "cam-b",
                        timeline_start_sec=0.0,
                        duration_sec=10.0,
                        camera_id="cam-b",
                        layout="split_2up",
                    ),
                ),
            ),
            HandoffVideoTrack(
                name="Overlay 1",
                lane=2,
                clips=(
                    HandoffClip(
                        "ov_badge",
                        "Badge",
                        "badge",
                        timeline_start_sec=2.0,
                        duration_sec=3.0,
                        metadata={"overlay_kind": "still", "overlay_z": 2},
                    ),
                ),
            ),
        ),
    )

    otio = build_otio_dict(spec)
    children = otio["tracks"]["children"]
    assert [(t["name"], t["kind"]) for t in children] == [
        ("V1", "Video"),
        ("V2", "Video"),
        ("Overlay 1", "Video"),
        ("A1", "Audio"),
    ]
    v1_clip = children[0]["children"][0]
    assert v1_clip["metadata"]["sharecut"] == {
        "camera_id": "cam-a",
        "layout": "split_2up",
        "framing_aspect": "16:9",
        "framing_zoom": 1.25,
    }
    ov_track = children[2]["children"]
    assert [c["OTIO_SCHEMA"] for c in ov_track] == ["Gap.1", "Clip.1", "Gap.1"]
    assert ov_track[1]["metadata"]["sharecut"] == {"overlay_kind": "still", "overlay_z": 2}
    marker = children[0]["markers"][0]
    assert marker["marked_range"]["duration"]["value"] == 60.0
    assert marker["metadata"]["sharecut"]["overlay_kind"] == "lower_third"

    xml_str = render_fcpxml(spec)
    root = ET.fromstring(xml_str.split("<!DOCTYPE fcpxml>\n", 1)[1])
    res_ids = {el.attrib["id"] for el in root.findall("./resources/asset")}
    all_clips = root.findall(".//asset-clip")
    assert all_clips and all(el.attrib["ref"] in res_ids for el in all_clips)
    spine_clip = root.find("./library/event/project/sequence/spine/asset-clip")
    assert spine_clip is not None
    child_tags = [el.tag for el in spine_clip]
    assert child_tags[-1] == "metadata"
    assert max(i for i, tag in enumerate(child_tags) if tag in ("asset-clip", "marker")) < (
        len(child_tags) - 1
    )
    assert root.find(".//asset-clip[@lane='1']") is not None
    ov_el = root.find(".//asset-clip[@lane='2']")
    assert ov_el is not None and ov_el.attrib["offset"] == "2s" and ov_el.attrib["duration"] == "3s"
    assert root.find(".//md[@key='sharecut.framing_zoom'][@value='1.25']") is not None
    assert root.find(".//md[@key='sharecut.overlay_kind'][@value='still']") is not None
    fcp_marker = root.find(".//marker[@value='Lower Third: Alice']")
    assert fcp_marker is not None
    assert fcp_marker.attrib["duration"] == "2s"
    assert fcp_marker.attrib["note"] == "Alice (t1)"

    with pytest.raises(CodedValueError):
        HandoffVideoTrack(name="BadLane", lane=0)
    with pytest.raises(CodedValueError, match="reserved"):
        build_otio_dict(
            HandoffTimelineSpec(
                title="Reserved",
                duration_sec=5.0,
                assets=(cam_a,),
                extra_video_tracks=(HandoffVideoTrack(name="V1", lane=1),),
            )
        )
    with pytest.raises(CodedValueError, match="Duplicate connected video lane"):
        build_otio_dict(
            HandoffTimelineSpec(
                title="DupLane",
                duration_sec=5.0,
                assets=(cam_a,),
                extra_video_tracks=(
                    HandoffVideoTrack(name="V2", lane=1),
                    HandoffVideoTrack(name="V3", lane=1),
                ),
            )
        )
    with pytest.raises(CodedValueError, match="Overlapping clip"):
        build_otio_dict(
            HandoffTimelineSpec(
                title="OverlapExtra",
                duration_sec=10.0,
                assets=(cam_b,),
                extra_video_tracks=(
                    HandoffVideoTrack(
                        name="V2",
                        lane=1,
                        clips=(
                            HandoffClip("e1", "E1", "cam-b", 0.0, 4.0),
                            HandoffClip("e2", "E2", "cam-b", 3.0, 4.0),
                        ),
                    ),
                ),
            )
        )
