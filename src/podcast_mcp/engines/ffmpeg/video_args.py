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

import math
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Literal

from podcast_mcp.engines.ffmpeg._video_args_common import (
    _COMMON_HEAD,
    _EPS,
    _JPEG_COLORS,
    BT709_TAG,
    _flt,
    _int,
    _invalid,
    _video_encoder_flags,
    ass_filter,
    bt709_steps,
    escape_ffmpeg_filter_path,
    escape_ffmpeg_filter_text,
    ffmpeg_args_digest,
    fit_steps,
    resolve_safe_video_encoder,
    validate_cli_path,
)
from podcast_mcp.engines.media_seek import MediaSeek
from podcast_mcp.engines.video_colors import SourceColors
from podcast_mcp.engines.video_encoder_tier import EncoderTier, VideoEncoderProbe
from podcast_mcp.engines.video_export_presets import (
    ExportChunk,
    FrameRate,
    PresetAvailability,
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
from podcast_mcp.engines.video_reframe import (
    NormalizedRect,
    OverlayCrop,
    PixelCrop,
    WholePicture,
)


def build_proxy_transcode_args(
    source_path: str | Path,
    output_path: str | Path,
    *,
    tier: ProxyTier,
    source_dims: tuple[int, int],
    probe: VideoEncoderProbe,
    start_sec: float,
    duration_sec: float,
    fps: FrameRate | Fraction | tuple[int, int] | int | float = 30,
    colors: SourceColors | None = None,
    ffmpeg_bin: str = "ffmpeg",
) -> tuple[str, ...]:
    """Build video-only (``-an``) FFmpeg argv for ``proxy_540p`` / ``360p`` / ``1080p_local``.

    A file with uneven frame times gets even ones, each the frame on screen at its time.
    *colors* makes them BT.709 (``video_colors``).
    """
    src = validate_cli_path(source_path, "source_path")
    out = validate_cli_path(output_path, "output_path")
    bin_cmd = validate_cli_path(ffmpeg_bin, "ffmpeg_bin", allow_in_process_bin=True)
    if tier not in PROXY_TIER_SPECS:
        raise _invalid(f"unsupported proxy tier {tier!r}")
    spec = PROXY_TIER_SPECS[tier]
    out_w, out_h = compute_proxy_dimensions(*source_dims, tier)
    rate = parse_frame_rate(fps)
    encoder, enc_tier = resolve_safe_video_encoder(probe, codec="h264")
    gop = max(1, round(rate.fps * spec.segment_duration_sec))

    seek = MediaSeek.at(_flt(start_sec, "start_sec"), lead_sec=0.0)
    span = _flt(duration_sec, "duration_sec", positive=True)
    frames = _frames_on_screen(seek, start_sec, span, rate)
    argv: list[str] = [bin_cmd, *_COMMON_HEAD, *_input_from_keyframe(seek, src)]
    steps = [*frames, f"scale={out_w}:{out_h}:flags=lanczos", *bt709_steps(colors)]
    argv.extend(["-vf", ",".join(steps)])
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
    keyframes_only: bool = False,
    colors: SourceColors | None = None,
    ffmpeg_bin: str = "ffmpeg",
) -> tuple[str, ...]:
    """Build FFmpeg argv rendering one :class:`SpriteSheetPlan` contact sheet.

    With *keyframes_only* each tile shows the last keyframe near its time instead of an exact
    frame, so FFmpeg skips almost all of the decoding.
    """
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
    # The first tile may need a frame from before its time, so nothing before it is dropped.
    # The last frame is held to the end, so `fps` still fills a tile that ends the file.
    vf = (
        f"setpts=max(PTS-{seek.offset(start_sec)}/TB\\,0),"
        f"tpad=stop_mode=clone:stop_duration={span_sec + step:.6f},"
        f"fps=fps=1/{step:g}:start_time=0,trim=end_frame={len(sheet.tiles)},"
        + ",".join([f"scale={tw}:{th}:flags=lanczos", *bt709_steps(colors), _JPEG_COLORS])
        + f",tile={sheet.cols}x{sheet.rows}"
    )
    head = [bin_cmd, *_COMMON_HEAD]
    end_sec = start_sec + span_sec
    if keyframes_only:
        head += ["-skip_frame", "nokey", "-noaccurate_seek"]
        end_sec += step  # `-t` counts from that earlier keyframe
    head += [*seek.input_args(end_sec=end_sec), "-i", src]
    return (*head, "-an", "-vf", vf, "-frames:v", "1", "-q:v", str(q), out)


