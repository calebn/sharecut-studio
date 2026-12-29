"""Pure FFprobe video stream metadata parser, VFR/HDR/rotation/SMPTE-TC classifier, and RAW refusal."""

from __future__ import annotations

import math
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from fractions import Fraction
from typing import Any, Literal

from podcast_mcp.models.video import VideoStreamInfo, shown_dimensions
from podcast_mcp.util.coded_error import CodedValueError

RotationDegrees = Literal[0, 90, 180, 270]
HdrKind = Literal["sdr", "hdr10_pq", "hlg", "dolby_vision"]
TimecodeSource = Literal["video_stream", "format", "tmcd_stream"]

UNSUPPORTED_RAW_CODECS: frozenset[str] = frozenset(
    {
        "prores_raw",
        "prores_raw_hq",
        "braw",
        "blackmagic_raw",
        "r3d",
        "redcode",
        "arriraw",
        "crm",
        "cinema_dng",
        "cinemadng",
    }
)
UNSUPPORTED_RAW_CODEC_TAGS: frozenset[str] = frozenset({"aprn", "aprh"})
VFR_DIVERGENCE_THRESHOLD: float = 0.01
MAX_REASONABLE_CFR_FPS: float = 240.0
RAW_REFUSAL_MESSAGE: str = "Transcode RAW camera files to ProRes, H.264, or HEVC before importing."

UNKNOWN_CODEC = "unknown"
_INVALID_ARGS = "invalid_arguments"
_UNSUPPORTED_CODEC = "unsupported_codec"
_CLOCK_TAG_RE = re.compile(r"(\d{1,3}):([0-5]\d):([0-5]\d(?:\.\d+)?)")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_FRACTION_RE = re.compile(r"\A(\d{1,12})(?:/(\d{1,12}))?\Z", re.ASCII)
_PIXEL_SHAPE_RE = re.compile(r"\A0*([1-9]\d{0,8}):0*([1-9]\d{0,8})\Z", re.ASCII)
_UINT_RE = re.compile(r"\A\d{1,12}\Z", re.ASCII)
_FLOAT_RE = re.compile(r"\A[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d{1,4})?\Z", re.ASCII)
_SMPTE_TIMECODE_RE = re.compile(r"\A(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d([:;])[0-5]\d\Z", re.ASCII)
_MAX_NUMERIC_STR_LEN = 64
_MAX_ROTATION_MAGNITUDE = 360_000.0
_ROTATION_TOLERANCE_DEG = 0.01
_ROTATION_MAP: dict[int, RotationDegrees] = {0: 0, 90: 90, 180: 180, 270: 270}
_HIGH_BIT_DEPTH_MARKERS: tuple[str, ...] = (
    "p010",
    "10le",
    "10be",
    "12le",
    "12be",
    "16le",
    "16be",
    "gbrp10",
    "yuv420p10",
    "yuv422p10",
    "yuv444p10",
)
_CREATION_TIME_KEYS: tuple[str, ...] = ("com.apple.quicktime.creationdate", "creation_time")
_MAKE_KEYS: tuple[str, ...] = ("com.apple.quicktime.make", "make", "manufacturer")
_MODEL_KEYS: tuple[str, ...] = ("com.apple.quicktime.model", "model", "camera_model_name")
_ENCODER_KEYS: tuple[str, ...] = ("encoder", "com.apple.quicktime.software", "software")


