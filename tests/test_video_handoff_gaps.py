"""Gap-closing tests for the OTIO and FCPXML hand-off engine validation and edge layouts."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import replace
from fractions import Fraction
from typing import Any

import pytest
from tests.test_video_handoff import _sample_spec

from podcast_mcp.engines.video_handoff import (
    HandoffClip,
    HandoffMarker,
    HandoffMediaAsset,
    HandoffTimelineSpec,
    build_otio_dict,
    handoff_digest,
    render_fcpxml,
    resolve_media_uri,
)
from podcast_mcp.util.coded_error import CodedValueError


def _asset(asset_id: str = "a", **overrides: Any) -> HandoffMediaAsset:
    fields: dict[str, Any] = {
        "asset_id": asset_id,
        "name": f"Asset {asset_id}",
        "media_uri": f"/media/{asset_id}.mov",
        "duration_sec": 30.0,
    }
    fields.update(overrides)
    return HandoffMediaAsset(**fields)


def _clip(clip_id: str = "c1", **overrides: Any) -> HandoffClip:
    fields: dict[str, Any] = {
        "clip_id": clip_id,
        "name": f"Clip {clip_id}",
        "asset_id": "a",
        "timeline_start_sec": 0.0,
        "duration_sec": 2.0,
    }
    fields.update(overrides)
    return HandoffClip(**fields)


def _spec(**overrides: Any) -> HandoffTimelineSpec:
    fields: dict[str, Any] = {
        "title": "Gap spec",
        "duration_sec": 4.0,
        "assets": (_asset(),),
        "video_clips": (_clip(),),
    }
    fields.update(overrides)
    return HandoffTimelineSpec(**fields)


def _invalid(match: str, build: Any) -> None:
    with pytest.raises(CodedValueError, match=match) as exc:
        build()
    assert exc.value.code == "invalid_arguments"


def test_text_and_rate_inputs_are_rejected_with_named_fields() -> None:
    _invalid("marker.name must be a string", lambda: HandoffMarker(name=5, timeline_start_sec=0.0))  # type: ignore[arg-type]
    _invalid(
        "marker.name must be non-empty", lambda: HandoffMarker(name="  ", timeline_start_sec=0)
    )
    _invalid("spec.frame_rate must be Fraction", lambda: _spec(frame_rate="30"))
    _invalid("spec.frame_rate must be finite", lambda: _spec(frame_rate=float("nan")))
    _invalid("spec.frame_rate must be > 0", lambda: _spec(frame_rate=0))
    _invalid("spec.frame_rate must be > 0", lambda: _spec(frame_rate=Fraction(-1, 2)))


def test_media_uri_type_and_host_rules() -> None:
    _invalid("string or Path", lambda: resolve_media_uri(5))  # type: ignore[arg-type]
    _invalid("requires a host", lambda: resolve_media_uri("https:///clip.mov"))
    assert resolve_media_uri("https://cdn.example.com/a/clip.mov") == (
        "https://cdn.example.com/a/clip.mov"
    )


def test_marker_and_clip_metadata_is_normalized() -> None:
    clip = _clip(
        metadata={
            "ratio": 1.5,
            "flag": True,
            "nothing": None,
            "count": 3,
            "obj": ("x", "\x00y"),
        }
    )
    assert clip.metadata == {
        "count": 3,
        "flag": True,
        "nothing": None,
        "obj": "('x', '\\x00y')",
        "ratio": 1.5,
    }
    _invalid("metadata\\[bad\\] must be finite", lambda: _clip(metadata={"bad": float("inf")}))


def test_asset_clip_and_spec_constructor_rules() -> None:
    _invalid(
        "video, audio, or both",
        lambda: _asset(has_video=False, has_audio=False, width=0, height=0),
    )
    _invalid("Unsupported media_kind", lambda: _clip(media_kind="subtitle"))
    audio_only = _asset("audio", has_video=False, width=0, height=0)
    assert (audio_only.width, audio_only.height) == (0, 0)
    video_only = _asset("silent", has_audio=False)
    assert (video_only.audio_channels, video_only.audio_sample_rate) == (0, 0)


def test_timeline_validation_failures() -> None:
    _invalid("Duplicate asset_id", lambda: build_otio_dict(_spec(assets=(_asset(), _asset()))))
    _invalid(
        "Duplicate clip_id",
        lambda: build_otio_dict(
            _spec(video_clips=(_clip("dup"), _clip("dup", timeline_start_sec=2.0)))
        ),
    )
    _invalid(
        "has kind 'audio' on video track",
        lambda: build_otio_dict(_spec(video_clips=(_clip(media_kind="audio"),))),
    )
    _invalid(
        "unknown asset_id",
        lambda: build_otio_dict(_spec(video_clips=(_clip(asset_id="missing"),))),
    )
    _invalid(
        "audio-only asset",
        lambda: build_otio_dict(
            _spec(assets=(_asset(has_video=False, width=0, height=0),), video_clips=(_clip(),))
        ),
    )
    _invalid(
        "video-only asset",
        lambda: build_otio_dict(
            _spec(
                assets=(_asset(has_audio=False),),
                video_clips=(),
                audio_clips=(_clip(media_kind="audio"),),
            )
        ),
    )
    _invalid(
        "rounds to 0 frames",
        lambda: build_otio_dict(_spec(video_clips=(_clip(duration_sec=0.001),))),
    )
    _invalid(
        "exceeds timeline duration",
        lambda: build_otio_dict(_spec(video_clips=(_clip(timeline_start_sec=3.0),))),
    )
    _invalid(
        "source window exceeds asset duration",
        lambda: build_otio_dict(_spec(video_clips=(_clip(source_start_sec=29.0),))),
    )
    _invalid(
        "Marker 'Late' exceeds timeline duration",
        lambda: build_otio_dict(
            _spec(markers=(HandoffMarker(name="Late", timeline_start_sec=3.9, duration_sec=1.0),))
        ),
    )


def test_unsupported_digest_format_is_rejected() -> None:
    _invalid("Unsupported hand-off format: 'edl'", lambda: handoff_digest(_sample_spec(), "edl"))  # type: ignore[arg-type]


def test_audio_only_timeline_has_no_lane_attachments_and_marker_without_note() -> None:
    spec = _spec(
        video_clips=(),
        audio_clips=(_clip(media_kind="audio", duration_sec=4.0),),
        markers=(HandoffMarker(name="Beat", timeline_start_sec=1.0),),
    )
    root = ET.fromstring(render_fcpxml(spec).split("<!DOCTYPE fcpxml>\n", 1)[1])
    spine = root.find(".//spine")
    assert spine is not None
    clips = spine.findall("asset-clip")
    assert len(clips) == 1
    assert clips[0].get("lane") is None
    assert clips[0].findall("asset-clip") == []
    marker = clips[0].find("marker")
    assert marker is not None
    assert marker.attrib == {"start": "1s", "duration": "0s", "value": "Beat"}


def test_empty_timeline_renders_without_spine_children() -> None:
    spec = replace(_spec(), duration_sec=0.0, video_clips=(), markers=())
    root = ET.fromstring(render_fcpxml(spec).split("<!DOCTYPE fcpxml>\n", 1)[1])
    spine = root.find(".//spine")
    assert spine is not None
    assert list(spine) == []
    assert root.find(".//sequence").get("duration") == "0s"  # type: ignore[union-attr]
