"""Pure OTIO (.otio) and Final Cut Pro XML v1.11 (.fcpxml) hand-off engine (VID-11 Slice 1)."""

from __future__ import annotations

import hashlib
import json
import math
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path, PureWindowsPath
from typing import Any, Literal
from urllib.parse import quote, unquote, urlsplit

from podcast_mcp.util.coded_error import CodedValueError

MediaKind = Literal["video", "audio"]
HandoffFormat = Literal["otio", "fcpxml"]

_SAFE_URI_SCHEMES = frozenset({"file", "http", "https"})
_XML_FORBIDDEN_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\ufffe\uffff]")
_DROP_FRAME_RATES = frozenset({Fraction(30000, 1001), Fraction(60000, 1001)})


def _fail(msg: str) -> CodedValueError:
    return CodedValueError(msg, code="invalid_arguments")


def _clean_text(value: str, name: str, *, allow_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise _fail(f"{name} must be a string")
    cleaned = _XML_FORBIDDEN_RE.sub("", value)
    if not allow_empty and not cleaned.strip():
        raise _fail(f"{name} must be non-empty")
    return cleaned


def _require_num(value: float | int | Fraction, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float | Fraction):
        raise _fail(f"{name} must be numeric, got {type(value).__name__}")
    out = float(value)
    if not math.isfinite(out) or (out <= 0.0 if positive else out < 0.0):
        raise _fail(f"{name} out of range: {value!r}")
    return out


def _require_int(value: int, name: str, *, allow_zero: bool = False) -> int:
    min_val = 0 if allow_zero else 1
    if isinstance(value, bool) or not isinstance(value, int) or value < min_val:
        raise _fail(f"{name} must be >= {min_val} int, got {value!r}")
    return value


def _coerce_rate(value: Fraction | int | float, name: str) -> Fraction:
    if isinstance(value, bool) or not isinstance(value, Fraction | int | float):
        raise _fail(f"{name} must be Fraction, int, or float")
    if isinstance(value, float) and not math.isfinite(value):
        raise _fail(f"{name} must be finite")
    rate = value if isinstance(value, Fraction) else Fraction(str(value))
    if rate <= 0:
        raise _fail(f"{name} must be > 0, got {value!r}")
    return rate


def resolve_media_uri(media_uri: str | Path) -> str:
    """Validate an asset URI or local path and return a safe RFC 3986 URI string."""
    if not isinstance(media_uri, str | Path):
        raise _fail("media_uri must be a string or Path")
    raw = str(media_uri)
    if any(ord(ch) < 32 or ord(ch) == 0x7F for ch in raw) or _XML_FORBIDDEN_RE.search(raw):
        raise _fail("media_uri contains forbidden control characters")
    cleaned = raw.strip()
    if not cleaned:
        raise _fail("media_uri must be non-empty")
    parsed = urlsplit(cleaned)
    if parsed.scheme and len(parsed.scheme) > 1:
        scheme = parsed.scheme.lower()
        if scheme not in _SAFE_URI_SCHEMES:
            raise _fail(f"Unsupported URI scheme {scheme!r} for media_uri")
        if any(ch.isspace() for ch in cleaned) or parsed.fragment:
            raise _fail(
                "Pre-schemed media_uri must be RFC 3986 encoded without spaces or fragments"
            )
        if scheme == "file":
            if parsed.netloc not in ("", "localhost") or not parsed.path or parsed.query:
                raise _fail("file:// URI requires a local path without query or remote host")
            safe_path = quote(unquote(parsed.path), safe="/:@")
            host = "localhost" if parsed.netloc == "localhost" else ""
            return f"file://{host}{safe_path}"
        if not parsed.netloc:
            raise _fail(f"{scheme}:// URI requires a host")
        return cleaned
    try:
        if len(parsed.scheme) == 1 and ":" in cleaned:
            win_path = PureWindowsPath(cleaned)
            if not win_path.is_absolute():
                raise _fail(f"Relative Windows drive path is not supported: {cleaned!r}")
            return win_path.as_uri()
        return Path(cleaned).expanduser().resolve(strict=False).as_uri()
    except ValueError as exc:
        raise _fail(f"Invalid media_uri: {cleaned!r}") from exc


def _sec_to_frames(sec: float | int | Fraction, rate: Fraction) -> int:
    _require_num(sec, "seconds")
    frac = sec if isinstance(sec, Fraction) else Fraction(str(sec))
    return round(frac * rate)


def _format_fcpxml_frac(rat: Fraction) -> str:
    if rat == 0:
        return "0s"
    return f"{rat.numerator}s" if rat.denominator == 1 else f"{rat.numerator}/{rat.denominator}s"


def _format_fcpxml_time(frames: int, rate: Fraction) -> str:
    return _format_fcpxml_frac(Fraction(frames, 1) / rate)


def _audio_rate_label(sample_rate: int) -> str:
    return f"{sample_rate // 1000}k" if sample_rate % 1000 == 0 else str(sample_rate)


def _set_fields(obj: object, mapping: Mapping[str, Any]) -> None:
    for key, val in mapping.items():
        object.__setattr__(obj, key, val)


def _clean_metadata(meta: Mapping[str, Any] | None) -> dict[str, Any]:
    if not meta:
        return {}
    out: dict[str, Any] = {}
    for k, v in sorted(meta.items(), key=lambda kv: str(kv[0])):
        key = _clean_text(str(k), "metadata key", allow_empty=False)
        if isinstance(v, str):
            out[key] = _clean_text(v, f"metadata[{key}]")
        elif isinstance(v, bool | int | float | type(None)):
            if isinstance(v, float) and not math.isfinite(v):
                raise _fail(f"metadata[{key}] must be finite")
            out[key] = v
        else:
            out[key] = _clean_text(str(v), f"metadata[{key}]")
    return out


@dataclass(frozen=True, slots=True)
class HandoffMediaAsset:
    """Source media descriptor referenced by hand-off timeline clips."""

    asset_id: str
    name: str
    media_uri: str
    duration_sec: float
    frame_rate: Fraction = Fraction(30, 1)
    width: int = 1920
    height: int = 1080
    has_video: bool = True
    has_audio: bool = True
    audio_channels: int = 2
    audio_sample_rate: int = 48000
    start_tc_sec: float = 0.0
    quick_fp: str | None = None

    def __post_init__(self) -> None:
        if not self.has_video and not self.has_audio:
            raise _fail("asset must provide video, audio, or both")
        _set_fields(
            self,
            {
                "asset_id": _clean_text(self.asset_id, "asset_id", allow_empty=False),
                "name": _clean_text(self.name, "asset.name", allow_empty=False),
                "media_uri": resolve_media_uri(self.media_uri),
                "duration_sec": _require_num(
                    self.duration_sec, "asset.duration_sec", positive=True
                ),
                "frame_rate": _coerce_rate(self.frame_rate, "asset.frame_rate"),
                "width": _require_int(self.width, "asset.width", allow_zero=not self.has_video),
                "height": _require_int(self.height, "asset.height", allow_zero=not self.has_video),
                "audio_channels": _require_int(self.audio_channels, "audio_channels")
                if self.has_audio
                else 0,
                "audio_sample_rate": _require_int(self.audio_sample_rate, "audio_sample_rate")
                if self.has_audio
                else 0,
                "start_tc_sec": _require_num(self.start_tc_sec, "start_tc_sec"),
                "quick_fp": None
                if self.quick_fp is None
                else _clean_text(self.quick_fp, "quick_fp"),
            },
        )


@dataclass(frozen=True, slots=True)
class HandoffClip:
    """Single edited clip placed on a video or audio hand-off track."""

    clip_id: str
    name: str
    asset_id: str
    timeline_start_sec: float
    duration_sec: float
    source_start_sec: float = 0.0
    media_kind: MediaKind = "video"
    camera_id: str | None = None
    layout: str | None = None
    speaker: str | None = None
    metadata: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.media_kind not in ("video", "audio"):
            raise _fail(f"Unsupported media_kind: {self.media_kind!r}")
        updates: dict[str, Any] = {
            "clip_id": _clean_text(self.clip_id, "clip_id", allow_empty=False),
            "name": _clean_text(self.name, "clip.name", allow_empty=False),
            "asset_id": _clean_text(self.asset_id, "clip.asset_id", allow_empty=False),
            "timeline_start_sec": _require_num(self.timeline_start_sec, "timeline_start_sec"),
            "duration_sec": _require_num(self.duration_sec, "clip.duration_sec", positive=True),
            "source_start_sec": _require_num(self.source_start_sec, "source_start_sec"),
            "metadata": _clean_metadata(self.metadata),
        }
        for attr in ("camera_id", "layout", "speaker"):
            val = getattr(self, attr)
            if val is not None:
                updates[attr] = _clean_text(val, attr)
        _set_fields(self, updates)


@dataclass(frozen=True, slots=True)
class HandoffMarker:
    """Timeline marker exported to OTIO and FCPXML v1.11."""

    name: str
    timeline_start_sec: float
    duration_sec: float = 0.0
    color: str = "GREEN"
    comment: str = ""

    def __post_init__(self) -> None:
        _set_fields(
            self,
            {
                "name": _clean_text(self.name, "marker.name", allow_empty=False),
                "timeline_start_sec": _require_num(
                    self.timeline_start_sec, "marker.timeline_start_sec"
                ),
                "duration_sec": _require_num(self.duration_sec, "marker.duration_sec"),
                "color": _clean_text(self.color, "marker.color", allow_empty=False).upper(),
                "comment": _clean_text(self.comment, "marker.comment"),
            },
        )


@dataclass(frozen=True, slots=True)
class HandoffTimelineSpec:
    """Validated specification of an edited video+audio timeline for NLE hand-off."""

    title: str
    frame_rate: Fraction = Fraction(30, 1)
    width: int = 1920
    height: int = 1080
    duration_sec: float = 0.0
    assets: tuple[HandoffMediaAsset, ...] = ()
    video_clips: tuple[HandoffClip, ...] = ()
    audio_clips: tuple[HandoffClip, ...] = ()
    markers: tuple[HandoffMarker, ...] = ()
    audio_sample_rate: int = 48000

    def __post_init__(self) -> None:
        _set_fields(
            self,
            {
                "title": _clean_text(self.title, "title", allow_empty=False),
                "frame_rate": _coerce_rate(self.frame_rate, "spec.frame_rate"),
                "width": _require_int(self.width, "spec.width"),
                "height": _require_int(self.height, "spec.height"),
                "duration_sec": _require_num(self.duration_sec, "spec.duration_sec"),
                "audio_sample_rate": _require_int(self.audio_sample_rate, "spec.audio_sample_rate"),
                "assets": tuple(self.assets),
                "video_clips": tuple(self.video_clips),
                "audio_clips": tuple(self.audio_clips),
                "markers": tuple(self.markers),
            },
        )


@dataclass(frozen=True, slots=True)
class _TrackSlot:
    start_frames: int
    duration_frames: int
    clip: HandoffClip | None


@dataclass(frozen=True, slots=True)
class _ValidatedTimeline:
    spec: HandoffTimelineSpec
    total_frames: int
    assets_by_id: dict[str, HandoffMediaAsset]
    video_slots: tuple[_TrackSlot, ...]
    audio_slots: tuple[_TrackSlot, ...]


def _validate_and_grid(spec: HandoffTimelineSpec) -> _ValidatedTimeline:
    rate = spec.frame_rate
    total_frames = _sec_to_frames(spec.duration_sec, rate)
    assets_by_id: dict[str, HandoffMediaAsset] = {}
    for asset in spec.assets:
        if asset.asset_id in assets_by_id:
            raise _fail(f"Duplicate asset_id: {asset.asset_id!r}")
        assets_by_id[asset.asset_id] = asset

    seen_clips: set[str] = set()

    def _build_track(
        clips: Sequence[HandoffClip], expected_kind: MediaKind
    ) -> tuple[_TrackSlot, ...]:
        gridded: list[tuple[int, int, HandoffClip]] = []
        for clip in clips:
            if clip.clip_id in seen_clips:
                raise _fail(f"Duplicate clip_id: {clip.clip_id!r}")
            seen_clips.add(clip.clip_id)
            if clip.media_kind != expected_kind:
                raise _fail(
                    f"Clip {clip.clip_id!r} has kind {clip.media_kind!r} on {expected_kind} track"
                )
            asset = assets_by_id.get(clip.asset_id)
            if asset is None:
                raise _fail(f"Clip {clip.clip_id!r} references unknown asset_id {clip.asset_id!r}")
            if expected_kind == "video" and not asset.has_video:
                raise _fail(
                    f"Video clip {clip.clip_id!r} references audio-only asset {asset.asset_id!r}"
                )
            if expected_kind == "audio" and not asset.has_audio:
                raise _fail(
                    f"Audio clip {clip.clip_id!r} references video-only asset {asset.asset_id!r}"
                )
            start_f = _sec_to_frames(clip.timeline_start_sec, rate)
            dur_f = _sec_to_frames(clip.duration_sec, rate)
            if dur_f <= 0:
                raise _fail(f"Clip {clip.clip_id!r} rounds to 0 frames at rate {rate}")
            if start_f + dur_f > total_frames:
                raise _fail(f"Clip {clip.clip_id!r} exceeds timeline duration")
            a_rate = asset.frame_rate
            avail_f = _sec_to_frames(asset.duration_sec, a_rate)
            src_start_f = _sec_to_frames(clip.source_start_sec, a_rate)
            consumed_a = Fraction(src_start_f, 1) + Fraction(dur_f, 1) * a_rate / rate
            if consumed_a > Fraction(avail_f, 1):
                raise _fail(f"Clip {clip.clip_id!r} source window exceeds asset duration")
            gridded.append((start_f, dur_f, clip))

        gridded.sort(key=lambda item: (item[0], item[2].clip_id))
        slots: list[_TrackSlot] = []
        cursor = 0
        for start_f, dur_f, clip in gridded:
            if start_f < cursor:
                raise _fail(f"Overlapping clip {clip.clip_id!r} on {expected_kind} track")
            if start_f > cursor:
                slots.append(_TrackSlot(cursor, start_f - cursor, None))
            slots.append(_TrackSlot(start_f, dur_f, clip))
            cursor = start_f + dur_f
        if cursor < total_frames:
            slots.append(_TrackSlot(cursor, total_frames - cursor, None))
        return tuple(slots)

    for marker in spec.markers:
        m_start = _sec_to_frames(marker.timeline_start_sec, rate)
        m_dur = _sec_to_frames(marker.duration_sec, rate)
        if m_start + m_dur > total_frames:
            raise _fail(f"Marker {marker.name!r} exceeds timeline duration")

    return _ValidatedTimeline(
        spec=spec,
        total_frames=total_frames,
        assets_by_id=assets_by_id,
        video_slots=_build_track(spec.video_clips, "video"),
        audio_slots=_build_track(spec.audio_clips, "audio"),
    )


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
    ):
        if v:
            meta[k] = v
    return {
        "OTIO_SCHEMA": "Clip.2",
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
        {
            "OTIO_SCHEMA": "Marker.2",
            "name": m.name,
            "color": m.color,
            "comment": m.comment,
            "marked_range": _otio_range(
                _sec_to_frames(m.timeline_start_sec, rate),
                _sec_to_frames(m.duration_sec, rate),
                rate,
            ),
        }
        for m in sorted(spec.markers, key=lambda mk: (mk.timeline_start_sec, mk.name))
    ]
    return {
        "OTIO_SCHEMA": "Timeline.1",
        "name": spec.title,
        "global_start_time": _otio_rational(0, rate),
        "tracks": {
            "OTIO_SCHEMA": "Stack.1",
            "name": "tracks",
            "children": [
                {
                    "OTIO_SCHEMA": "Track.1",
                    "name": "V1",
                    "kind": "Video",
                    "children": _track_children(vt.video_slots),
                    "markers": markers,
                },
                {
                    "OTIO_SCHEMA": "Track.1",
                    "name": "A1",
                    "kind": "Audio",
                    "children": _track_children(vt.audio_slots),
                },
            ],
        },
        "metadata": {"sharecut": {"schema_version": 1}},
    }