@dataclass(frozen=True)
class FrameRateClassification:
    r_frame_rate: float | None
    avg_frame_rate: float | None
    nominal_fps: float
    is_vfr: bool
    requires_cfr_normalize: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ColorProfile:
    pix_fmt: str | None
    color_transfer: str | None
    color_primaries: str | None
    color_space: str | None
    is_10bit: bool
    hdr_kind: HdrKind
    requires_tonemap_for_proxy: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ProbeTimecode:
    """Validated SMPTE timecode and the probe level where it originated."""

    value: str
    drop_frame: bool
    source: TimecodeSource

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CameraTags:
    """Normalized camera and container metadata tags."""

    creation_time: str | None
    make: str | None
    model: str | None
    encoder: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AudioStreamInfo:
    """Inventory record for an audio stream inside a video container."""

    stream_index: int
    codec_name: str
    sample_rate: int | None
    channels: int | None
    channel_layout: str | None
    duration_sec: float | None
    start_time_sec: float | None
    #: The file marks it as the one to play.
    is_default: bool = False
    #: When it ends on the clock of the file, where the file says so.
    end_sec: float | None = None
    #: The file lists all of its sound. One that is written in pieces lists only those that are there.
    end_is_sure: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class VideoProbeMetadata:
    """Parsed and classified metadata for a probed video container."""

    video_stream_index: int
    codec_name: str
    codec_tag: str | None
    coded_width: int
    coded_height: int
    display_width: int
    display_height: int
    rotation_deg: RotationDegrees
    pixel_shape: Fraction
    duration_sec: float | None
    start_time_sec: float | None
    #: Where the file's clock starts, which is what FFmpeg counts a seek from.
    container_start_sec: float
    frame_rate: FrameRateClassification
    color: ColorProfile
    timecode: ProbeTimecode | None
    camera_tags: CameraTags
    audio_streams: tuple[AudioStreamInfo, ...]
    has_sync_audio: bool

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a JSON-compatible dictionary."""
        data = asdict(self)
        data["pixel_shape"] = str(self.pixel_shape)
        data["audio_streams"] = [stream.to_dict() for stream in self.audio_streams]
        return data


def _require_mapping(value: object, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise CodedValueError(f"{name} must be a mapping", code=_INVALID_ARGS)
    return value


def _require_sequence(value: object, name: str) -> Sequence[Any]:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise CodedValueError(f"{name} must be a sequence", code=_INVALID_ARGS)
    return value


def _clean_optional_str(value: object, name: str, *, lowercase: bool = False) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise CodedValueError(f"{name} must be a string", code=_INVALID_ARGS)
    if _CONTROL_CHAR_RE.search(value):
        raise CodedValueError(f"{name} contains control characters", code=_INVALID_ARGS)
    cleaned = value.strip(" ")
    if not cleaned:
        return None
    return cleaned.lower() if lowercase else cleaned


def _parse_int(raw: object, name: str, *, min_value: int, allow_str: bool) -> int:
    if isinstance(raw, bool):
        raise CodedValueError(f"{name} must be an integer", code=_INVALID_ARGS)
    if isinstance(raw, int):
        value = raw
    elif allow_str and isinstance(raw, str):
        if _CONTROL_CHAR_RE.search(raw):
            raise CodedValueError(f"{name} contains control characters", code=_INVALID_ARGS)
        cleaned = raw.strip(" ")
        if _UINT_RE.fullmatch(cleaned) is None:
            raise CodedValueError(f"{name} must be a valid integer", code=_INVALID_ARGS)
        value = int(cleaned)
    else:
        raise CodedValueError(f"{name} must be an integer", code=_INVALID_ARGS)
    if value < min_value:
        raise CodedValueError(f"{name} must be >= {min_value}", code=_INVALID_ARGS)
    return value


def _parse_optional_int(raw: object, name: str, *, min_value: int, allow_str: bool) -> int | None:
    return None if raw is None else _parse_int(raw, name, min_value=min_value, allow_str=allow_str)


def _parse_finite_float(raw: object, name: str, *, require_positive: bool) -> float:
    if isinstance(raw, bool):
        raise CodedValueError(f"{name} must be a finite number", code=_INVALID_ARGS)
    if isinstance(raw, (int, float)):
        try:
            value = float(raw)
        except OverflowError:
            raise CodedValueError(f"{name} overflows float range", code=_INVALID_ARGS) from None
    elif isinstance(raw, str):
        if _CONTROL_CHAR_RE.search(raw):
            raise CodedValueError(f"{name} contains control characters", code=_INVALID_ARGS)
        cleaned = raw.strip(" ")
        if len(cleaned) > _MAX_NUMERIC_STR_LEN or _FLOAT_RE.fullmatch(cleaned) is None:
            raise CodedValueError(f"{name} must be a finite number", code=_INVALID_ARGS)
        value = float(cleaned)
    else:
        raise CodedValueError(f"{name} must be a finite number", code=_INVALID_ARGS)
    if not math.isfinite(value):
        raise CodedValueError(f"{name} must be finite", code=_INVALID_ARGS)
    if require_positive and value <= 0.0:
        raise CodedValueError(f"{name} must be positive", code=_INVALID_ARGS)
    return value


def _parse_optional_finite_float(raw: object, name: str, *, require_positive: bool) -> float | None:
    return (
        None if raw is None else _parse_finite_float(raw, name, require_positive=require_positive)
    )


def _validated_side_data(stream: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    raw_list = stream.get("side_data_list")
    if raw_list is None:
        return ()
    return tuple(
        _require_mapping(entry, "side_data_list entry")
        for entry in _require_sequence(raw_list, "side_data_list")
    )


def _normalize_tags_map(container: Mapping[str, Any] | None, name: str) -> dict[str, object]:
    if container is None or (raw_tags := container.get("tags")) is None:
        return {}
    normalized: dict[str, object] = {}
    for key, val in _require_mapping(raw_tags, f"{name}.tags").items():
        if not isinstance(key, str):
            raise CodedValueError(f"{name}.tags keys must be strings", code=_INVALID_ARGS)
        if _CONTROL_CHAR_RE.search(key):
            raise CodedValueError(
                f"{name}.tags key contains control characters", code=_INVALID_ARGS
            )
        lower_key = key.lower()
        if lower_key not in normalized or normalized[lower_key] is None:
            normalized[lower_key] = val
    return normalized


def _parse_stream_index(stream: Mapping[str, Any], fallback: int) -> int:
    raw = stream.get("index")
    return (
        fallback if raw is None else _parse_int(raw, "stream index", min_value=0, allow_str=False)
    )


def _stream_or_format(stream: Mapping[str, Any], fmt: Mapping[str, Any] | None, key: str) -> object:
    val = stream.get(key)
    return val if val is not None or fmt is None else fmt.get(key)


def _tagged_end_sec(
    stream: Mapping[str, Any], fmt: Mapping[str, Any] | None, start_sec: float
) -> float | None:
    """When a track of a Matroska file ends, which FFprobe gives as a tag and no length."""
    tags = _normalize_tags_map(stream, "stream")
    raw = tags.get("duration")
    match = _CLOCK_TAG_RE.fullmatch(raw.strip()) if isinstance(raw, str) else None
    if match is None:
        return None
    hours, minutes, seconds = match.groups()
    end = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    # FFmpeg writes when it ends there. mkvmerge writes how long it is, and signs that with a tag
    # that FFmpeg keeps when it writes the file again.
    writer = str(_normalize_tags_map(fmt, "format").get("encoder"))
    if "_statistics_writing_app" in tags and not writer.startswith("Lavf"):
        end += start_sec
    return end


def parse_ffprobe_fraction(raw: object) -> Fraction | None:
    """Parse an FFprobe rational rate string into a positive ``Fraction`` or ``None``."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise CodedValueError("frame rate must be a string or None", code=_INVALID_ARGS)
    if _CONTROL_CHAR_RE.search(raw):
        raise CodedValueError("frame rate contains control characters", code=_INVALID_ARGS)
    cleaned = raw.strip(" ")
    match = _FRACTION_RE.fullmatch(cleaned)
    if match is None:
        raise CodedValueError("frame rate is not a valid rational string", code=_INVALID_ARGS)
    num = int(match.group(1))
    den = int(match.group(2)) if match.group(2) is not None else 1
    if num == 0 and den == 0:
        return None
    if den == 0:
        raise CodedValueError("frame rate denominator must be non-zero", code=_INVALID_ARGS)
    if num == 0:
        return None
    return Fraction(num, den)