def build_ass_picture_args(
    ass_path: str | Path,
    output_path: str | Path,
    *,
    width: int,
    height: int,
    ffmpeg_bin: str = "ffmpeg",
) -> tuple[str, ...]:
    """Build FFmpeg argv drawing the first frame of an ASS script on nothing, as a PNG."""
    w = _int(width, "width", minimum=2)
    h = _int(height, "height", minimum=2)
    canvas = f"color=c=black@0:s={w}x{h}:r=1,format=rgba"
    source = ("-f", "lavfi", "-i", canvas)
    return _png_args(source, ass_filter(ass_path, see_through=True), output_path, ffmpeg_bin)


def build_image_picture_args(
    image_path: str | Path,
    output_path: str | Path,
    *,
    crop: OverlayCrop | WholePicture | None,
    width: int,
    height: int,
    ffmpeg_bin: str = "ffmpeg",
) -> tuple[str, ...]:
    """Build FFmpeg argv fitting an image as :func:`_append_overlays_and_ass` does, as a PNG."""
    w = _int(width, "width", minimum=2)
    h = _int(height, "height", minimum=2)
    source = ("-i", validate_cli_path(image_path, "image_path"))
    # Scaling a picture with a palette would drop what is see-through in it.
    steps = ["format=rgba", *fit_steps(crop, w, h)]
    return _png_args(source, ",".join(steps), output_path, ffmpeg_bin)


def _png_args(
    source: tuple[str, ...], vf: str, output_path: str | Path, ffmpeg_bin: str
) -> tuple[str, ...]:
    bin_cmd = validate_cli_path(ffmpeg_bin, "ffmpeg_bin", allow_in_process_bin=True)
    out = validate_cli_path(output_path, "output_path")
    output = ("-frames:v", "1", "-c:v", "png", "-f", "image2pipe", out)
    return (bin_cmd, *_COMMON_HEAD, "-loglevel", "error", *source, "-vf", vf, *output)


def build_see_through_probe_args(
    image_path: str | Path, output_path: str | Path, *, ffmpeg_bin: str = "ffmpeg"
) -> tuple[str, ...]:
    """Build FFmpeg argv writing how solid an image is, as 64 x 64 bytes: 255 where nothing shows
    through it."""
    bin_cmd = validate_cli_path(ffmpeg_bin, "ffmpeg_bin", allow_in_process_bin=True)
    source = ("-i", validate_cli_path(image_path, "image_path"))
    vf = "format=rgba,extractplanes=a,scale=64:64:flags=area"
    output = ("-frames:v", "1", "-f", "rawvideo", validate_cli_path(output_path, "output_path"))
    return (bin_cmd, *_COMMON_HEAD, "-loglevel", "error", *source, "-vf", vf, *output)


def _seek_into(at_sec: float, length_sec: float | None) -> MediaSeek:
    """A seek for *at_sec*. Past the file's end a seek finds nothing, not the last frame."""
    near_end = max(0.0, length_sec - 0.1) if length_sec else at_sec
    return MediaSeek.at(min(at_sec, near_end), lead_sec=0.0)


