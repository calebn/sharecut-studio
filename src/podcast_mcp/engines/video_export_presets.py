"""Pure video export presets, H.264 level/tier availability, and 60s chunk partitioner (VID-11).

Composes directly with :mod:`podcast_mcp.engines.video_encoder_tier` (``EncoderTier``,
``VideoEncoderProbe``) and :mod:`podcast_mcp.engines.video_reframe` (``AspectRatio``) with
zero duplicated encoder or aspect definitions:
- Implements ``D-video-encoder-ladder`` H.264 level/profile rules (4K<=30 L5.1 ``avc1.640033``,
  4K50/60 L5.2 ``avc1.640034``, 1080p60 L4.2 ``avc1.64002a``, 1080p<=30 L4.0 ``avc1.640028``,
  OpenH264 Constrained Baseline ``avc1.42e0...`` per Spike S10 #6061, HEVC gated on hardware
  + explicit legal clearance, and GPL encoders always refused).
- Implements ``D-video-4k-policy`` phone 4K->1080p step-down with an explicit user-facing label.
- Provides a frame-exact 60s chunked-render partitioner with deterministic per-chunk hashes
  so interrupted or single-edit exports resume cleanly without frame drift.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Callable
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Literal

from podcast_mcp.engines.video_encoder_tier import EncoderTier, VideoEncoderProbe
from podcast_mcp.engines.video_reframe import AspectRatio
from podcast_mcp.util.coded_error import CodedValueError

VideoCodec = Literal["h264", "hevc"]
VideoProfile = Literal["high", "constrained_baseline", "main"]
PresetId = Literal[
    "youtube_4k",
    "youtube_1080p",
    "social_vertical",
    "social_square",
    "social_portrait",
]

OPENH264_MAX_PIXELS = 1920 * 1080
OPENH264_MAX_BITRATE_KBPS = 12_000
PHONE_MAX_EXPORT_WIDTH = 1920
PHONE_MAX_EXPORT_HEIGHT = 1080
PHONE_STEP_DOWN_LABEL = "1080p on phone (4K exports on desktop)"
DEFAULT_CHUNK_DURATION_SEC = 60.0
CHUNK_HASH_VERSION = "v1"

_GPL_ENCODERS: frozenset[str] = frozenset({"libx264", "libx264rgb", "libx265"})
_FOUR_K_PIXELS = 3840 * 2160
_HIGH_FPS_THRESHOLD = 30.5

_KNOWN_RATIONAL_FPS: tuple[tuple[float, int, int], ...] = (
    (23.976, 24000, 1001),
    (24.0, 24, 1),
    (25.0, 25, 1),
    (29.97, 30000, 1001),
    (30.0, 30, 1),
    (50.0, 50, 1),
    (59.94, 60000, 1001),
    (60.0, 60, 1),
)


@dataclass(frozen=True)
class FrameRate:
    """Exact rational video frame rate (numerator / denominator)."""

    num: int
    den: int = 1

    def __post_init__(self) -> None:
        if self.num <= 0 or self.den <= 0:
            raise CodedValueError(
                f"frame rate must be positive, got {self.num}/{self.den}",
                code="invalid_frame_rate",
            )

    @property
    def fraction(self) -> Fraction:
        return Fraction(self.num, self.den)

    @property
    def fps(self) -> float:
        return self.num / self.den

    def ffmpeg_r(self) -> str:
        return f"{self.num}/{self.den}" if self.den != 1 else str(self.num)

    def to_dict(self) -> dict[str, int | float]:
        return {"num": self.num, "den": self.den, "fps": self.fps}


def parse_frame_rate(value: FrameRate | Fraction | tuple[int, int] | int | float) -> FrameRate:
    """Normalize integer, rational, or standard fractional (23.976/29.97/59.94) FPS."""
    if isinstance(value, FrameRate):
        return value
    if isinstance(value, Fraction):
        return FrameRate(value.numerator, value.denominator)
    if isinstance(value, tuple):
        if len(value) != 2:
            raise CodedValueError(
                f"frame rate tuple must be (num, den), got {value!r}",
                code="invalid_frame_rate",
            )
        return FrameRate(int(value[0]), int(value[1]))
    if isinstance(value, int) and not isinstance(value, bool):
        return FrameRate(value, 1)
    if isinstance(value, float):
        if not math.isfinite(value) or value <= 0.0:
            raise CodedValueError(
                f"frame rate must be finite and positive, got {value}",
                code="invalid_frame_rate",
            )
        for approx, num, den in _KNOWN_RATIONAL_FPS:
            if abs(value - approx) <= 0.01:
                return FrameRate(num, den)
        frac = Fraction(value).limit_denominator(1001)
        return FrameRate(frac.numerator, frac.denominator)
    raise CodedValueError(f"unsupported frame rate {value!r}", code="invalid_frame_rate")


@dataclass(frozen=True)
class VideoExportPreset:
    """Named video export preset specification."""

    id: PresetId
    label: str
    width: int
    height: int
    aspect: AspectRatio
    codec: VideoCodec
    video_bitrate_kbps: int
    video_maxrate_kbps: int
    audio_bitrate_kbps: int = 192
    default_fps: int = 30

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "width": self.width,
            "height": self.height,
            "aspect": self.aspect,
            "codec": self.codec,
            "video_bitrate_kbps": self.video_bitrate_kbps,
            "video_maxrate_kbps": self.video_maxrate_kbps,
            "audio_bitrate_kbps": self.audio_bitrate_kbps,
            "default_fps": self.default_fps,
        }


VIDEO_EXPORT_PRESETS: dict[PresetId, VideoExportPreset] = {
    "youtube_4k": VideoExportPreset(
        id="youtube_4k",
        label="YouTube 4K",
        width=3840,
        height=2160,
        aspect="16:9",
        codec="h264",
        video_bitrate_kbps=20_000,
        video_maxrate_kbps=24_000,
    ),
    "youtube_1080p": VideoExportPreset(
        id="youtube_1080p",
        label="YouTube 1080p",
        width=1920,
        height=1080,
        aspect="16:9",
        codec="h264",
        video_bitrate_kbps=10_000,
        video_maxrate_kbps=12_000,
    ),
    "social_vertical": VideoExportPreset(
        id="social_vertical",
        label="Social Vertical (9:16)",
        width=1080,
        height=1920,
        aspect="9:16",
        codec="h264",
        video_bitrate_kbps=8_000,
        video_maxrate_kbps=10_000,
    ),
    "social_square": VideoExportPreset(
        id="social_square",
        label="Social Square (1:1)",
        width=1080,
        height=1080,
        aspect="1:1",
        codec="h264",
        video_bitrate_kbps=6_000,
        video_maxrate_kbps=8_000,
    ),
    "social_portrait": VideoExportPreset(
        id="social_portrait",
        label="Social Portrait (4:5)",
        width=1080,
        height=1350,
        aspect="4:5",
        codec="h264",
        video_bitrate_kbps=7_000,
        video_maxrate_kbps=9_000,
    ),
}
_PRESET_LOOKUP: dict[str, VideoExportPreset] = {str(k): v for k, v in VIDEO_EXPORT_PRESETS.items()}


def get_export_preset(preset_id: str) -> VideoExportPreset:
    """Look up a built-in export preset by id or raise ``CodedValueError``."""
    preset = _PRESET_LOOKUP.get(preset_id.strip())
    if preset is not None:
        return preset
    allowed = ", ".join(VIDEO_EXPORT_PRESETS)
    raise CodedValueError(
        f"unknown video export preset {preset_id!r}; expected one of: {allowed}",
        code="unknown_export_preset",
    )


def list_export_presets() -> tuple[VideoExportPreset, ...]:
    """Return built-in video export presets in stable catalog order."""
    return tuple(VIDEO_EXPORT_PRESETS.values())


@dataclass(frozen=True)
class H264LevelSpec:
    """Resolved H.264 level, profile, and RFC 6381 codec string."""

    level: str
    level_idc: int
    profile: VideoProfile
    codec_string: str
    max_bitrate_kbps: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "level_idc": self.level_idc,
            "profile": self.profile,
            "codec_string": self.codec_string,
            "max_bitrate_kbps": self.max_bitrate_kbps,
        }


def resolve_h264_level(
    width: int,
    height: int,
    fps: FrameRate | Fraction | tuple[int, int] | int | float,
    *,
    tier: EncoderTier = "hw",
) -> H264LevelSpec:
    """Resolve H.264 level & RFC 6381 codec string per ``D-video-encoder-ladder``."""
    if width <= 0 or height <= 0:
        raise CodedValueError(
            f"export dimensions must be positive, got {width}x{height}",
            code="invalid_frame_dimensions",
        )
    if tier == "none":
        raise CodedValueError(
            "cannot resolve H.264 profile when no video encoder tier is available",
            code="video_encoder_unavailable",
        )
    rate = parse_frame_rate(fps)
    pixels = width * height
    is_4k = pixels >= _FOUR_K_PIXELS or max(width, height) >= 3840
    high_fps = rate.fps > _HIGH_FPS_THRESHOLD

    if is_4k:
        level, level_idc = ("5.2", 0x34) if high_fps else ("5.1", 0x33)
    else:
        level, level_idc = ("4.2", 0x2A) if high_fps else ("4.0", 0x28)

    if tier == "openh264":
        if pixels > OPENH264_MAX_PIXELS:
            raise CodedValueError(
                f"OpenH264 software encoding supports up to 1080p, got {width}x{height}",
                code="openh264_resolution_unsupported",
            )
        return H264LevelSpec(
            level=level,
            level_idc=level_idc,
            profile="constrained_baseline",
            codec_string=f"avc1.42e0{level_idc:02x}",
            max_bitrate_kbps=OPENH264_MAX_BITRATE_KBPS,
        )

    return H264LevelSpec(
        level=level,
        level_idc=level_idc,
        profile="high",
        codec_string=f"avc1.6400{level_idc:02x}",
        max_bitrate_kbps=None,
    )


def _hevc_codec_string(width: int, height: int, fps: float) -> tuple[str, str]:
    is_4k = (width * height) >= _FOUR_K_PIXELS or max(width, height) >= 3840
    high_fps = fps > _HIGH_FPS_THRESHOLD
    if is_4k:
        return ("5.1", "hvc1.1.6.L153.B0") if high_fps else ("5.0", "hvc1.1.6.L150.B0")
    return ("4.1", "hvc1.1.6.L123.B0") if high_fps else ("4.0", "hvc1.1.6.L120.B0")


@dataclass(frozen=True)
class PresetAvailability:
    """Resolved preset availability and effective encoding parameters for UI/export."""

    preset_id: str
    available: bool
    unavailable_reason: str | None
    effective_width: int
    effective_height: int
    effective_bitrate_kbps: int
    effective_maxrate_kbps: int
    stepped_down: bool
    step_down_label: str | None
    codec_string: str | None
    h264_level: str | None
    profile: VideoProfile | None
    encoder_tier: EncoderTier
    encoder_name: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "preset_id": self.preset_id,
            "available": self.available,
            "unavailable_reason": self.unavailable_reason,
            "effective_width": self.effective_width,
            "effective_height": self.effective_height,
            "effective_bitrate_kbps": self.effective_bitrate_kbps,
            "effective_maxrate_kbps": self.effective_maxrate_kbps,
            "stepped_down": self.stepped_down,
            "step_down_label": self.step_down_label,
            "codec_string": self.codec_string,
            "h264_level": self.h264_level,
            "profile": self.profile,
            "encoder_tier": self.encoder_tier,
            "encoder_name": self.encoder_name,
        }


def _apply_phone_step_down(
    preset: VideoExportPreset,
    *,
    is_phone: bool,
) -> tuple[int, int, int, int, bool, str | None]:
    if not is_phone:
        return (
            preset.width,
            preset.height,
            preset.video_bitrate_kbps,
            preset.video_maxrate_kbps,
            False,
            None,
        )
    exceeds_phone = (
        max(preset.width, preset.height) > PHONE_MAX_EXPORT_WIDTH
        or min(preset.width, preset.height) > PHONE_MAX_EXPORT_HEIGHT
    )
    if not exceeds_phone:
        return (
            preset.width,
            preset.height,
            preset.video_bitrate_kbps,
            preset.video_maxrate_kbps,
            False,
            None,
        )
    if preset.width >= preset.height:
        w, h = PHONE_MAX_EXPORT_WIDTH, PHONE_MAX_EXPORT_HEIGHT
    else:
        w, h = PHONE_MAX_EXPORT_HEIGHT, PHONE_MAX_EXPORT_WIDTH
    return (
        w,
        h,
        min(preset.video_bitrate_kbps, 10_000),
        min(preset.video_maxrate_kbps, 12_000),
        True,
        PHONE_STEP_DOWN_LABEL,
    )


def _unavailable(
    preset: VideoExportPreset,
    probe: VideoEncoderProbe,
    dims: tuple[int, int, int, int, bool, str | None],
    reason: str,
) -> PresetAvailability:
    w, h, br, maxr, stepped, label = dims
    return PresetAvailability(
        preset_id=preset.id,
        available=False,
        unavailable_reason=reason,
        effective_width=w,
        effective_height=h,
        effective_bitrate_kbps=br,
        effective_maxrate_kbps=maxr,
        stepped_down=stepped,
        step_down_label=label,
        codec_string=None,
        h264_level=None,
        profile=None,
        encoder_tier=probe.tier,
        encoder_name=probe.encoder,
    )


def resolve_preset_availability(
    preset: VideoExportPreset,
    probe: VideoEncoderProbe,
    *,
    fps: FrameRate | Fraction | tuple[int, int] | int | float | None = None,
    is_phone: bool = False,
    hevc_allowed: bool = False,
) -> PresetAvailability:
    """Determine whether ``preset`` can export on ``probe`` and its effective settings."""
    rate = parse_frame_rate(preset.default_fps if fps is None else fps)
    dims = _apply_phone_step_down(preset, is_phone=is_phone)
    w, h, br, maxr, stepped, label = dims

    if probe.encoder and probe.encoder.strip().lower() in _GPL_ENCODERS:
        return _unavailable(preset, probe, dims, "GPL video encoders are disabled by build policy.")

    if probe.tier == "none" or not probe.encoder:
        return _unavailable(
            preset,
            probe,
            dims,
            "No compatible video encoder is available on this machine.",
        )

    if preset.codec == "hevc":
        if not hevc_allowed:
            return _unavailable(
                preset,
                probe,
                dims,
                "HEVC export is disabled until legal clearance is enabled.",
            )
        if probe.tier != "hw":
            return _unavailable(
                preset,
                probe,
                dims,
                "HEVC export requires a hardware video encoder.",
            )
        hevc_level, hevc_codec = _hevc_codec_string(w, h, rate.fps)
        return PresetAvailability(
            preset_id=preset.id,
            available=True,
            unavailable_reason=None,
            effective_width=w,
            effective_height=h,
            effective_bitrate_kbps=br,
            effective_maxrate_kbps=maxr,
            stepped_down=stepped,
            step_down_label=label,
            codec_string=hevc_codec,
            h264_level=hevc_level,
            profile="main",
            encoder_tier=probe.tier,
            encoder_name=probe.encoder,
        )

    if probe.tier == "openh264" and (w * h) > OPENH264_MAX_PIXELS:
        return _unavailable(
            preset,
            probe,
            dims,
            "4K export requires a hardware video encoder; OpenH264 software supports up to 1080p.",
        )

    spec = resolve_h264_level(w, h, rate, tier=probe.tier)
    eff_br = min(br, spec.max_bitrate_kbps) if spec.max_bitrate_kbps is not None else br
    eff_maxr = min(maxr, spec.max_bitrate_kbps) if spec.max_bitrate_kbps is not None else maxr
    return PresetAvailability(
        preset_id=preset.id,
        available=True,
        unavailable_reason=None,
        effective_width=w,
        effective_height=h,
        effective_bitrate_kbps=eff_br,
        effective_maxrate_kbps=eff_maxr,
        stepped_down=stepped,
        step_down_label=label,
        codec_string=spec.codec_string,
        h264_level=spec.level,
        profile=spec.profile,
        encoder_tier=probe.tier,
        encoder_name=probe.encoder,
    )


@dataclass(frozen=True)
class ExportChunk:
    """One deterministic, frame-exact render chunk in a chunked video export."""

    index: int
    start_frame: int
    end_frame: int
    frame_count: int
    start_sec: float
    end_sec: float
    duration_sec: float
    chunk_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "start_frame": self.start_frame,
            "end_frame": self.end_frame,
            "frame_count": self.frame_count,
            "start_sec": self.start_sec,
            "end_sec": self.end_sec,
            "duration_sec": self.duration_sec,
            "chunk_hash": self.chunk_hash,
        }


@dataclass(frozen=True)
class ChunkedExportPlan:
    """Complete deterministic chunk partition for a constant-FPS video export."""

    duration_sec: float
    fps: FrameRate
    total_frames: int
    chunk_duration_sec: float
    chunks: tuple[ExportChunk, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "duration_sec": self.duration_sec,
            "fps": self.fps.to_dict(),
            "total_frames": self.total_frames,
            "chunk_duration_sec": self.chunk_duration_sec,
            "chunks": [c.to_dict() for c in self.chunks],
        }


SubplanDigestFn = Callable[[int, float, float], str]


def _chunk_digest(
    *,
    context_key: str,
    fps: FrameRate,
    start_frame: int,
    end_frame: int,
    subplan_digest: str,
) -> str:
    h = hashlib.sha256()
    raw = (
        f"sharecut-vchunk-{CHUNK_HASH_VERSION}\0{context_key}\0"
        f"{fps.num}/{fps.den}\0{start_frame}\0{end_frame}\0{subplan_digest}"
    )
    h.update(raw.encode("utf-8"))
    return h.hexdigest()


def plan_export_chunks(
    duration_sec: float,
    fps: FrameRate | Fraction | tuple[int, int] | int | float,
    *,
    chunk_duration_sec: float = DEFAULT_CHUNK_DURATION_SEC,
    context_key: str = "",
    subplan_digest_fn: SubplanDigestFn | None = None,
) -> ChunkedExportPlan:
    """Partition ``[0.0, duration_sec)`` into frame-exact 60s chunks with deterministic hashes."""
    if not math.isfinite(duration_sec) or duration_sec < 0.0:
        raise CodedValueError(
            f"duration_sec must be finite and >= 0, got {duration_sec}",
            code="invalid_duration",
        )
    if not math.isfinite(chunk_duration_sec) or chunk_duration_sec <= 0.0:
        raise CodedValueError(
            f"chunk_duration_sec must be finite and positive, got {chunk_duration_sec}",
            code="invalid_chunk_duration",
        )
    rate = parse_frame_rate(fps)
    fps_frac = rate.fraction
    if duration_sec == 0.0:
        return ChunkedExportPlan(
            duration_sec=0.0,
            fps=rate,
            total_frames=0,
            chunk_duration_sec=chunk_duration_sec,
            chunks=(),
        )

    duration_frac = Fraction(str(duration_sec))
    chunk_dur_frac = Fraction(str(chunk_duration_sec))
    total_frames = max(1, round(duration_frac * fps_frac))
    chunk_count = max(1, math.ceil(duration_frac / chunk_dur_frac))

    chunks: list[ExportChunk] = []
    start_frame = 0
    for idx in range(chunk_count):
        if start_frame >= total_frames:
            break
        if idx == chunk_count - 1:
            end_frame = total_frames
        else:
            target = round(Fraction(idx + 1) * chunk_dur_frac * fps_frac)
            end_frame = min(total_frames, max(start_frame + 1, target))
        start_sec = float(Fraction(start_frame) / fps_frac)
        end_sec = float(Fraction(end_frame) / fps_frac)
        sub_digest = subplan_digest_fn(idx, start_sec, end_sec) if subplan_digest_fn else ""
        digest = _chunk_digest(
            context_key=context_key,
            fps=rate,
            start_frame=start_frame,
            end_frame=end_frame,
            subplan_digest=sub_digest,
        )
        chunks.append(
            ExportChunk(
                index=idx,
                start_frame=start_frame,
                end_frame=end_frame,
                frame_count=end_frame - start_frame,
                start_sec=start_sec,
                end_sec=end_sec,
                duration_sec=end_sec - start_sec,
                chunk_hash=digest,
            )
        )
        start_frame = end_frame

    return ChunkedExportPlan(
        duration_sec=duration_sec,
        fps=rate,
        total_frames=total_frames,
        chunk_duration_sec=chunk_duration_sec,
        chunks=tuple(chunks),
    )


def chunks_to_render(
    plan: ChunkedExportPlan,
    verified_hashes: AbstractSet[str],
) -> tuple[ExportChunk, ...]:
    """Return only chunks whose ``chunk_hash`` is not already verified on disk (resumable export)."""
    return tuple(c for c in plan.chunks if c.chunk_hash not in verified_hashes)