def _normalize_rotation(raw: object) -> RotationDegrees:
    deg = _parse_finite_float(raw, "rotation", require_positive=False)
    if abs(deg) > _MAX_ROTATION_MAGNITUDE:
        raise CodedValueError("video rotation magnitude out of range", code=_INVALID_ARGS)
    nearest_right_angle = round(deg / 90.0) * 90
    if abs(deg - nearest_right_angle) > _ROTATION_TOLERANCE_DEG:
        raise CodedValueError("video rotation must be a multiple of 90 degrees", code=_INVALID_ARGS)
    return _ROTATION_MAP[int(nearest_right_angle) % 360]


def extract_video_rotation_deg(stream: Mapping[str, Any]) -> RotationDegrees:
    """Resolve video stream rotation (0/90/180/270) from Display Matrix side data or tags."""
    validated = _require_mapping(stream, "stream")
    for entry in _validated_side_data(validated):
        sd_type = _clean_optional_str(entry.get("side_data_type"), "side_data_type", lowercase=True)
        if sd_type == "display matrix" and entry.get("rotation") is not None:
            return _normalize_rotation(entry["rotation"])
    rotate_val = _normalize_tags_map(validated, "stream").get("rotate")
    return _normalize_rotation(rotate_val) if rotate_val is not None else 0


