"""Pure FFmpeg argv builder for multi-camera split & grid composite chunks (VID-11)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines.ffmpeg.video_args import (
    _SOURCE_MODES,
    ChunkRenderOptions,
    ChunkSourceMode,
    _active_chunk_overlays,
    _append_overlays_and_ass,
    _assemble_chunk_render_argv,
    _base_video_input_and_steps,
    _flt,
    _int,
    _invalid,
    resolve_safe_video_encoder,
    validate_cli_path,
)
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.engines.video_export_presets import (
    ExportChunk,
    PresetAvailability,
    VideoExportPreset,
    parse_frame_rate,
)
from podcast_mcp.engines.video_reframe import (
    NormalizedRect,
    PixelCrop,
)

_MAX_COMPOSITE_TILES = 4
_ASPECT_TOL = 1e-3


def _even_split(total: int) -> tuple[int, int, int]:
    half_a = (total // 2) - ((total // 2) % 2)
    half_b = total - half_a
    return half_a, half_b, half_a


@dataclass(frozen=True, slots=True)
class CompositeTileRect:
    """Even-aligned integer pixel tile rectangle strictly within the output canvas."""

    x: int
    y: int
    width: int
    height: int

    def __post_init__(self) -> None:
        for name, val, min_v in (
            ("x", self.x, 0),
            ("y", self.y, 0),
            ("width", self.width, 2),
            ("height", self.height, 2),
        ):
            checked = _int(val, name, minimum=min_v)
            if checked % 2 != 0:
                raise _invalid(f"{name} must be even, got {checked}")


@dataclass(frozen=True, slots=True)
class CompositeTileInput:
    """One camera tile participating in a composite (2-up/3-up/4-up) slice render."""

    camera_id: str
    source_path: str | Path | None = None
    source_start_sec: float | None = None
    source_mode: ChunkSourceMode = "play"
    crop: PixelCrop | None = None
    source_dims: tuple[int, int] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.camera_id, str) or not self.camera_id.strip():
            raise _invalid("camera_id must be a non-empty string")
        if not isinstance(self.source_mode, str) or self.source_mode not in _SOURCE_MODES:
            raise _invalid("tile source_mode must be 'play', 'hold', or 'slate'")
        if self.source_mode != "slate":
            if self.source_path is None:
                raise _invalid("tile source_path is required when source_mode is 'play' or 'hold'")
            clean_path = validate_cli_path(self.source_path, "tile.source_path")
            object.__setattr__(self, "source_path", clean_path)
        elif self.source_path is not None:
            object.__setattr__(
                self, "source_path", validate_cli_path(self.source_path, "tile.source_path")
            )
        if self.crop is not None and not isinstance(self.crop, PixelCrop):
            raise _invalid("tile crop must be a PixelCrop or None")
        if self.source_dims is not None:
            if len(self.source_dims) != 2:
                raise _invalid("tile source_dims must be (width, height)")
            sw, sh = (
                _int(self.source_dims[0], "source_dims[0]", minimum=2),
                _int(self.source_dims[1], "source_dims[1]", minimum=2),
            )
            object.__setattr__(self, "source_dims", (sw, sh))


def compute_composite_tile_rects(
    tile_count: int,
    canvas_width: int,
    canvas_height: int,
) -> tuple[CompositeTileRect, ...]:
    """Return non-overlapping even-aligned tile rectangles for 2-, 3-, or 4-camera grids."""
    count = _int(tile_count, "tile_count", minimum=2, maximum=_MAX_COMPOSITE_TILES)
    cw_raw = _int(canvas_width, "canvas_width", minimum=4)
    ch_raw = _int(canvas_height, "canvas_height", minimum=4)
    cw, ch = cw_raw - (cw_raw % 2), ch_raw - (ch_raw % 2)
    wa, wb, xb = _even_split(cw)
    ha, hb, yb = _even_split(ch)
    if count == 2:
        if cw >= ch:
            return (CompositeTileRect(0, 0, wa, ch), CompositeTileRect(xb, 0, wb, ch))
        return (CompositeTileRect(0, 0, cw, ha), CompositeTileRect(0, yb, cw, hb))
    if count == 3:
        if cw >= ch:
            x_center = ((cw - wa) // 2) - (((cw - wa) // 2) % 2)
            return (
                CompositeTileRect(0, 0, wa, ha),
                CompositeTileRect(xb, 0, wb, ha),
                CompositeTileRect(x_center, yb, wa, hb),
            )
        return (
            CompositeTileRect(0, 0, wa, ha),
            CompositeTileRect(xb, 0, wb, ha),
            CompositeTileRect(0, yb, cw, hb),
        )
    return (
        CompositeTileRect(0, 0, wa, ha),
        CompositeTileRect(xb, 0, wb, ha),
        CompositeTileRect(0, yb, wa, hb),
        CompositeTileRect(xb, yb, wb, hb),
    )


def _tile_aspect_crop(
    tile: CompositeTileInput,
    rect: CompositeTileRect,
) -> PixelCrop | None:
    if tile.crop is not None:
        return tile.crop
    if tile.source_mode == "slate" or tile.source_dims is None:
        return None
    sw, sh = tile.source_dims
    src_ratio = sw / sh
    dst_ratio = rect.width / rect.height
    if abs(src_ratio - dst_ratio) <= _ASPECT_TOL:
        return None
    # Compute exact cover crop matching rect aspect without anamorphic distortion.
    if dst_ratio <= src_ratio:
        norm_w = dst_ratio / src_ratio
        norm_h = 1.0
    else:
        norm_w = 1.0
        norm_h = src_ratio / dst_ratio
    origin_x = max(0.0, (1.0 - norm_w) / 2.0)
    origin_y = max(0.0, (1.0 - norm_h) / 2.0)
    return NormalizedRect(origin_x, origin_y, norm_w, norm_h).to_pixel_crop(sw, sh, align=2)


def build_composite_chunk_render_args(
    tiles: Sequence[CompositeTileInput],
    output_path: str | Path,
    *,
    preset: VideoExportPreset,
    availability: PresetAvailability,
    chunk: ExportChunk,
    probe: VideoEncoderProbe,
    options: ChunkRenderOptions | None = None,
) -> tuple[str, ...]:
    """Build video-only multi-camera split/grid chunk render argv with overlays & ASS."""
    if isinstance(tiles, (str, bytes)) or not isinstance(tiles, Sequence):
        raise _invalid("tiles must be a sequence of CompositeTileInput")
    if not 2 <= len(tiles) <= _MAX_COMPOSITE_TILES:
        raise _invalid(
            f"composite chunk requires 2..{_MAX_COMPOSITE_TILES} tiles, got {len(tiles)}"
        )
    for item in tiles:
        if not isinstance(item, CompositeTileInput):
            raise _invalid("every tiles element must be a CompositeTileInput")
    opts = options if options is not None else ChunkRenderOptions()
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
    rects = compute_composite_tile_rects(
        len(tiles), availability.effective_width, availability.effective_height
    )
    cw, ch = availability.effective_width, availability.effective_height
    base_canvas = f"color=c=black:s={cw}x{ch}:r={rate.ffmpeg_r()}:d={chunk.duration_sec:.6f}"
    inputs: list[str] = ["-f", "lavfi", "-i", base_canvas]
    chains: list[str] = ["[0:v]setsar=1[v0]"]
    cur_label = "v0"

    for idx, (tile, rect) in enumerate(zip(tiles, rects, strict=True), start=1):
        src_start = (
            chunk.start_sec
            if tile.source_start_sec is None
            else _flt(tile.source_start_sec, f"tiles[{idx - 1}].source_start_sec")
        )
        tile_crop = _tile_aspect_crop(tile, rect)
        src_str = None if tile.source_path is None else str(tile.source_path)
        t_in, t_steps = _base_video_input_and_steps(
            src=src_str,
            dims=(rect.width, rect.height, rate),
            chunk=chunk,
            src_start=src_start,
            crop=tile_crop,
            source_mode=tile.source_mode,
        )
        inputs.extend(t_in)
        tile_lbl, next_lbl = f"tile{idx}", f"comp{idx}"
        chains.append(f"[{idx}:v]{','.join(t_steps)}[{tile_lbl}]")
        chains.append(
            f"[{cur_label}][{tile_lbl}]overlay=x={rect.x}:y={rect.y}:shortest=0[{next_lbl}]"
        )
        cur_label = next_lbl

    ov_inputs, out_pad = _append_overlays_and_ass(
        chains=chains,
        cur_label=cur_label,
        chunk=chunk,
        subtitles_ass_path=opts.subtitles_ass_path,
        active_overlays=active_ov,
        input_offset=len(tiles) + 1,
    )
    inputs.extend(ov_inputs)
    return _assemble_chunk_render_argv(
        bin_cmd=bin_cmd,
        inputs=inputs,
        filter_complex=";".join(chains),
        out_pad=out_pad,
        rate=rate,
        chunk=chunk,
        enc_spec=(encoder, enc_tier, preset, availability),
        out=out,
    )


__all__ = [
    "CompositeTileInput",
    "CompositeTileRect",
    "build_composite_chunk_render_args",
    "compute_composite_tile_rects",
]
