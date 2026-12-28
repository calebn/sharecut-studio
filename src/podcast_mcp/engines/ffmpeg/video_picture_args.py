"""Pure FFmpeg argv builders for single pictures: overlays, captions, thumbnails and stills."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines.ffmpeg._video_args_common import (
    _COMMON_HEAD,
    _FRAME_SNAP_SEC,
    _flt,
    _int,
    _invalid,
    _seek_into,
    ass_filter,
    bt709_steps,
    fit_steps,
    validate_cli_path,
)
from podcast_mcp.engines.media_seek import MediaSeek
from podcast_mcp.engines.video_colors import SourceColors
from podcast_mcp.engines.video_proxy_plan import FullResStillPlan
from podcast_mcp.engines.video_reframe import (
    NormalizedRect,
    OverlayCrop,
    PixelCrop,
    WholePicture,
)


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
    """Build FFmpeg argv fitting an image as an export does, as a PNG."""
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
    # A camera's 10 or 12 bits would only make the file larger.
    fit = ",".join([*fit_steps(crop, w, h, colors), "format=rgb24|rgba"])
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
    over: Sequence[str | Path] = (),
    width: int,
    height: int,
    ffmpeg_bin: str = "ffmpeg",
) -> tuple[str, ...]:
    """Build FFmpeg argv for a small JPEG of the frames of previews on screen at one moment.

    The images *over* are laid over the whole of it, the uppermost last.
    """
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
    for n, image in enumerate(over, start=len(tiles)):
        sources += ["-i", validate_cli_path(image, "over")]
        graph.append(f"[{n}:v:0]format=gbrap,scale={w}:{h}:flags=lanczos[t{n}]")
        graph.append(f"[p{n}][t{n}]overlay=format=gbrp[p{n + 1}]")
    graph.append(
        f"[p{len(tiles) + len(over)}]scale=out_color_matrix=bt601:out_range=full,setsar=1[out]"
    )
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