def extract_pixel_shape(stream: Mapping[str, Any]) -> Fraction:
    """How wide the stream's pixels are for their height: 1 where it says nothing usable."""
    raw = _clean_optional_str(stream.get("sample_aspect_ratio"), "sample_aspect_ratio")
    match = _PIXEL_SHAPE_RE.fullmatch(raw or "")
    shape = Fraction(int(match[1]), int(match[2])) if match else Fraction(1)
    # No camera makes one further off than this, and a wrong tag can say anything.
    return shape if Fraction(1, 4) <= shape <= 4 else Fraction(1)


def effective_display_dimensions(
    width: int,
    height: int,
    rotation_deg: RotationDegrees,
    pixel_shape: Fraction = Fraction(1),
) -> tuple[int, int]:
    """Return display ``(width, height)``: with square pixels, then turned upright."""
    valid_w = _parse_int(width, "width", min_value=1, allow_str=False)
    valid_h = _parse_int(height, "height", min_value=1, allow_str=False)
    if (
        isinstance(rotation_deg, bool)
        or not isinstance(rotation_deg, int)
        or rotation_deg not in _ROTATION_MAP
    ):
        raise CodedValueError("rotation_deg must be one of 0, 90, 180, or 270", code=_INVALID_ARGS)
    return shown_dimensions(valid_w, valid_h, rotation_deg, pixel_shape)


def _relative_divergence(a: float, b: float) -> float:
    return abs(a - b) / max(a, b)


