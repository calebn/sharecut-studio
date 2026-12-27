"""Final Cut Pro XML v1.11 serializer for validated NLE hand-off timelines."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Sequence
from fractions import Fraction

from podcast_mcp.engines._video_handoff_models import (
    _DROP_FRAME_RATES,
    HandoffClip,
    HandoffMediaAsset,
    HandoffTimelineSpec,
    _sec_to_frames,
    _TrackSlot,
    _validate_and_grid,
    _ValidatedTimeline,
)


def _format_fcpxml_frac(rat: Fraction) -> str:
    if rat == 0:
        return "0s"
    return f"{rat.numerator}s" if rat.denominator == 1 else f"{rat.numerator}/{rat.denominator}s"


def _format_fcpxml_time(frames: int, rate: Fraction) -> str:
    return _format_fcpxml_frac(Fraction(frames, 1) / rate)


def _rate_name(rate: Fraction) -> str:
    """The rate in the name of a format: 23.976 is ``2398``, and 24 is ``24``."""
    return f"{float(rate):.2f}".removesuffix(".00").replace(".", "")


def _audio_rate_label(sample_rate: int) -> str:
    return f"{sample_rate // 1000}k" if sample_rate % 1000 == 0 else str(sample_rate)


def _build_fcpxml_resources(
    root: ET.Element, spec: HandoffTimelineSpec, rate: Fraction
) -> dict[str, str]:
    resources = ET.SubElement(root, "resources")
    square = Fraction(1)
    first = (spec.width, spec.height, square, rate)
    fmt_ids: dict[tuple[int, int, Fraction, Fraction], str] = {first: "r1"}

    def _add_format(fid: str, w: int, h: int, shape: Fraction, r: Fraction) -> None:
        pixels = {"paspH": str(shape.numerator), "paspV": str(shape.denominator)}
        ET.SubElement(
            resources,
            "format",
            {
                "id": fid,
                "name": f"FFVideoFormat{h}p{_rate_name(r)}",
                "frameDuration": _format_fcpxml_time(1, r),
                "width": str(w),
                "height": str(h),
                **(pixels if shape != 1 else {}),
                "colorSpace": "1-1-1 (Rec. 709)",
            },
        )

    _add_format("r1", *first)
    asset_ref: dict[str, str] = {}
    for idx, asset in enumerate(sorted(spec.assets, key=lambda a: a.asset_id), start=2):
        rid = f"r{idx}"
        asset_ref[asset.asset_id] = rid
        a_rate = asset.frame_rate
        attrs: dict[str, str] = {
            "id": rid,
            "name": asset.name,
            "start": _format_fcpxml_time(_sec_to_frames(asset.start_tc_sec, a_rate), a_rate),
            "duration": _format_fcpxml_time(_sec_to_frames(asset.duration_sec, a_rate), a_rate),
            "hasVideo": "1" if asset.has_video else "0",
            "hasAudio": "1" if asset.has_audio else "0",
        }
        if asset.has_video:
            key = (*(asset.oblong or (asset.width, asset.height, square)), a_rate)
            if key not in fmt_ids:
                fmt_ids[key] = f"rf{len(fmt_ids) + 1}"
                _add_format(fmt_ids[key], *key)
            attrs["format"] = fmt_ids[key]
        if asset.has_audio:
            attrs.update(
                {
                    "audioSources": "1",
                    "audioChannels": str(asset.audio_channels),
                    "audioRate": str(asset.audio_sample_rate),
                }
            )
        a_el = ET.SubElement(resources, "asset", attrs)
        ET.SubElement(a_el, "media-rep", {"kind": "original-media", "src": asset.media_uri})
    return asset_ref


def _clip_media_start_frac(clip: HandoffClip, asset: HandoffMediaAsset) -> Fraction:
    ar = asset.frame_rate
    return (
        Fraction(
            _sec_to_frames(asset.start_tc_sec, ar) + _sec_to_frames(clip.source_start_sec, ar), 1
        )
        / ar
    )


def _attach_whole_picture(clip_el: ET.Element, clip: HandoffClip) -> None:
    """Fit a picture that the show has whole, first in its clip as the format wants it."""
    if clip.metadata and clip.metadata.get("framing_whole"):
        ET.SubElement(clip_el, "adjust-conform", {"type": "fit"})


def _attach_clip_metadata(clip_el: ET.Element, clip: HandoffClip) -> None:
    pairs: list[tuple[str, str]] = []
    if clip.camera_id:
        pairs.append(("sharecut.camera_id", clip.camera_id))
    if clip.layout:
        pairs.append(("sharecut.layout", clip.layout))
    if clip.speaker:
        pairs.append(("sharecut.speaker", clip.speaker))
    if clip.metadata:
        for k, v in sorted(clip.metadata.items()):
            if v is not None and v != "":
                pairs.append((f"sharecut.{k}", str(v)))
    if not pairs:
        return
    meta_el = ET.SubElement(clip_el, "metadata")
    for key, value in pairs:
        ET.SubElement(meta_el, "md", {"key": key, "value": value})


def _picture_only(clip: HandoffClip, vt: _ValidatedTimeline) -> dict[str, str]:
    """Leave a camera's own sound out where the show's mix plays, or both would be heard."""
    return {"srcEnable": "video"} if clip.media_kind == "video" and vt.spec.audio_clips else {}


def _populate_fcpxml_spine(
    spine: ET.Element, vt: _ValidatedTimeline, asset_ref: dict[str, str], tc_fmt: str
) -> tuple[list[tuple[int, int, Fraction, ET.Element]], list[tuple[ET.Element, HandoffClip]], bool]:
    rate = vt.spec.frame_rate
    has_video_track = bool(vt.spec.video_clips)
    primary_slots = vt.video_slots if has_video_track else vt.audio_slots
    entries: list[tuple[int, int, Fraction, ET.Element]] = []
    deferred_meta: list[tuple[ET.Element, HandoffClip]] = []
    for slot in primary_slots:
        off_s, dur_s = (
            _format_fcpxml_time(slot.start_frames, rate),
            _format_fcpxml_time(slot.duration_frames, rate),
        )
        if slot.clip is None:
            el = ET.SubElement(
                spine, "gap", {"name": "Gap", "offset": off_s, "start": "0s", "duration": dur_s}
            )
            entries.append((slot.start_frames, slot.duration_frames, Fraction(0), el))
        else:
            start_frac = _clip_media_start_frac(slot.clip, vt.assets_by_id[slot.clip.asset_id])
            el = ET.SubElement(
                spine,
                "asset-clip",
                {
                    "ref": asset_ref[slot.clip.asset_id],
                    "offset": off_s,
                    "name": slot.clip.name,
                    "start": _format_fcpxml_frac(start_frac),
                    "duration": dur_s,
                    "tcFormat": tc_fmt,
                    **_picture_only(slot.clip, vt),
                },
            )
            _attach_whole_picture(el, slot.clip)
            deferred_meta.append((el, slot.clip))
            entries.append((slot.start_frames, slot.duration_frames, start_frac, el))
    return entries, deferred_meta, has_video_track


def _attach_connected_clip(
    spine_entries: Sequence[tuple[int, int, Fraction, ET.Element]],
    slot: _TrackSlot,
    lane: int,
    vt: _ValidatedTimeline,
    asset_ref: dict[str, str],
    tc_fmt: str,
) -> None:
    if slot.clip is None:
        return
    rate = vt.spec.frame_rate
    h_s, _, h_start_frac, h_el = next(
        (e for e in spine_entries if e[0] <= slot.start_frames < e[0] + e[1]),
        spine_entries[-1] if lane > 0 else spine_entries[0],
    )
    media_start_frac = _clip_media_start_frac(slot.clip, vt.assets_by_id[slot.clip.asset_id])
    el = ET.SubElement(
        h_el,
        "asset-clip",
        {
            "ref": asset_ref[slot.clip.asset_id],
            "lane": str(lane),
            "offset": _format_fcpxml_frac(
                h_start_frac + Fraction(slot.start_frames - h_s, 1) / rate
            ),
            "name": slot.clip.name,
            "start": _format_fcpxml_frac(media_start_frac),
            "duration": _format_fcpxml_time(slot.duration_frames, rate),
            "tcFormat": tc_fmt,
            **_picture_only(slot.clip, vt),
        },
    )
    _attach_whole_picture(el, slot.clip)
    _attach_clip_metadata(el, slot.clip)


def _attach_fcpxml_lanes_and_markers(
    spine_entries: Sequence[tuple[int, int, Fraction, ET.Element]],
    vt: _ValidatedTimeline,
    asset_ref: dict[str, str],
    tc_fmt: str,
    attach_audio_lane: bool,
) -> None:
    if not spine_entries:
        return
    rate = vt.spec.frame_rate
    if attach_audio_lane:
        for aslot in vt.audio_slots:
            _attach_connected_clip(spine_entries, aslot, -1, vt, asset_ref, tc_fmt)
    for track, slots in vt.extra_video_slots:
        for vslot in slots:
            _attach_connected_clip(spine_entries, vslot, track.lane, vt, asset_ref, tc_fmt)
    for marker in sorted(vt.spec.markers, key=lambda mk: (mk.timeline_start_sec, mk.name)):
        m_start_f, m_dur_f = (
            _sec_to_frames(marker.timeline_start_sec, rate),
            _sec_to_frames(marker.duration_sec, rate),
        )
        h_s, _, h_start_frac, h_el = next(
            (e for e in spine_entries if e[0] <= m_start_f < e[0] + e[1]), spine_entries[-1]
        )
        m_attrs: dict[str, str] = {
            "start": _format_fcpxml_frac(h_start_frac + Fraction(m_start_f - h_s, 1) / rate),
            "duration": _format_fcpxml_time(m_dur_f, rate),
            "value": marker.name,
        }
        if marker.comment:
            m_attrs["note"] = marker.comment
        ET.SubElement(h_el, "marker", m_attrs)


def render_fcpxml(spec: HandoffTimelineSpec) -> str:
    """Render a validated timeline as deterministic Final Cut Pro XML v1.11."""
    vt = _validate_and_grid(spec)
    rate = spec.frame_rate
    tc_fmt = "DF" if rate in _DROP_FRAME_RATES else "NDF"
    root = ET.Element("fcpxml", {"version": "1.11"})
    asset_ref = _build_fcpxml_resources(root, spec, rate)
    lib = ET.SubElement(root, "library")
    evt = ET.SubElement(lib, "event", {"name": spec.title})
    proj = ET.SubElement(evt, "project", {"name": spec.title})
    seq = ET.SubElement(
        proj,
        "sequence",
        {
            "format": "r1",
            "duration": _format_fcpxml_time(vt.total_frames, rate),
            "tcStart": "0s",
            "tcFormat": tc_fmt,
            "audioLayout": "stereo",
            "audioRate": _audio_rate_label(spec.audio_sample_rate),
        },
    )
    spine = ET.SubElement(seq, "spine")
    entries, deferred_meta, attach_audio = _populate_fcpxml_spine(spine, vt, asset_ref, tc_fmt)
    _attach_fcpxml_lanes_and_markers(entries, vt, asset_ref, tc_fmt, attach_audio)
    for clip_el, clip in deferred_meta:
        _attach_clip_metadata(clip_el, clip)
    ET.indent(root, space="  ")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n'
        + ET.tostring(root, encoding="unicode")
        + "\n"
    )