def _shown_frame(at_sec: float, length_sec: float | None = None) -> tuple[MediaSeek, str]:
    """How to reach the one frame on screen at *at_sec*: the seek and the filters after it."""
    seek = _seek_into(at_sec, length_sec)
    at = f"{seek.offset(at_sec)}/TB"
    # The frame on screen can have started long ago, so nothing back to the keyframe is dropped.
    # Every frame up to the moment lands on 0, where `fps` keeps the last one, and `tpad` holds
    # the file's last frame for it.
    return (
        seek,
        (
            # A seek can land past the start of a long hold. Then there is no still, not a wrong one.
            (f"select=lte(pts\\,{at})+gte(prev_selected_n\\,0)," if seek.seek_us else "")
            # Finer than the milliseconds that some files count in.
            + f"settb=AVTB,setpts=max(PTS-{at}\\,0),"
            "tpad=stop_mode=clone:stop_duration=1,fps=fps=10000:start_time=0,trim=end_frame=1,"
        ),
    )


def build_clip_picture_args(
    clip_path: str | Path,
    output_path: str | Path,
    at_sec: float,
    *,
    crop: OverlayCrop | WholePicture | None,
    width: int,
    height: int,
    length_sec: float | None = None,
    colors: SourceColors | None = None,
    ffmpeg_bin: str = "ffmpeg",
) -> tuple[str, ...]:
    """:func:`build_image_picture_args` for the frame of a clip on screen at *at_sec*.

    A clip of *length_sec* that has run out holds its last frame.
    """
    w = _int(width, "width", minimum=2)
    h = _int(height, "height", minimum=2)
    seek, frame = _shown_frame(_flt(at_sec, "at_sec") + _FRAME_SNAP_SEC, length_sec)
    source = ("-noaccurate_seek", *seek.input_args(), "-i", validate_cli_path(clip_path, "clip"))
    fit = ",".join(fit_steps(crop, w, h, colors))
    return _png_args(source, frame + fit, output_path, ffmpeg_bin)


@dataclass(frozen=True, slots=True)
class ThumbnailTile:
    """One camera of a small picture: a moment of its preview, and where it goes."""

    clip_path: Path
    at_sec: float
    length_sec: float
    #: x, y, width and height in the picture.
    dest: tuple[int, int, int, int]
    #: The part that fills *dest*, or None for all of it with room beside it.
    crop: NormalizedRect | None


def build_thumbnail_args(
    tiles: Sequence[ThumbnailTile],
    output_path: str | Path,
    *,
    width: int,
    height: int,
    ffmpeg_bin: str = "ffmpeg",
) -> tuple[str, ...]:
    """Build FFmpeg argv for a small JPEG of the frames of previews on screen at one moment."""
    w = _int(width, "width", minimum=2)
    h = _int(height, "height", minimum=2)
    bin_cmd = validate_cli_path(ffmpeg_bin, "ffmpeg_bin", allow_in_process_bin=True)
    sources: list[str] = []
    graph = [f"color=c=black:s={w}x{h}:r=1,format=gbrp[p0]"]
    for n, tile in enumerate(tiles):
        seek, frame = _shown_frame(_flt(tile.at_sec, "at_sec") + _FRAME_SNAP_SEC, tile.length_sec)
        clip = validate_cli_path(tile.clip_path, "clip")
        sources += ["-noaccurate_seek", *seek.input_args(), "-i", clip]
        x, y, tile_w, tile_h = tile.dest
        if tile.crop is None:
            fit = ",".join(fit_steps(WholePicture(), tile_w, tile_h))
        else:
            part = tile.crop
            fit = (
                f"crop=w=iw*{part.width:.6f}:h=ih*{part.height:.6f}"
                f":x=iw*{part.x:.6f}:y=ih*{part.y:.6f},scale={tile_w}:{tile_h}:flags=lanczos"
            )
        graph.append(f"[{n}:v:0]{frame}{fit},setsar=1,format=gbrp[t{n}]")
        graph.append(f"[p{n}][t{n}]overlay=x={x}:y={y}:format=gbrp[p{n + 1}]")
    graph.append(f"[p{len(tiles)}]scale=out_color_matrix=bt601:out_range=full,setsar=1[out]")
    output = ("-an", "-frames:v", "1", "-c:v", "mjpeg", "-q:v", "4", "-f", "image2pipe")
    out = validate_cli_path(output_path, "output_path")
    head = (bin_cmd, *_COMMON_HEAD, "-loglevel", "error", *sources)
    return (*head, "-filter_complex", ";".join(graph), "-map", "[out]", *output, out)