def classify_frame_rate(
    *,
    r_frame_rate: object,
    avg_frame_rate: object,
    nb_frames: object = None,
    duration_sec: object = None,
) -> FrameRateClassification:
    """Classify a video stream as CFR or VFR from FFprobe rate and timing fields."""
    r_frac = parse_ffprobe_fraction(r_frame_rate)
    avg_frac = parse_ffprobe_fraction(avg_frame_rate)
    r_fps = float(r_frac) if r_frac is not None else None
    avg_fps = float(avg_frac) if avg_frac is not None else None
    parsed_frames = _parse_optional_int(nb_frames, "nb_frames", min_value=1, allow_str=True)
    parsed_duration = _parse_optional_finite_float(
        duration_sec, "duration_sec", require_positive=True
    )
    derived_fps: float | None = None
    if parsed_frames is not None and parsed_duration is not None:
        try:
            derived_fps = parsed_frames / parsed_duration
        except OverflowError:
            derived_fps = math.inf
        if not math.isfinite(derived_fps):
            raise CodedValueError("derived frame rate must be finite", code=_INVALID_ARGS)
    if r_fps is None and avg_fps is None and derived_fps is None:
        raise CodedValueError("unable to determine a positive frame rate", code=_INVALID_ARGS)

    if r_fps is not None and r_fps > MAX_REASONABLE_CFR_FPS:
        if avg_fps is not None and avg_fps <= MAX_REASONABLE_CFR_FPS:
            nominal_fps = avg_fps
        elif derived_fps is not None and derived_fps <= MAX_REASONABLE_CFR_FPS:
            nominal_fps = derived_fps
        else:
            nominal_fps = r_fps
        is_vfr, reason = True, "timebase_exceeds_cfr_ceiling"
    elif (
        r_fps is not None
        and avg_fps is not None
        and _relative_divergence(avg_fps, r_fps) > VFR_DIVERGENCE_THRESHOLD
    ):
        nominal_fps, is_vfr, reason = avg_fps, True, "avg_r_frame_rate_diverged"
    elif (
        derived_fps is not None
        and (ref_fps := avg_fps if avg_fps is not None else r_fps) is not None
        and _relative_divergence(derived_fps, ref_fps) > VFR_DIVERGENCE_THRESHOLD
    ):
        nominal_fps, is_vfr, reason = derived_fps, True, "nb_frames_duration_diverged"
    else:
        if avg_fps is not None:
            nominal_fps = avg_fps
        elif r_fps is not None:
            nominal_fps = r_fps
        else:
            assert derived_fps is not None
            nominal_fps = derived_fps
        is_vfr, reason = False, "cfr"

    return FrameRateClassification(
        r_frame_rate=r_fps,
        avg_frame_rate=avg_fps,
        nominal_fps=nominal_fps,
        is_vfr=is_vfr,
        requires_cfr_normalize=is_vfr,
        reason=reason,
    )


def classify_color_profile(stream: Mapping[str, Any]) -> ColorProfile:
    """Classify bit depth, HDR transfer kind, and proxy tone-mapping requirements."""
    validated = _require_mapping(stream, "stream")
    pix_fmt = _clean_optional_str(validated.get("pix_fmt"), "pix_fmt", lowercase=True)
    color_transfer = _clean_optional_str(
        validated.get("color_transfer"), "color_transfer", lowercase=True
    )
    color_primaries = _clean_optional_str(
        validated.get("color_primaries"), "color_primaries", lowercase=True
    )
    color_space = _clean_optional_str(validated.get("color_space"), "color_space", lowercase=True)
    is_10bit = pix_fmt is not None and any(m in pix_fmt for m in _HIGH_BIT_DEPTH_MARKERS)

    has_dolby_vision = False
    for entry in _validated_side_data(validated):
        sd_type = _clean_optional_str(entry.get("side_data_type"), "side_data_type", lowercase=True)
        if sd_type is not None and ("dovi" in sd_type or "dolby vision" in sd_type):
            has_dolby_vision = True
            break

    hdr_kind: HdrKind
    if has_dolby_vision:
        hdr_kind = "dolby_vision"
    elif color_transfer == "smpte2084":
        hdr_kind = "hdr10_pq"
    elif color_transfer == "arib-std-b67":
        hdr_kind = "hlg"
    else:
        hdr_kind = "sdr"

    return ColorProfile(
        pix_fmt=pix_fmt,
        color_transfer=color_transfer,
        color_primaries=color_primaries,
        color_space=color_space,
        is_10bit=is_10bit,
        hdr_kind=hdr_kind,
        requires_tonemap_for_proxy=hdr_kind != "sdr",
    )


def _parse_smpte_timecode(raw: object, source: TimecodeSource) -> ProbeTimecode:
    if not isinstance(raw, str):
        raise CodedValueError("timecode must be a string", code=_INVALID_ARGS)
    if _CONTROL_CHAR_RE.search(raw):
        raise CodedValueError("timecode contains control characters", code=_INVALID_ARGS)
    cleaned = raw.strip(" ")
    match = _SMPTE_TIMECODE_RE.fullmatch(cleaned)
    if match is None:
        raise CodedValueError("timecode is not a valid SMPTE value", code=_INVALID_ARGS)
    return ProbeTimecode(value=cleaned, drop_frame=match.group(1) == ";", source=source)


