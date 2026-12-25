"""Pure OTIO (.otio) and Final Cut Pro XML v1.11 (.fcpxml) hand-off engine (VID-11)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from fractions import Fraction
from typing import Any

from podcast_mcp.engines._video_handoff_fcpxml import render_fcpxml
from podcast_mcp.engines._video_handoff_models import (
    HandoffClip,
    HandoffFormat,
    HandoffMarker,
    HandoffMediaAsset,
    HandoffTimelineSpec,
    HandoffVideoTrack,
    MediaKind,
    _fail,
    _sec_to_frames,
    _TrackSlot,
    _validate_and_grid,
    resolve_media_uri,
)

__all__ = [
    "HandoffClip",
    "HandoffFormat",
    "HandoffMarker",
    "HandoffMediaAsset",
    "HandoffTimelineSpec",
    "HandoffVideoTrack",
    "MediaKind",
    "build_otio_dict",
    "handoff_digest",
    "render_fcpxml",
    "render_otio",
    "resolve_media_uri",
]


def _otio_rational(value_frames: int | float, rate: Fraction) -> dict[str, Any]:
    return {"OTIO_SCHEMA": "RationalTime.1", "value": float(value_frames), "rate": float(rate)}


def _otio_range(
    start_frames: int | float, dur_frames: int | float, rate: Fraction
) -> dict[str, Any]:
    return {
        "OTIO_SCHEMA": "TimeRange.1",
        "start_time": _otio_rational(start_frames, rate),
        "duration": _otio_rational(dur_frames, rate),
    }


def _otio_sharecut_meta(clip: HandoffClip) -> dict[str, Any]:
    sc: dict[str, Any] = {}
    if clip.camera_id:
        sc["camera_id"] = clip.camera_id
    if clip.layout:
        sc["layout"] = clip.layout
    if clip.metadata:
        for k, v in clip.metadata.items():
            if k.startswith(("framing_", "overlay_")):
                sc[k] = v
    return sc


def _otio_clip_dict(
    slot: _TrackSlot, timeline_rate: Fraction, asset: HandoffMediaAsset
) -> dict[str, Any]:
    clip = slot.clip
    assert clip is not None
    a_rate = asset.frame_rate
    tc_f = _sec_to_frames(asset.start_tc_sec, a_rate)
    avail_dur_f = _sec_to_frames(asset.duration_sec, a_rate)
    src_start_abs_a = tc_f + _sec_to_frames(clip.source_start_sec, a_rate)
    src_dur_exact = Fraction(slot.duration_frames, 1) * a_rate / timeline_rate
    if src_dur_exact.denominator == 1:
        source_range = _otio_range(src_start_abs_a, src_dur_exact.numerator, a_rate)
    else:
        tl_start = Fraction(src_start_abs_a, 1) * timeline_rate / a_rate
        source_range = _otio_range(float(tl_start), slot.duration_frames, timeline_rate)
    meta: dict[str, Any] = {"asset_id": asset.asset_id, "clip_id": clip.clip_id}
    for k, v in (
        ("quick_fp", asset.quick_fp),
        ("camera_id", clip.camera_id),
        ("layout", clip.layout),
        ("speaker", clip.speaker),
        ("custom", dict(clip.metadata) if clip.metadata else None),
        ("sharecut", _otio_sharecut_meta(clip) or None),
    ):
        if v:
            meta[k] = v
    return {
        # A Clip.2 holds several files under names of their own; every version reads a Clip.1.
        "OTIO_SCHEMA": "Clip.1",
        "name": clip.name,
        "source_range": source_range,
        "media_reference": {
            "OTIO_SCHEMA": "ExternalReference.1",
            "name": asset.name,
            "target_url": asset.media_uri,
            "available_range": _otio_range(tc_f, avail_dur_f, a_rate),
        },
        "metadata": meta,
    }


def _otio_marker_dict(marker: HandoffMarker, rate: Fraction) -> dict[str, Any]:
    out: dict[str, Any] = {
        "OTIO_SCHEMA": "Marker.2",
        "name": marker.name,
        "color": marker.color,
        "comment": marker.comment,
        "marked_range": _otio_range(
            _sec_to_frames(marker.timeline_start_sec, rate),
            _sec_to_frames(marker.duration_sec, rate),
            rate,
        ),
    }
    if marker.metadata:
        out["metadata"] = {"sharecut": dict(marker.metadata)}
    return out


def build_otio_dict(spec: HandoffTimelineSpec) -> dict[str, Any]:
    """Build a deterministic OpenTimelineIO ``Timeline.1`` JSON-compatible dict."""
    vt = _validate_and_grid(spec)
    rate = spec.frame_rate

    def _track_children(slots: Sequence[_TrackSlot]) -> list[dict[str, Any]]:
        return [
            {
                "OTIO_SCHEMA": "Gap.1",
                "name": "",
                "source_range": _otio_range(0, slot.duration_frames, rate),
            }
            if slot.clip is None
            else _otio_clip_dict(slot, rate, vt.assets_by_id[slot.clip.asset_id])
            for slot in slots
        ]

    markers = [
        _otio_marker_dict(m, rate)
        for m in sorted(spec.markers, key=lambda mk: (mk.timeline_start_sec, mk.name))
    ]
    tracks: list[dict[str, Any]] = [
        {
            "OTIO_SCHEMA": "Track.1",
            "name": "V1",
            "kind": "Video",
            "children": _track_children(vt.video_slots),
            "markers": markers,
        },
        *(
            {
                "OTIO_SCHEMA": "Track.1",
                "name": track.name,
                "kind": "Video",
                "children": _track_children(slots),
            }
            for track, slots in vt.extra_video_slots
        ),
        {
            "OTIO_SCHEMA": "Track.1",
            "name": "A1",
            "kind": "Audio",
            "children": _track_children(vt.audio_slots),
        },
    ]
    return {
        "OTIO_SCHEMA": "Timeline.1",
        "name": spec.title,
        "global_start_time": _otio_rational(0, rate),
        "tracks": {"OTIO_SCHEMA": "Stack.1", "name": "tracks", "children": tracks},
        "metadata": {"sharecut": {"schema_version": 1}},
    }


def render_otio(spec: HandoffTimelineSpec) -> str:
    """Serialize a validated timeline as canonical pretty-printed OTIO JSON."""
    return json.dumps(build_otio_dict(spec), indent=2, sort_keys=False) + "\n"


def handoff_digest(spec: HandoffTimelineSpec, fmt: HandoffFormat) -> str:
    """Return a deterministic SHA-256 hex digest for a rendered hand-off artifact."""
    if fmt == "otio":
        payload = render_otio(spec)
    elif fmt == "fcpxml":
        payload = render_fcpxml(spec)
    else:
        raise _fail(f"Unsupported hand-off format: {fmt!r}")
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