def render_otio(spec: HandoffTimelineSpec) -> str:
    """Serialize a validated timeline as canonical pretty-printed OTIO JSON."""
    return json.dumps(build_otio_dict(spec), indent=2, sort_keys=False) + "\n"


def _build_fcpxml_resources(
    root: ET.Element, spec: HandoffTimelineSpec, rate: Fraction
) -> dict[str, str]:
    resources = ET.SubElement(root, "resources")
    fmt_ids: dict[tuple[int, int, Fraction], str] = {(spec.width, spec.height, rate): "r1"}

    def _add_format(fid: str, w: int, h: int, r: Fraction) -> None:
        ET.SubElement(
            resources,
            "format",
            {
                "id": fid,
                "name": f"FFVideoFormat{h}p{round(float(r))}",
                "frameDuration": _format_fcpxml_time(1, r),
                "width": str(w),
                "height": str(h),
                "colorSpace": "1-1-1 (Rec. 709)",
            },
        )

    _add_format("r1", spec.width, spec.height, rate)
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
            key = (asset.width, asset.height, a_rate)
            if key not in fmt_ids:
                fmt_ids[key] = f"rf{len(fmt_ids) + 1}"
                _add_format(fmt_ids[key], asset.width, asset.height, a_rate)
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


def _populate_fcpxml_spine(
    spine: ET.Element, vt: _ValidatedTimeline, asset_ref: dict[str, str], tc_fmt: str
) -> tuple[list[tuple[int, int, Fraction, ET.Element]], bool]:
    rate = vt.spec.frame_rate
    has_video_track = bool(vt.spec.video_clips)
    primary_slots = vt.video_slots if has_video_track else vt.audio_slots
    entries: list[tuple[int, int, Fraction, ET.Element]] = []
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
                },
            )
            entries.append((slot.start_frames, slot.duration_frames, start_frac, el))
    return entries, has_video_track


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
            if aslot.clip is None:
                continue
            h_s, _, h_start_frac, h_el = next(
                (e for e in spine_entries if e[0] <= aslot.start_frames < e[0] + e[1]),
                spine_entries[0],
            )
            a_start_frac = _clip_media_start_frac(aslot.clip, vt.assets_by_id[aslot.clip.asset_id])
            ET.SubElement(
                h_el,
                "asset-clip",
                {
                    "ref": asset_ref[aslot.clip.asset_id],
                    "lane": "-1",
                    "offset": _format_fcpxml_frac(
                        h_start_frac + Fraction(aslot.start_frames - h_s, 1) / rate
                    ),
                    "name": aslot.clip.name,
                    "start": _format_fcpxml_frac(a_start_frac),
                    "duration": _format_fcpxml_time(aslot.duration_frames, rate),
                    "tcFormat": tc_fmt,
                },
            )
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
    entries, attach_audio = _populate_fcpxml_spine(spine, vt, asset_ref, tc_fmt)
    _attach_fcpxml_lanes_and_markers(entries, vt, asset_ref, tc_fmt, attach_audio)
    ET.indent(root, space="  ")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n'
        + ET.tostring(root, encoding="unicode")
        + "\n"
    )


def handoff_digest(spec: HandoffTimelineSpec, fmt: HandoffFormat) -> str:
    """Return a deterministic SHA-256 hex digest for a rendered hand-off artifact."""
    if fmt == "otio":
        payload = render_otio(spec)
    elif fmt == "fcpxml":
        payload = render_fcpxml(spec)
    else:
        raise _fail(f"Unsupported hand-off format: {fmt!r}")
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