def extract_probe_timecode(
    video_stream: Mapping[str, Any],
    fmt: Mapping[str, Any] | None = None,
    streams: Sequence[Mapping[str, Any]] = (),
) -> ProbeTimecode | None:
    """Extract and validate SMPTE timecode from video stream, format, or tmcd data stream."""
    v_stream = _require_mapping(video_stream, "video_stream")
    v_fmt = _require_mapping(fmt, "format") if fmt is not None else None
    seq_streams = _require_sequence(streams, "streams")

    video_tc = _normalize_tags_map(v_stream, "video_stream").get("timecode")
    if video_tc is not None:
        return _parse_smpte_timecode(video_tc, "video_stream")

    fmt_tc = _normalize_tags_map(v_fmt, "format").get("timecode")
    if fmt_tc is not None:
        return _parse_smpte_timecode(fmt_tc, "format")

    for stream in _timecode_tracks(seq_streams):
        tmcd_tc = _normalize_tags_map(stream, "tmcd_stream").get("timecode")
        if tmcd_tc is not None:
            return _parse_smpte_timecode(tmcd_tc, "tmcd_stream")
    return None


def _timecode_tracks(streams: Sequence[Any]) -> Iterator[Mapping[str, Any]]:
    for entry in streams:
        stream = _require_mapping(entry, "streams entry")
        if _clean_optional_str(stream.get("codec_type"), "codec_type", lowercase=True) != "data":
            continue
        codec_tag = _clean_optional_str(
            stream.get("codec_tag_string"), "codec_tag_string", lowercase=True
        )
        codec_name = _clean_optional_str(stream.get("codec_name"), "codec_name", lowercase=True)
        if codec_tag == "tmcd" or codec_name == "tmcd":
            yield stream


def timecode_track_rate(payload: Mapping[str, Any]) -> Fraction | None:
    """The frames a second that a file's timecode counts, where it has a track that says so."""
    streams = _require_sequence(payload.get("streams", ()), "streams")
    for stream in _timecode_tracks(streams):
        num, _, den = str(stream.get("avg_frame_rate")).partition("/")
        if num.isdecimal() and den.isdecimal() and int(num) and int(den):
            return Fraction(int(num), int(den))
    return None


def _first_clean_tag(
    stream_tags: Mapping[str, object],
    fmt_tags: Mapping[str, object],
    keys: tuple[str, ...],
    field_name: str,
) -> str | None:
    for key in keys:
        for source in (stream_tags, fmt_tags):
            if key in source and source[key] is not None:
                cleaned = _clean_optional_str(source[key], field_name, lowercase=False)
                if cleaned is not None:
                    return cleaned
    return None


def extract_camera_tags(
    video_stream: Mapping[str, Any],
    fmt: Mapping[str, Any] | None = None,
) -> CameraTags:
    """Extract normalized camera and container metadata tags across stream and format."""
    v_stream = _require_mapping(video_stream, "video_stream")
    v_fmt = _require_mapping(fmt, "format") if fmt is not None else None
    stream_tags = _normalize_tags_map(v_stream, "video_stream")
    fmt_tags = _normalize_tags_map(v_fmt, "format")
    return CameraTags(
        creation_time=_first_clean_tag(stream_tags, fmt_tags, _CREATION_TIME_KEYS, "creation_time"),
        make=_first_clean_tag(stream_tags, fmt_tags, _MAKE_KEYS, "make"),
        model=_first_clean_tag(stream_tags, fmt_tags, _MODEL_KEYS, "model"),
        encoder=_first_clean_tag(stream_tags, fmt_tags, _ENCODER_KEYS, "encoder"),
    )


def _is_marked(stream: Mapping[str, Any], mark: str) -> bool:
    raw_disp = stream.get("disposition")
    if raw_disp is None:
        return False
    value = _require_mapping(raw_disp, "disposition").get(mark)
    return (
        value is not None
        and _parse_int(value, f"disposition.{mark}", min_value=0, allow_str=False) == 1
    )


