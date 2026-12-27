"""Shared validation, escaping, encoder policy, and digest helpers for video FFmpeg argvs."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Sequence
from pathlib import Path

from podcast_mcp.engines.video_colors import SourceColors
from podcast_mcp.engines.video_encoder_tier import EncoderTier, VideoEncoderProbe
from podcast_mcp.engines.video_export_presets import OPENH264_MAX_BITRATE_KBPS, VideoCodec
from podcast_mcp.engines.video_reframe import OverlayCrop, PixelCrop, WholePicture
from podcast_mcp.util.coded_error import CodedValueError

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_SCHEME_PREFIX_RE = re.compile(r"\A[A-Za-z][A-Za-z0-9+.-]+:")
_WINDOWS_DRIVE_RE = re.compile(r"\A[A-Za-z]:[/\\]")
_IN_PROCESS_FFMPEG_BIN = "in-process:ffmpeg"
_GPL_ENCODERS: frozenset[str] = frozenset({"libx264", "libx264rgb", "libx265"})
_ALLOWED_H264_HW: frozenset[str] = frozenset(
    {"h264_videotoolbox", "h264_nvenc", "h264_qsv", "h264_vaapi", "h264_amf", "h264_mf"}
)
_ALLOWED_HEVC_HW: frozenset[str] = frozenset(
    {"hevc_videotoolbox", "hevc_nvenc", "hevc_qsv", "hevc_vaapi", "hevc_amf", "hevc_mf"}
)
_ALLOWED_SW: frozenset[str] = frozenset({"libopenh264"})
_L1_ESCAPES: tuple[tuple[str, str], ...] = (
    ("\\", "\\\\"),
    (":", "\\:"),
    ("'", "\\'"),
    ("%", "\\%"),
)
_L2_ESCAPES: tuple[tuple[str, str], ...] = (
    ("\\", "\\\\"),
    ("'", "\\'"),
    ("[", "\\["),
    ("]", "\\]"),
    (";", "\\;"),
    (",", "\\,"),
)
_COMMON_HEAD: tuple[str, ...] = ("-hide_banner", "-nostdin", "-y")
_EPS = 1e-9
#: FFmpeg takes a picture that names no colors for BT.601, and changes those drawn onto it.
BT709_TAG = "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709"
#: The colors that a JPEG stands for.
_JPEG_COLORS = "scale=out_color_matrix=bt601:out_range=full"


def _invalid(message: str) -> CodedValueError:
    return CodedValueError(message, code="invalid_arguments")


def _bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise _invalid(f"{name} must be a bool, got {value!r}")
    return value


def _int(value: int, name: str, *, minimum: int = 0, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise _invalid(f"{name} must be an integer >= {minimum}, got {value!r}")
    if maximum is not None and value > maximum:
        raise _invalid(f"{name} must be <= {maximum}, got {value!r}")
    return value


def _flt(value: float, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid(f"{name} must be a finite number, got {value!r}")
    out = float(value)
    if not math.isfinite(out) or (out <= 0.0 if positive else out < 0.0):
        raise _invalid(f"{name} must be finite and {'> 0' if positive else '>= 0'}, got {value!r}")
    return 0.0 if out == 0.0 else out


def validate_cli_path(
    path: str | Path, name: str = "path", *, allow_in_process_bin: bool = False
) -> str:
    """Validate a CLI path/binary rejecting control chars, flags, and FFmpeg avio URLs."""
    if not isinstance(path, (str, Path)):
        raise _invalid(f"{name} must be a str or Path")
    raw = str(path)
    if not raw or _CONTROL_RE.search(raw) or not raw.strip():
        raise _invalid(f"{name} must be non-empty and free of control characters")
    if raw.startswith("-") or raw.lstrip().startswith("-"):
        raise _invalid(f"{name} must not start with '-' (option injection guard): {raw!r}")
    if allow_in_process_bin and raw == _IN_PROCESS_FFMPEG_BIN:
        return raw
    if "://" in raw or raw.lower().startswith("subfile,"):
        raise _invalid(f"{name} must not use an FFmpeg avio protocol/URL: {raw!r}")
    first_sep = min(
        (raw.index(sep) for sep in ("/", "\\") if sep in raw),
        default=len(raw),
    )
    head = raw[:first_sep]
    if _SCHEME_PREFIX_RE.match(head):
        raise _invalid(f"{name} must not use a protocol prefix: {raw!r}")
    if ":" in head and not _WINDOWS_DRIVE_RE.match(raw):
        raise _invalid(f"{name} contains an unanchored colon prefix before path separator: {raw!r}")
    return raw


def escape_ffmpeg_filter_text(text: str) -> str:
    """Apply FFmpeg 2-level filtergraph/AVOption escaping; rejects control chars/newlines."""
    if not isinstance(text, str) or _CONTROL_RE.search(text):
        raise _invalid("filter text must be a string without control characters or line breaks")
    out = text
    for old, new in _L1_ESCAPES:
        out = out.replace(old, new)
    if out.endswith(" "):
        out = out[:-1] + "\\ "
    if out.startswith(" "):
        out = "\\" + out
    for old, new in _L2_ESCAPES:
        out = out.replace(old, new)
    if out.endswith(" "):
        out = out[:-1] + "\\ "
    return out


def escape_ffmpeg_filter_path(path: str | Path) -> str:
    """Validate and 2-level-escape a filesystem path for FFmpeg filter options (``ass=``)."""
    return escape_ffmpeg_filter_text(validate_cli_path(path, "filter_path"))


_FONTS_DIR = escape_ffmpeg_filter_path(Path(__file__).resolve().parents[2] / "fonts" / "video")


def ass_filter(script: str | Path, *, see_through: bool = False) -> str:
    """The ``ass`` filter that draws *script*, with the fonts ShareCut brings.

    Without them libass puts another font in place of Inter where that isn't installed, so
    captions would look different on every computer. *see_through* also draws the text into
    the alpha channel, for a picture on nothing.
    """
    options = f"filename={escape_ffmpeg_filter_path(script)}:fontsdir={_FONTS_DIR}"
    return f"ass={options}:alpha=1" if see_through else f"ass={options}"


def bt709_steps(colors: SourceColors | None) -> list[str]:
    """Filters that make the picture of a file with *colors* BT.709, none for ``None``.

    They go after the scaling, where there are fewer pixels, and before anything is drawn on it.
    """
    if colors is None:
        return []
    if colors.table is None:
        given = "" if colors.named else "in_color_matrix=bt709:"
        return [f"scale={given}out_color_matrix=bt709:out_range=tv", BT709_TAG]
    return [
        # A phone's file says its own colors, but not every camera's does.
        "scale=in_color_matrix=bt2020",
        "format=gbrp10le",
        f"lut3d=file={escape_ffmpeg_filter_path(colors.table)}:interp=tetrahedral",
        "scale=out_color_matrix=bt709:out_range=tv",
        "format=yuv420p",
        BT709_TAG,
        "sidedata=mode=delete",  # how bright the HDR picture was meant to be
    ]


def fit_steps(
    crop: PixelCrop | OverlayCrop | WholePicture | None,
    width: int,
    height: int,
    colors: SourceColors | None = None,
) -> list[str]:
    """Bring a picture to *width* x *height*: a part of it, or all of it with room beside it."""
    if isinstance(crop, WholePicture):
        # The room comes last, so no color table turns its black into something else.
        return [
            crop.scale_filter(width, height),
            *bt709_steps(colors),
            crop.pad_filter(width, height),
        ]
    crop_step = [crop.ffmpeg_filter()] if crop is not None else []
    return [*crop_step, f"scale={width}:{height}:flags=lanczos", *bt709_steps(colors)]


def _reject_gpl_encoder(encoder: str | None) -> None:
    if encoder is None:
        return
    norm = encoder.strip().lower()
    if norm in _GPL_ENCODERS or "libx264" in norm or "libx265" in norm:
        raise _invalid(f"GPL video encoder {encoder!r} is forbidden")


def resolve_safe_video_encoder(
    probe: VideoEncoderProbe,
    *,
    codec: VideoCodec = "h264",
    allow_hevc_hardware: bool = False,
    hevc_legal_cleared: bool = False,
    hevc_encoder: str | None = None,
) -> tuple[str, EncoderTier]:
    """Validate encoder selection against GPL refusal, OpenH264 rules, and HEVC gating."""
    if not isinstance(probe, VideoEncoderProbe):
        raise _invalid("probe must be a VideoEncoderProbe")
    _bool(allow_hevc_hardware, "allow_hevc_hardware")
    _bool(hevc_legal_cleared, "hevc_legal_cleared")
    _reject_gpl_encoder(probe.encoder)
    _reject_gpl_encoder(hevc_encoder)

    if codec not in ("h264", "hevc"):
        raise _invalid(f"unsupported video codec {codec!r}")
    if probe.tier == "none" or not probe.encoder:
        raise _invalid("no video encoder tier available")

    base_enc = probe.encoder.strip()
    if codec == "hevc":
        if probe.tier != "hw" or not allow_hevc_hardware or not hevc_legal_cleared:
            raise _invalid(
                "HEVC requires hardware tier, allow_hevc_hardware=True, and legal clearance"
            )
        candidate = (
            hevc_encoder.strip()
            if hevc_encoder is not None
            else (
                f"hevc_{base_enc.removeprefix('h264_')}"
                if base_enc.startswith("h264_")
                else base_enc
            )
        )
        _reject_gpl_encoder(candidate)
        if candidate not in _ALLOWED_HEVC_HW:
            raise _invalid(f"unsupported hardware HEVC encoder {candidate!r}")
        return candidate, "hw"

    if probe.tier == "hw":
        if base_enc not in _ALLOWED_H264_HW:
            raise _invalid(f"unsupported hardware H.264 encoder {base_enc!r}")
        return base_enc, "hw"
    if probe.tier == "openh264":
        if base_enc not in _ALLOWED_SW:
            raise _invalid(f"unsupported software H.264 encoder {base_enc!r}")
        return base_enc, "openh264"
    raise _invalid(f"unsupported encoder tier {probe.tier!r}")


def _video_encoder_flags(
    encoder: str,
    tier: EncoderTier,
    *,
    codec: VideoCodec = "h264",
    bitrate_kbps: int,
    maxrate_kbps: int,
    gop_frames: int,
    keyframe_interval_sec: float,
    profile: str | None = None,
    level: str | None = None,
) -> list[str]:
    br = _int(bitrate_kbps, "bitrate_kbps", minimum=1)
    maxr = max(br, _int(maxrate_kbps, "maxrate_kbps", minimum=1))
    if tier == "openh264":
        br = min(br, OPENH264_MAX_BITRATE_KBPS)
        maxr = min(maxr, OPENH264_MAX_BITRATE_KBPS)
    flags = ["-c:v", encoder]
    if codec == "hevc":
        flags.extend(["-tag:v", "hvc1"])
    eff_profile = "constrained_baseline" if tier == "openh264" else profile
    if eff_profile:
        flags.extend(["-profile:v", eff_profile])
    if level:
        flags.extend(["-level:v", level])
    flags.extend(
        [
            "-b:v",
            f"{br}k",
            "-maxrate",
            f"{maxr}k",
            "-bufsize",
            f"{maxr * 2}k",
            "-g",
            str(_int(gop_frames, "gop_frames", minimum=1)),
            "-force_key_frames",
            f"expr:gte(t,n_forced*{keyframe_interval_sec:g})",
            "-pix_fmt",
            "yuv420p",
        ]
    )
    return flags


def ffmpeg_args_digest(argv: Sequence[str]) -> str:
    """Return a deterministic 64-char SHA-256 hex digest for an FFmpeg argv sequence."""
    if isinstance(argv, (str, bytes)) or not argv:
        raise _invalid("argv must be a non-empty sequence of strings")
    items: list[str] = []
    for tok in argv:
        if not isinstance(tok, str) or _CONTROL_RE.search(tok):
            raise _invalid("every argv token must be a control-character-free string")
        items.append(tok)
    raw = json.dumps(items, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