def build_full_res_still_args(
    source_path: str | Path,
    output_path: str | Path,
    still: FullResStillPlan,
    *,
    crop: PixelCrop | None = None,
    quality: int = 2,
    colors: SourceColors | None = None,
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
    seek, frame = _shown_frame(_flt(still.source_sec, "still.source_sec"))
    vf = (
        frame
        + (f"{crop.ffmpeg_filter()}," if crop is not None else "")
        + "".join(f"{step}," for step in bt709_steps(colors))
        # As shown: turned upright, with square pixels, and in the colours a JPEG stands for.
        + "scale=trunc(iw*sar/2)*2:trunc(ih/2)*2:out_color_matrix=bt601:out_range=full,setsar=1"
    )
    head = [bin_cmd, *_COMMON_HEAD, "-noaccurate_seek", *seek.input_args(), "-i", src]
    return (*head, "-an", "-vf", vf, "-frames:v", "1", "-q:v", str(q), out)


@dataclass(frozen=True, slots=True)
class ChunkOverlayInput:
    """Validated media overlay input (``broll`` / ``still``) for chunk compositing."""

    overlay: VideoOverlay
    media_path: str | Path
    rect: OverlayRect
    crop: OverlayCrop | WholePicture | None = None
    #: How long b-roll's clip is, where the project knows it.
    media_length_sec: float | None = None
    #: How to read b-roll's colors.
    colors: SourceColors | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.overlay, VideoOverlay):
            raise _invalid("overlay must be a VideoOverlay")
        if self.overlay.kind not in ("broll", "still") or not isinstance(
            self.overlay.content, MediaOverlayContent
        ):
            raise _invalid("ChunkOverlayInput supports broll or still MediaOverlayContent only")
        if not isinstance(self.rect, OverlayRect):
            raise _invalid("rect must be an OverlayRect")
        if self.crop is not None and not isinstance(self.crop, OverlayCrop | WholePicture):
            raise _invalid("crop must be an OverlayCrop, a WholePicture or None")
        object.__setattr__(self, "media_path", validate_cli_path(self.media_path, "media_path"))


# Slack for a camera frame that lands on an output frame but reads a rounding error late.
_FRAME_SNAP_SEC = 0.002
# A hold ends a microsecond before the frame that a cut removed, and `setpts` rounds that away.
_HOLD_SNAP_SEC = -0.000002
#: Part of a frame. Seconds that name a frame's own time are never exact.
_FRAME_EPS = 1e-4
ChunkSourceMode = Literal["play", "hold", "slate"]
_SOURCE_MODES: frozenset[str] = frozenset({"play", "hold", "slate"})


@dataclass(frozen=True, slots=True)
class ChunkRenderOptions:
    """Optional framing, subtitle, overlay, source PTS offset, mode, and codec flags."""

    fps: FrameRate | Fraction | tuple[int, int] | int | float = 30
    source_start_sec: float | None = None
    source_mode: ChunkSourceMode = "play"
    crop: PixelCrop | WholePicture | None = None
    colors: SourceColors | None = None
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
    crop: PixelCrop | WholePicture | None,
    source_mode: ChunkSourceMode,
    colors: SourceColors | None = None,
) -> tuple[list[str], list[str]]:
    width, height, rate = dims
    if source_mode == "slate":
        canvas = f"color=c=black:s={width}x{height}:r={rate.ffmpeg_r()}:d={chunk.duration_sec:.6f}"
        return ["-f", "lavfi", "-i", canvas], [BT709_TAG, "setsar=1"]
    assert src is not None
    seek = MediaSeek.at(src_start, lead_sec=0.0)
    if source_mode == "hold":
        steps = [
            *_frames_on_screen(
                seek, src_start, 1.0 / rate.fps, rate, count=1, snap_sec=_HOLD_SNAP_SEC
            ),
            f"tpad=stop_mode=clone:stop_duration={chunk.duration_sec:.6f}",
            f"fps={rate.ffmpeg_r()}",
            f"trim=duration={chunk.duration_sec:.6f}",
        ]
    else:
        steps = _frames_on_screen(
            seek, src_start, chunk.duration_sec, rate, count=chunk.frame_count
        )
    steps.extend([*fit_steps(crop, width, height, colors), "setsar=1"])
    return _input_from_keyframe(seek, src), steps