def _parse_audio_stream(
    stream: Mapping[str, Any], fmt: Mapping[str, Any] | None, fallback_index: int
) -> AudioStreamInfo:
    codec_name = _clean_optional_str(stream.get("codec_name"), "audio codec_name", lowercase=True)
    length = _parse_optional_finite_float(
        stream.get("duration"), "audio duration", require_positive=True
    )
    start = _parse_optional_finite_float(
        stream.get("start_time"), "audio start_time", require_positive=False
    )
    if length is not None:
        end: float | None = (start or 0.0) + length
    else:
        end = _tagged_end_sec(stream, fmt, start or 0.0)
    return AudioStreamInfo(
        stream_index=_parse_stream_index(stream, fallback_index),
        # FFprobe names no codec that FFmpeg can't read, as the spatial sound of an iPhone.
        codec_name=codec_name or UNKNOWN_CODEC,
        sample_rate=_parse_optional_int(
            stream.get("sample_rate"), "sample_rate", min_value=0, allow_str=True
        ),
        channels=_parse_optional_int(
            stream.get("channels"), "channels", min_value=0, allow_str=True
        ),
        channel_layout=_clean_optional_str(
            stream.get("channel_layout"), "channel_layout", lowercase=True
        ),
        duration_sec=length,
        start_time_sec=start,
        is_default=_is_marked(stream, "default"),
        end_sec=end,
        end_is_sure=end is not None and (length is None or "nb_frames" in stream),
    )


def parse_audio_streams(payload: Mapping[str, Any]) -> tuple[AudioStreamInfo, ...]:
    """The sound tracks in an FFprobe JSON payload, also of a file without a picture."""
    streams = _require_sequence(payload.get("streams"), "streams")
    raw_fmt = payload.get("format")
    fmt = _require_mapping(raw_fmt, "format") if raw_fmt is not None else None
    return tuple(
        _parse_audio_stream(_require_mapping(stream, "streams entry"), fmt, pos)
        for pos, stream in enumerate(streams)
        if _clean_optional_str(stream.get("codec_type"), "codec_type", lowercase=True) == "audio"
    )


