"""Pure FFmpeg argv builders for video proxies, sprites, stills, chunks, and mux (VID-11).

Lives natively inside ``engines/ffmpeg/`` (exempt in ``test_ffmpeg_argv_engine_only.py``),
routes every seek through :class:`podcast_mcp.engines.media_seek.MediaSeek`
(``test_timebase_guards.py``), performs ZERO subprocess execution and ZERO filesystem
writes, and composes our merged pure video engines:
- :mod:`podcast_mcp.engines.video_encoder_tier`
- :mod:`podcast_mcp.engines.video_export_presets`
- :mod:`podcast_mcp.engines.video_proxy_plan`
- :mod:`podcast_mcp.engines.video_reframe`
- :mod:`podcast_mcp.engines.video_overlays`
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Literal

from podcast_mcp.engines.media_seek import MediaSeek
from podcast_mcp.engines.video_encoder_tier import EncoderTier, VideoEncoderProbe
from podcast_mcp.engines.video_export_presets import (
    OPENH264_MAX_BITRATE_KBPS,
    ExportChunk,
    FrameRate,
    PresetAvailability,
    VideoCodec,
    VideoExportPreset,
    parse_frame_rate,
)
from podcast_mcp.engines.video_overlays import MediaOverlayContent, OverlayRect, VideoOverlay
from podcast_mcp.engines.video_proxy_plan import (
    DEFAULT_SPRITE_INTERVAL_SEC,
    DEFAULT_SPRITE_TILE_HEIGHT,
    DEFAULT_SPRITE_TILE_WIDTH,
    PROXY_TIER_SPECS,
    FullResStillPlan,
    ProxyTier,
    SpriteSheetPlan,
    compute_proxy_dimensions,
)
from podcast_mcp.engines.video_reframe import PixelCrop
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


def build_proxy_transcode_args(
    source_path: str | Path,
    output_path: str | Path,
    *,
    tier: ProxyTier,
    source_width: int,
    source_height: int,
    probe: VideoEncoderProbe,
    fps: FrameRate | Fraction | tuple[int, int] | int | float = 30,
    start_sec: float | None = None,
    duration_sec: float | None = None,
    ffmpeg_bin: str = "ffmpeg",
) -> tuple[str, ...]:
    """Build video-only (``-an``) FFmpeg argv for ``proxy_540p`` / ``360p`` / ``1080p_local``."""
    src = validate_cli_path(source_path, "source_path")
    out = validate_cli_path(output_path, "output_path")
    bin_cmd = validate_cli_path(ffmpeg_bin, "ffmpeg_bin", allow_in_process_bin=True)
    if tier not in PROXY_TIER_SPECS:
        raise _invalid(f"unsupported proxy tier {tier!r}")
    spec = PROXY_TIER_SPECS[tier]
    out_w, out_h = compute_proxy_dimensions(source_width, source_height, tier)
    rate = parse_frame_rate(fps)
    encoder, enc_tier = resolve_safe_video_encoder(probe, codec="h264")
    gop = max(1, round(rate.fps * spec.segment_duration_sec))

    s_val = None if start_sec is None else _flt(start_sec, "start_sec")
    d_val = None if duration_sec is None else _flt(duration_sec, "duration_sec", positive=True)
    argv: list[str] = [bin_cmd, *_COMMON_HEAD]
    if s_val is not None:
        seek = MediaSeek.at(s_val, lead_sec=0.0)
        end_s = None if d_val is None else s_val + d_val
        argv.extend([*seek.input_args(end_sec=end_s), "-i", src, *seek.output_args(d_val)])
    else:
        if d_val is not None:
            argv.extend(["-t", f"{d_val:.6f}"])
        argv.extend(["-i", src])

    argv.extend(["-vf", f"scale={out_w}:{out_h}:flags=lanczos", "-r", rate.ffmpeg_r()])
    argv.extend(
        _video_encoder_flags(
            encoder,
            enc_tier,
            bitrate_kbps=spec.target_bitrate_bps // 1000,
            maxrate_kbps=spec.maxrate_bps // 1000,
            gop_frames=gop,
            keyframe_interval_sec=spec.segment_duration_sec,
            profile="high" if enc_tier == "hw" else "constrained_baseline",
        )
    )
    argv.extend(["-an", "-movflags", "+faststart", out])
    return tuple(argv)


def build_sprite_sheet_args(
    source_path: str | Path,
    output_path: str | Path,
    sheet: SpriteSheetPlan,
    *,
    interval_sec: float = DEFAULT_SPRITE_INTERVAL_SEC,
    tile_width: int = DEFAULT_SPRITE_TILE_WIDTH,
    tile_height: int = DEFAULT_SPRITE_TILE_HEIGHT,
    quality: int = 4,
    ffmpeg_bin: str = "ffmpeg",
) -> tuple[str, ...]:
    """Build FFmpeg argv rendering one :class:`SpriteSheetPlan` contact sheet."""
    src = validate_cli_path(source_path, "source_path")
    out = validate_cli_path(output_path, "output_path")
    bin_cmd = validate_cli_path(ffmpeg_bin, "ffmpeg_bin", allow_in_process_bin=True)
    if not isinstance(sheet, SpriteSheetPlan) or not sheet.tiles:
        raise _invalid("sheet must be a non-empty SpriteSheetPlan")
    step = _flt(interval_sec, "interval_sec", positive=True)
    tw = _int(tile_width, "tile_width", minimum=2)
    th = _int(tile_height, "tile_height", minimum=2)
    q = _int(quality, "quality", minimum=1, maximum=31)

    start_sec = _flt(sheet.tiles[0].source_sec, "sheet.start_sec")
    span_sec = len(sheet.tiles) * step
    seek = MediaSeek.at(start_sec, lead_sec=0.0)
    vf = (
        f"trim=start={seek.offset(start_sec)}:duration={span_sec:.6f},setpts=PTS-STARTPTS,"
        f"fps=1/{step:g},scale={tw}:{th}:flags=lanczos,tile={sheet.cols}x{sheet.rows}"
    )
    head = [bin_cmd, *_COMMON_HEAD, *seek.input_args(end_sec=start_sec + span_sec), "-i", src]
    return (*head, "-an", "-vf", vf, "-frames:v", "1", "-q:v", str(q), out)


def build_full_res_still_args(
    source_path: str | Path,
    output_path: str | Path,
    still: FullResStillPlan,
    *,
    crop: PixelCrop | None = None,
    quality: int = 2,
    ffmpeg_bin: str = "ffmpeg",
) -> tuple[str, ...]:
    """Build :class:`MediaSeek`-backed FFmpeg argv extracting one full-resolution still."""
    src = validate_cli_path(source_path, "source_path")
    out = validate_cli_path(output_path, "output_path")
    bin_cmd = validate_cli_path(ffmpeg_bin, "ffmpeg_bin", allow_in_process_bin=True)
    if not isinstance(still, FullResStillPlan):
        raise _invalid("still must be a FullResStillPlan")
    if crop is not None and not isinstance(crop, PixelCrop):
        raise _invalid("crop must be a PixelCrop or None")
    q = _int(quality, "quality", minimum=1, maximum=31)
    seek = MediaSeek.at(_flt(still.source_sec, "still.source_sec"), lead_sec=0.0)
    vf = crop.ffmpeg_filter() if crop is not None else f"scale={still.width}:{still.height}"
    head = [bin_cmd, *_COMMON_HEAD, *seek.input_args(), "-i", src, *seek.output_args()]
    return (*head, "-an", "-vf", vf, "-frames:v", "1", "-q:v", str(q), out)


@dataclass(frozen=True, slots=True)
class ChunkOverlayInput:
    """Validated media overlay input (``broll`` / ``still``) for chunk compositing."""

    overlay: VideoOverlay
    media_path: str | Path
    rect: OverlayRect
    crop: PixelCrop | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.overlay, VideoOverlay):
            raise _invalid("overlay must be a VideoOverlay")
        if self.overlay.kind not in ("broll", "still") or not isinstance(
            self.overlay.content, MediaOverlayContent
        ):
            raise _invalid("ChunkOverlayInput supports broll or still MediaOverlayContent only")
        if not isinstance(self.rect, OverlayRect):
            raise _invalid("rect must be an OverlayRect")
        if self.crop is not None and not isinstance(self.crop, PixelCrop):
            raise _invalid("crop must be a PixelCrop or None")
        object.__setattr__(self, "media_path", validate_cli_path(self.media_path, "media_path"))


ChunkSourceMode = Literal["play", "hold", "slate"]
_SOURCE_MODES: frozenset[str] = frozenset({"play", "hold", "slate"})


@dataclass(frozen=True, slots=True)
class ChunkRenderOptions:
    """Optional framing, subtitle, overlay, source PTS offset, mode, and codec flags."""

    fps: FrameRate | Fraction | tuple[int, int] | int | float = 30
    source_start_sec: float | None = None
    source_mode: ChunkSourceMode = "play"
    crop: PixelCrop | None = None
    subtitles_ass_path: str | Path | None = None
    overlays: tuple[ChunkOverlayInput, ...] = ()
    allow_hevc_hardware: bool = False
    hevc_legal_cleared: bool = False
    hevc_encoder: str | None = None
    ffmpeg_bin: str = "ffmpeg"


def _base_video_input_and_steps(
    *,
    src: str | None,
    dims: tuple[int, int, FrameRate],
    chunk: ExportChunk,
    src_start: float,
    crop: PixelCrop | None,
    source_mode: ChunkSourceMode,
) -> tuple[list[str], list[str]]:
    width, height, rate = dims
    if source_mode == "slate":
        canvas = f"color=c=black:s={width}x{height}:r={rate.ffmpeg_r()}:d={chunk.duration_sec:.6f}"
        return ["-f", "lavfi", "-i", canvas], ["setsar=1"]
    assert src is not None
    base_seek = MediaSeek.at(src_start, lead_sec=0.0)
    if source_mode == "hold":
        seek_end = _flt(src_start + 0.5, "hold_seek_end", positive=True)
        steps = [
            "tpad=stop_mode=clone:stop_duration=2.0",
            f"fps=fps={rate.ffmpeg_r()}:start_time={base_seek.offset(src_start)}:round=up",
            "trim=end_frame=1",
            "setpts=PTS-STARTPTS",
            f"tpad=stop_mode=clone:stop_duration={chunk.duration_sec:.6f}",
            f"fps={rate.ffmpeg_r()}",
            f"trim=duration={chunk.duration_sec:.6f}",
        ]
    else:
        seek_end = _flt(src_start + chunk.duration_sec, "source_end_sec", positive=True)
        steps = [
            f"trim=start={base_seek.offset(src_start)}:duration={chunk.duration_sec:.6f}",
            "setpts=PTS-STARTPTS",
        ]
    if crop is not None:
        steps.append(crop.ffmpeg_filter())
    steps.extend([f"scale={width}:{height}:flags=lanczos", "setsar=1"])
    return [*base_seek.input_args(end_sec=seek_end), "-i", src], steps


def _append_overlays_and_ass(
    *,
    chains: list[str],
    cur_label: str,
    chunk: ExportChunk,
    subtitles_ass_path: str | Path | None,
    active_overlays: Sequence[ChunkOverlayInput],
    input_offset: int = 1,
) -> tuple[list[str], str]:
    input_args: list[str] = []
    for idx, item in enumerate(active_overlays, start=input_offset):
        ov = item.overlay
        content = ov.content
        if not isinstance(content, MediaOverlayContent):
            raise _invalid("chunk overlay input requires MediaOverlayContent")
        rel_s = max(0.0, ov.start_sec - chunk.start_sec)
        rel_e = min(chunk.duration_sec, ov.end_sec - chunk.start_sec)
        if ov.kind == "broll":
            ov_start = content.source_start_sec + max(0.0, chunk.start_sec - ov.start_sec)
            ov_seek = MediaSeek.at(ov_start, lead_sec=0.0)
            input_args.extend(
                [
                    *ov_seek.input_args(end_sec=ov_start + (rel_e - rel_s)),
                    "-i",
                    str(item.media_path),
                ]
            )
            ov_trim = f"trim=start={ov_seek.offset(ov_start)},setpts=PTS-STARTPTS+{rel_s:.6f}/TB,"
        else:
            input_args.extend(
                ["-loop", "1", "-t", f"{chunk.duration_sec:.6f}", "-i", str(item.media_path)]
            )
            ov_trim = ""
        ov_lbl, next_lbl = f"ov{idx}", f"vc{idx}"
        crop_step = f"{item.crop.ffmpeg_filter()}," if item.crop is not None else ""
        chains.append(
            f"[{idx}:v]{ov_trim}{crop_step}scale={item.rect.width}:{item.rect.height}:"
            f"flags=lanczos[{ov_lbl}]"
        )
        chains.append(
            f"[{cur_label}][{ov_lbl}]overlay=x={item.rect.x}:y={item.rect.y}:"
            f"enable='between(t,{rel_s:.6f},{rel_e:.6f})'[{next_lbl}]"
        )
        cur_label = next_lbl

    if subtitles_ass_path is not None:
        escaped_ass = escape_ffmpeg_filter_path(subtitles_ass_path)
        chains.append(f"[{cur_label}]ass=filename={escaped_ass}[vout]")
        cur_label = "vout"
    return input_args, f"[{cur_label}]"


def _build_chunk_filtergraph(
    *,
    base_steps: Sequence[str],
    chunk: ExportChunk,
    subtitles_ass_path: str | Path | None,
    active_overlays: Sequence[ChunkOverlayInput],
) -> tuple[list[str], str, str]:
    chains = [f"[0:v]{','.join(base_steps)}[vbase]"]
    input_args, out_pad = _append_overlays_and_ass(
        chains=chains,
        cur_label="vbase",
        chunk=chunk,
        subtitles_ass_path=subtitles_ass_path,
        active_overlays=active_overlays,
        input_offset=1,
    )
    return input_args, ";".join(chains), out_pad


def _active_chunk_overlays(
    overlays: Sequence[ChunkOverlayInput],
    chunk: ExportChunk,
) -> tuple[ChunkOverlayInput, ...]:
    for item in overlays:
        if not isinstance(item, ChunkOverlayInput):
            raise _invalid("every options.overlays entry must be a ChunkOverlayInput")
    return tuple(
        sorted(
            (
                item
                for item in overlays
                if item.overlay.start_sec < chunk.end_sec - _EPS
                and item.overlay.end_sec > chunk.start_sec + _EPS
            ),
            key=lambda it: (it.overlay.row, it.overlay.start_sec, it.overlay.overlay_id),
        )
    )


def _assemble_chunk_render_argv(
    *,
    bin_cmd: str,
    inputs: Sequence[str],
    filter_complex: str,
    out_pad: str,
    rate: FrameRate,
    chunk: ExportChunk,
    enc_spec: tuple[str, EncoderTier, VideoExportPreset, PresetAvailability],
    out: str,
) -> tuple[str, ...]:
    encoder, enc_tier, preset, availability = enc_spec
    gop = max(1, round(rate.fps * 2.0))
    argv: list[str] = [
        bin_cmd,
        *_COMMON_HEAD,
        *inputs,
        "-filter_complex",
        filter_complex,
        "-map",
        out_pad,
        "-r",
        rate.ffmpeg_r(),
        "-frames:v",
        str(chunk.frame_count),
    ]
    argv.extend(
        _video_encoder_flags(
            encoder,
            enc_tier,
            codec=preset.codec,
            bitrate_kbps=availability.effective_bitrate_kbps,
            maxrate_kbps=availability.effective_maxrate_kbps,
            gop_frames=gop,
            keyframe_interval_sec=2.0,
            profile=availability.profile,
            level=availability.h264_level,
        )
    )
    argv.extend(["-an", "-movflags", "+faststart", out])
    return tuple(argv)


def build_chunk_render_args(
    source_path: str | Path | None,
    output_path: str | Path,
    *,
    preset: VideoExportPreset,
    availability: PresetAvailability,
    chunk: ExportChunk,
    probe: VideoEncoderProbe,
    options: ChunkRenderOptions | None = None,
) -> tuple[str, ...]:
    """Build video-only 60s IDR chunk render argv composing preset, crop, overlays & ASS."""
    opts = options if options is not None else ChunkRenderOptions()
    if not isinstance(opts.source_mode, str) or opts.source_mode not in _SOURCE_MODES:
        raise _invalid("options.source_mode must be 'play', 'hold', or 'slate'")
    src: str | None = None
    if opts.source_mode != "slate":
        if source_path is None:
            raise _invalid("source_path is required when source_mode is 'play' or 'hold'")
        src = validate_cli_path(source_path, "source_path")
    elif source_path is not None:
        src = validate_cli_path(source_path, "source_path")
    out = validate_cli_path(output_path, "output_path")
    if not isinstance(preset, VideoExportPreset) or not isinstance(
        availability, PresetAvailability
    ):
        raise _invalid("preset and availability must be VideoExportPreset / PresetAvailability")
    if availability.preset_id != preset.id:
        raise _invalid(
            f"availability.preset_id ({availability.preset_id!r}) != preset.id ({preset.id!r})"
        )
    if not isinstance(chunk, ExportChunk) or chunk.frame_count < 1 or chunk.duration_sec <= 0.0:
        raise _invalid("chunk must be a valid non-empty ExportChunk")
    if not availability.available:
        raise _invalid(
            f"export preset {preset.id!r} is unavailable: {availability.unavailable_reason}"
        )

    bin_cmd = validate_cli_path(opts.ffmpeg_bin, "ffmpeg_bin", allow_in_process_bin=True)
    rate = parse_frame_rate(opts.fps)
    encoder, enc_tier = resolve_safe_video_encoder(
        probe,
        codec=preset.codec,
        allow_hevc_hardware=opts.allow_hevc_hardware,
        hevc_legal_cleared=opts.hevc_legal_cleared,
        hevc_encoder=opts.hevc_encoder,
    )
    active_ov = _active_chunk_overlays(opts.overlays, chunk)
    src_start = (
        chunk.start_sec
        if opts.source_start_sec is None
        else _flt(opts.source_start_sec, "options.source_start_sec")
    )
    base_in, base_steps = _base_video_input_and_steps(
        src=src,
        dims=(availability.effective_width, availability.effective_height, rate),
        chunk=chunk,
        src_start=src_start,
        crop=opts.crop,
        source_mode=opts.source_mode,
    )
    ov_inputs, filter_complex, out_pad = _build_chunk_filtergraph(
        base_steps=base_steps,
        chunk=chunk,
        subtitles_ass_path=opts.subtitles_ass_path,
        active_overlays=active_ov,
    )
    return _assemble_chunk_render_argv(
        bin_cmd=bin_cmd,
        inputs=[*base_in, *ov_inputs],
        filter_complex=filter_complex,
        out_pad=out_pad,
        rate=rate,
        chunk=chunk,
        enc_spec=(encoder, enc_tier, preset, availability),
        out=out,
    )


def build_mux_master_args(
    concat_list_path: str | Path,
    mastered_audio_path: str | Path,
    output_path: str | Path,
    *,
    audio_bitrate_kbps: int = 192,
    audio_sample_rate: int = 48_000,
    shortest: bool = False,
    ffmpeg_bin: str = "ffmpeg",
    audio_start_sec: float | None = None,
    audio_duration_sec: float | None = None,
) -> tuple[str, ...]:
    """Build final concat + sovereign ``mastered.wav`` AAC mux argv with ``+faststart`` & ``elst``."""
    concat_p = validate_cli_path(concat_list_path, "concat_list_path")
    audio_p = validate_cli_path(mastered_audio_path, "mastered_audio_path")
    out_p = validate_cli_path(output_path, "output_path")
    bin_cmd = validate_cli_path(ffmpeg_bin, "ffmpeg_bin", allow_in_process_bin=True)
    br = _int(audio_bitrate_kbps, "audio_bitrate_kbps", minimum=64, maximum=512)
    sr = _int(audio_sample_rate, "audio_sample_rate", minimum=8_000, maximum=192_000)
    _bool(shortest, "shortest")
    a_start = None if audio_start_sec is None else _flt(audio_start_sec, "audio_start_sec")
    a_dur = (
        None
        if audio_duration_sec is None
        else _flt(audio_duration_sec, "audio_duration_sec", positive=True)
    )

    audio_input_args: list[str] = []
    audio_filter_args: list[str] = []
    if a_start is not None or a_dur is not None:
        start_val = a_start if a_start is not None else 0.0
        end_val = None if a_dur is None else start_val + a_dur
        seek = MediaSeek.at(start_val, lead_sec=0.0)
        audio_input_args = seek.input_args(end_sec=end_val)
        atrim_parts = [f"atrim=start={seek.offset(start_val)}"]
        if a_dur is not None:
            atrim_parts[0] = f"{atrim_parts[0]}:duration={a_dur:.6f}"
        atrim_parts.append("asetpts=PTS-STARTPTS")
        audio_filter_args = ["-af", ",".join(atrim_parts)]

    argv: list[str] = [
        bin_cmd,
        *_COMMON_HEAD,
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        concat_p,
        *audio_input_args,
        "-i",
        audio_p,
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "copy",
        *audio_filter_args,
        "-c:a",
        "aac",
        "-b:a",
        f"{br}k",
        "-ar",
        str(sr),
        "-movflags",
        "+faststart",
        "-use_editlist",
        "1",
    ]
    if shortest:
        argv.append("-shortest")
    argv.append(out_p)
    return tuple(argv)


def build_concat_video_args(
    concat_list_path: str | Path,
    output_path: str | Path,
    *,
    ffmpeg_bin: str = "ffmpeg",
) -> tuple[str, ...]:
    """Build stream-copy FFmpeg concat demuxer argv for video-only chunk assembly."""
    concat_p = validate_cli_path(concat_list_path, "concat_list_path")
    out_p = validate_cli_path(output_path, "output_path")
    bin_cmd = validate_cli_path(ffmpeg_bin, "ffmpeg_bin", allow_in_process_bin=True)
    return (
        bin_cmd,
        *_COMMON_HEAD,
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        concat_p,
        "-c:v",
        "copy",
        "-an",
        "-movflags",
        "+faststart",
        out_p,
    )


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


__all__ = [
    "ChunkOverlayInput",
    "ChunkRenderOptions",
    "ChunkSourceMode",
    "build_chunk_render_args",
    "build_concat_video_args",
    "build_full_res_still_args",
    "build_mux_master_args",
    "build_proxy_transcode_args",
    "build_sprite_sheet_args",
    "escape_ffmpeg_filter_path",
    "escape_ffmpeg_filter_text",
    "ffmpeg_args_digest",
    "resolve_safe_video_encoder",
    "validate_cli_path",
]
