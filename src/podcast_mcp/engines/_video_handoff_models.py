"""Validated timeline data structures and track-grid checking for NLE hand-off."""

from __future__ import annotations

import math
import re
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
_RESERVED_TRACK_NAMES = frozenset({"V1", "A1"})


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
    #: The picture in the file where its pixels are oblong: its size, and their shape.
    oblong: tuple[int, int, Fraction] | None = None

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
    metadata: Mapping[str, Any] | None = None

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
                "metadata": _clean_metadata(self.metadata),
            },
        )


@dataclass(frozen=True, slots=True)
class HandoffVideoTrack:
    """Connected secondary camera or overlay video track (FCPXML lane >= 1)."""

    name: str
    clips: tuple[HandoffClip, ...] = ()
    lane: int = 1

    def __post_init__(self) -> None:
        _set_fields(
            self,
            {
                "name": _clean_text(self.name, "video_track.name", allow_empty=False),
                "clips": tuple(self.clips),
                "lane": _require_int(self.lane, "video_track.lane"),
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
    extra_video_tracks: tuple[HandoffVideoTrack, ...] = ()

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
                "extra_video_tracks": tuple(self.extra_video_tracks),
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
    extra_video_slots: tuple[tuple[HandoffVideoTrack, tuple[_TrackSlot, ...]], ...] = ()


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

    seen_track_names = set(_RESERVED_TRACK_NAMES)
    seen_lanes: set[int] = set()
    extra_slots: list[tuple[HandoffVideoTrack, tuple[_TrackSlot, ...]]] = []
    for track in sorted(spec.extra_video_tracks, key=lambda t: (t.lane, t.name)):
        if track.name in seen_track_names:
            raise _fail(f"Duplicate or reserved video track name: {track.name!r}")
        if track.lane in seen_lanes:
            raise _fail(f"Duplicate connected video lane: {track.lane}")
        seen_track_names.add(track.name)
        seen_lanes.add(track.lane)
        extra_slots.append((track, _build_track(track.clips, "video")))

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
        extra_video_slots=tuple(extra_slots),
    )