def parse_video_probe_payload(payload: Mapping[str, Any]) -> VideoProbeMetadata:
    """Parse an FFprobe JSON payload into classified video metadata and refuse RAW codecs."""
    root = _require_mapping(payload, "payload")
    raw_streams = _require_sequence(root.get("streams"), "streams")
    if not raw_streams:
        raise CodedValueError("payload contains no streams", code=_INVALID_ARGS)
    streams = tuple(_require_mapping(entry, "streams entry") for entry in raw_streams)
    raw_fmt = root.get("format")
    fmt = _require_mapping(raw_fmt, "format") if raw_fmt is not None else None

    primary_video: tuple[int, Mapping[str, Any]] | None = None
    for pos, stream in enumerate(streams):
        codec_type = _clean_optional_str(stream.get("codec_type"), "codec_type", lowercase=True)
        if codec_type == "video" and not _is_marked(stream, "attached_pic"):
            primary_video = (pos, stream)
            break

    if primary_video is None:
        raise CodedValueError("This file has no picture, only sound.", code=_INVALID_ARGS)

    video_pos, video_stream = primary_video
    codec_name = _clean_optional_str(video_stream.get("codec_name"), "codec_name", lowercase=True)
    if codec_name is None:
        raise CodedValueError("primary video stream is missing codec_name", code=_INVALID_ARGS)
    codec_tag = _clean_optional_str(
        video_stream.get("codec_tag_string"), "codec_tag_string", lowercase=True
    )
    if codec_name in UNSUPPORTED_RAW_CODECS or (
        codec_tag is not None and codec_tag in UNSUPPORTED_RAW_CODEC_TAGS
    ):
        raise CodedValueError(RAW_REFUSAL_MESSAGE, code=_UNSUPPORTED_CODEC)

    audio_streams = parse_audio_streams(root)
    coded_width = _parse_int(video_stream.get("width"), "width", min_value=1, allow_str=False)
    coded_height = _parse_int(video_stream.get("height"), "height", min_value=1, allow_str=False)
    rotation_deg = extract_video_rotation_deg(video_stream)
    pixel_shape = extract_pixel_shape(video_stream)
    display_width, display_height = effective_display_dimensions(
        coded_width, coded_height, rotation_deg, pixel_shape
    )

    duration_sec = _parse_optional_finite_float(
        _stream_or_format(video_stream, fmt, "duration"), "duration", require_positive=True
    )
    start_time_sec = _parse_optional_finite_float(
        _stream_or_format(video_stream, fmt, "start_time"), "start_time", require_positive=False
    )
    container_start_sec = _parse_optional_finite_float(
        (fmt or {}).get("start_time", start_time_sec), "format start_time", require_positive=False
    )
    file_sec = duration_sec
    if file_sec is not None and video_stream.get("duration") is not None:
        # That is the picture's own length. The file's seconds also count the sound before it.
        file_sec += max(0.0, (start_time_sec or 0.0) - (container_start_sec or 0.0))
    elif file_sec is not None:
        # The sound can go on after the picture, and the file's length counts both.
        end = _tagged_end_sec(video_stream, fmt, start_time_sec or 0.0)
        if end is not None and end > (container_start_sec or 0.0):
            duration_sec = file_sec = min(file_sec, end - (container_start_sec or 0.0))
    has_sync_audio = any(
        a.sample_rate is not None
        and a.channels is not None
        and a.sample_rate > 0
        and a.channels > 0
        for a in audio_streams
    )

    return VideoProbeMetadata(
        video_stream_index=_parse_stream_index(video_stream, video_pos),
        codec_name=codec_name,
        codec_tag=codec_tag,
        coded_width=coded_width,
        coded_height=coded_height,
        display_width=display_width,
        display_height=display_height,
        rotation_deg=rotation_deg,
        pixel_shape=pixel_shape,
        duration_sec=file_sec,
        start_time_sec=start_time_sec,
        container_start_sec=container_start_sec or 0.0,
        frame_rate=classify_frame_rate(
            r_frame_rate=video_stream.get("r_frame_rate"),
            avg_frame_rate=video_stream.get("avg_frame_rate"),
            nb_frames=video_stream.get("nb_frames"),
            duration_sec=duration_sec,
        ),
        color=classify_color_profile(video_stream),
        timecode=extract_probe_timecode(video_stream, fmt=fmt, streams=streams),
        camera_tags=extract_camera_tags(video_stream, fmt=fmt),
        audio_streams=audio_streams,
        has_sync_audio=has_sync_audio,
    )


_HDR_WIRE: dict[str, Literal["hlg", "pq", "dv"]] = {
    "hlg": "hlg",
    "hdr10_pq": "pq",
    "dolby_vision": "dv",
}


def video_stream_info_from_probe(meta: VideoProbeMetadata) -> VideoStreamInfo:
    """Convert parsed FFprobe metadata into the project ``VideoStreamInfo`` model."""
    fps = Fraction(meta.frame_rate.nominal_fps).limit_denominator(1001)
    if fps.numerator <= 0 or fps.denominator <= 0:
        raise CodedValueError(
            f"Video frame rate {meta.frame_rate.nominal_fps!r} is not supported.",
            code=_INVALID_ARGS,
        )
    color = {
        key: value
        for key, value in (
            ("transfer", meta.color.color_transfer),
            ("primaries", meta.color.color_primaries),
            ("space", meta.color.color_space),
        )
        if value
    }
    return VideoStreamInfo(
        codec=meta.codec_name,
        width=meta.coded_width,
        height=meta.coded_height,
        fps_num=fps.numerator,
        fps_den=fps.denominator,
        vfr=meta.frame_rate.is_vfr,
        rotation=meta.rotation_deg,
        sar_num=meta.pixel_shape.numerator,
        sar_den=meta.pixel_shape.denominator,
        duration_sec=meta.duration_sec or 0.0,
        start_pts_sec=meta.container_start_sec,
        pix_fmt=meta.color.pix_fmt,
        hdr=_HDR_WIRE.get(meta.color.hdr_kind),
        color=color or None,
        timecode=meta.timecode.value if meta.timecode is not None else None,
    )