def _input_from_keyframe(seek: MediaSeek, src: str) -> list[str]:
    """Read *src* from the keyframe before *seek*, with nothing after it dropped."""
    return ["-noaccurate_seek", *seek.input_args(), "-i", src]


def _frames_on_screen(
    seek: MediaSeek,
    start_sec: float,
    span_sec: float,
    rate: FrameRate,
    *,
    count: int | None = None,
    snap_sec: float = _FRAME_SNAP_SEC,
) -> list[str]:
    """Filters for *span_sec* at an even *rate*, each frame the one on screen at its time.

    That is what the monitor shows. A frame that started before is held, however long ago that
    was in a file with uneven frame times, and so is the last one once the file runs out.
    A video that starts after its sound shows its first frame until then. *snap_sec* takes a
    frame that is due a moment later.
    """
    frames = count or max(1, math.ceil(span_sec * rate.fps - _FRAME_EPS))
    return [
        # A file that counts time in whole frames would round the shift away.
        "settb=AVTB",
        f"setpts=max(PTS-({seek.offset(start_sec)}{snap_sec:+.6f})/TB\\,0)",
        f"tpad=stop_mode=clone:stop_duration={span_sec + 2.0:.6f}",
        f"fps=fps={rate.ffmpeg_r()}:start_time=0:round=up",
        f"trim=end_frame={frames}",
    ]


def _broll_input_and_steps(
    item: ChunkOverlayInput, start_sec: float, span_sec: float, rate: FrameRate
) -> tuple[list[str], str]:
    """Read *span_sec* of a clip from *start_sec*, as the frames on screen at each moment."""
    seek = _seek_into(start_sec, item.media_length_sec)
    steps = _frames_on_screen(seek, start_sec, span_sec, rate)
    return _input_from_keyframe(seek, str(item.media_path)), ",".join(steps) + ","


def _append_overlays_and_ass(
    *,
    chains: list[str],
    cur_label: str,
    chunk: ExportChunk,
    rate: FrameRate,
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
        # The output frames it covers, from the first one at or after its start.
        first = math.ceil(rel_s * rate.fps - _FRAME_EPS)
        last = math.ceil(rel_e * rate.fps - _FRAME_EPS) - 1
        if ov.kind == "broll":
            ov_start = content.source_start_sec + max(0.0, chunk.start_sec - ov.start_sec)
            lead = max(0.0, first / rate.fps - rel_s)
            span = max(1e-3, rel_e - rel_s - lead)
            clip_args, steps = _broll_input_and_steps(item, ov_start + lead, span, rate)
            input_args.extend(clip_args)
            ov_trim = f"{steps}setpts=PTS+{first},"
        else:
            # One picture is enough: `overlay` goes on with the last frame it got.
            input_args.extend(["-i", str(item.media_path)])
            ov_trim = "trim=end_frame=1,"
        ov_lbl, next_lbl = f"ov{idx}", f"vc{idx}"
        fit = ",".join(fit_steps(item.crop, item.rect.width, item.rect.height, item.colors))
        chains.append(f"[{idx}:v]{ov_trim}{fit}[{ov_lbl}]")
        chains.append(
            f"[{cur_label}][{ov_lbl}]overlay=x={item.rect.x}:y={item.rect.y}:"
            # Half a frame off, so that no rounding decides whether a frame is in.
            f"enable='between(t,{(first - 0.5) / rate.fps:.6f},{(last + 0.5) / rate.fps:.6f})'"
            f"[{next_lbl}]"
        )
        cur_label = next_lbl

    if subtitles_ass_path is not None:
        chains.append(f"[{cur_label}]{ass_filter(subtitles_ass_path)}[vout]")
        cur_label = "vout"
    return input_args, f"[{cur_label}]"


def _build_chunk_filtergraph(
    *,
    base_steps: Sequence[str],
    chunk: ExportChunk,
    rate: FrameRate,
    subtitles_ass_path: str | Path | None,
    active_overlays: Sequence[ChunkOverlayInput],
) -> tuple[list[str], str, str]:
    chains = [f"[0:v]{','.join(base_steps)}[vbase]"]
    input_args, out_pad = _append_overlays_and_ass(
        chains=chains,
        cur_label="vbase",
        chunk=chunk,
        rate=rate,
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
        colors=opts.colors,
    )
    ov_inputs, filter_complex, out_pad = _build_chunk_filtergraph(
        base_steps=base_steps,
        chunk=chunk,
        rate=rate,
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
    ffmpeg_bin: str = "ffmpeg",
    audio_start_sec: float | None = None,
    audio_duration_sec: float | None = None,
    picture_sec: float | None = None,
) -> tuple[str, ...]:
    """Build final concat + sovereign ``mastered.wav`` AAC mux argv with ``+faststart`` & ``elst``.

    Sound that ends before *picture_sec* goes on as silence. ``-shortest`` is no way to end them
    together: it drops the last picture when the sound ends a part of a frame before it.
    """
    concat_p = validate_cli_path(concat_list_path, "concat_list_path")
    audio_p = validate_cli_path(mastered_audio_path, "mastered_audio_path")
    out_p = validate_cli_path(output_path, "output_path")
    bin_cmd = validate_cli_path(ffmpeg_bin, "ffmpeg_bin", allow_in_process_bin=True)
    br = _int(audio_bitrate_kbps, "audio_bitrate_kbps", minimum=64, maximum=512)
    sr = _int(audio_sample_rate, "audio_sample_rate", minimum=8_000, maximum=192_000)
    a_start = None if audio_start_sec is None else _flt(audio_start_sec, "audio_start_sec")
    a_dur = (
        None
        if audio_duration_sec is None
        else _flt(audio_duration_sec, "audio_duration_sec", positive=True)
    )

    audio_input_args: list[str] = []
    filters: list[str] = []
    if a_start is not None or a_dur is not None:
        start_val = a_start or 0.0
        end_val = None if a_dur is None else start_val + a_dur
        seek = MediaSeek.at(start_val, lead_sec=0.0)
        audio_input_args = seek.input_args(end_sec=end_val)
        length = "" if a_dur is None else f":duration={a_dur:.6f}"
        filters += [f"atrim=start={seek.offset(start_val)}{length}", "asetpts=PTS-STARTPTS"]
    if picture_sec is not None:
        filters.append(f"apad=whole_dur={_flt(picture_sec, 'picture_sec', positive=True):.6f}")
    audio_filter_args = ["-af", ",".join(filters)] if filters else []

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


__all__ = [
    "ChunkOverlayInput",
    "ChunkRenderOptions",
    "ChunkSourceMode",
    "build_chunk_render_args",
    "build_concat_video_args",
    "build_full_res_still_args",
    "build_image_picture_args",
    "build_mux_master_args",
    "build_proxy_transcode_args",
    "build_sprite_sheet_args",
    "build_thumbnail_args",
    "escape_ffmpeg_filter_path",
    "escape_ffmpeg_filter_text",
    "ffmpeg_args_digest",
    "resolve_safe_video_encoder",
    "validate_cli_path",
]
