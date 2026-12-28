"""Every camera file comes out in ordinary BT.709 colors, an HDR one too (#6034)."""

from __future__ import annotations

import dataclasses
import subprocess
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.engines.ffmpeg.video_args import (
    ChunkOverlayInput,
    ChunkRenderOptions,
    build_chunk_render_args,
    build_proxy_transcode_args,
    build_sprite_sheet_args,
)
from podcast_mcp.engines.ffmpeg.video_composite_args import (
    CompositeTileInput,
    build_composite_chunk_render_args,
)
from podcast_mcp.engines.ffmpeg.video_picture_args import (
    build_clip_picture_args,
    build_full_res_still_args,
)
from podcast_mcp.engines.video_colors import (
    HdrCurve,
    SourceColors,
    hdr_curve,
    source_colors,
    to_bt709,
)
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.engines.video_export_presets import (
    VIDEO_EXPORT_PRESETS,
    ExportChunk,
    resolve_preset_availability,
)
from podcast_mcp.engines.video_overlays import (
    MediaOverlayContent,
    VideoOverlay,
    resolve_overlay_rect,
)
from podcast_mcp.engines.video_proxy_plan import plan_full_res_still, plan_sprite_sheets
from podcast_mcp.models.video import VideoStreamInfo
from podcast_mcp.services.media._video_render_sources import (
    CompositeTileSlice,
    ResolvedSlice,
    chunk_sync_cache_key,
)
from podcast_mcp.util.binaries import resolve_ffmpeg
from podcast_mcp.util.coded_error import CodedValueError

_PROBE = VideoEncoderProbe("hw", "h264_videotoolbox", "ok", ("h264_videotoolbox",), (), "a" * 64)
_PRESET = VIDEO_EXPORT_PRESETS["youtube_1080p"]
_CHUNK = ExportChunk(0, 0, 5, 5, 0.0, 0.2, 0.2, "a" * 64)
Color = tuple[float, float, float]
_SKIN = (0.62, 0.5, 0.44)
_RED = (0.6, 0.2, 0.15)
_HLG = VideoStreamInfo(
    codec="hevc",
    width=64,
    height=36,
    fps_num=25,
    duration_sec=1.0,
    hdr="hlg",
    color={"transfer": "arib-std-b67", "primaries": "bt2020", "space": "bt2020nc"},
)


def _is(video: VideoStreamInfo, **changes: object) -> HdrCurve | None:
    return hdr_curve(video.model_copy(update=changes))


def test_the_file_says_which_curve_its_picture_has() -> None:
    assert _is(_HLG) == "hlg"
    assert _is(_HLG, hdr="pq") == "pq"
    assert _is(_HLG, hdr="dv") == "hlg"  # an iPhone's
    assert _is(_HLG, hdr="dv", color={"transfer": "smpte2084"}) == "pq"
    assert _is(_HLG, hdr="dv", color={"transfer": "bt709"}) is None
    assert _is(_HLG, hdr="dv", color=None) is None
    assert _is(_HLG, hdr=None) is None
    ordinary = _HLG.model_copy(update={"hdr": None, "color": {"space": "bt709"}})
    assert source_colors(ordinary) == SourceColors()
    assert source_colors(ordinary.model_copy(update={"color": None})) == SourceColors(named=False)
    assert source_colors(None) == SourceColors(named=False)


def _gray(level: float, curve: HdrCurve) -> float:
    r, g, b = to_bt709(np.full(3, level), curve)
    assert r == pytest.approx(g, abs=0.002) == pytest.approx(b, abs=0.002)
    return float(r)


def test_faces_keep_their_brightness_and_highlights_ease_into_white() -> None:
    levels = [_gray(x / 20, "hlg") for x in range(21)]
    assert levels == sorted(levels)
    assert levels[0] == 0.0
    assert levels[-1] == pytest.approx(1.0, abs=0.001)
    assert _gray(0.38, "hlg") == pytest.approx(0.38, abs=0.03)  # an 18% gray card
    assert _gray(0.75, "hlg") == pytest.approx(0.9, abs=0.02)  # white paper, 203 nits
    assert _gray(0.5807, "pq") == pytest.approx(_gray(0.75, "hlg"), abs=0.005)  # the same 203
    assert _gray(1.0, "pq") == pytest.approx(1.0, abs=0.001)  # 10,000 nits


def test_a_cache_folder_that_cannot_be_written_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "video-colors").write_text("in the way")
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(tmp_path))
    with pytest.raises(CodedValueError) as refused:
        source_colors(_HLG)
    assert refused.value.code == "cache_not_writable"


def test_the_table_is_written_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(tmp_path))
    table = source_colors(_HLG).table
    assert table is not None
    assert table.is_relative_to(tmp_path)
    head, *rows = table.read_text().splitlines()
    assert (head, len(rows)) == ("LUT_3D_SIZE 33", 33**3)
    # Red counts fastest.
    second = [float(x) for x in rows[1].split()]
    assert second == pytest.approx(to_bt709(np.array([1 / 32, 0, 0]), "hlg"), abs=1e-5)
    table.write_text("kept")
    assert source_colors(_HLG).table == table
    assert table.read_text() == "kept"
    assert source_colors(_HLG.model_copy(update={"hdr": "pq"})).table != table


_KR_KB = {"bt2020nc": (0.2627, 0.0593), "bt709": (0.2126, 0.0722), "smpte170m": (0.299, 0.114)}
_NAMES = {
    "bt2020nc": "color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc",
    "bt709": "color_primaries=bt709:color_trc=bt709:colorspace=bt709",
    "smpte170m": "color_primaries=smpte170m:color_trc=smpte170m:colorspace=smpte170m",
}


def _file(path: Path, rgb: Color, space: str = "bt2020nc", *, named: bool = True) -> Path:
    """One second of one color, 10 bits deep, coded the way *space* says."""
    r, g, b = rgb
    kr, kb = _KR_KB[space]
    y = kr * r + (1 - kr - kb) * g + kb * b
    levels = (
        64 + 876 * y,
        512 + 896 * (b - y) / (2 - 2 * kb),
        512 + 896 * (r - y) / (2 - 2 * kr),
    )
    planes = zip(levels, (64 * 36, 32 * 18, 32 * 18), strict=True)
    raw = path.with_suffix(".yuv")
    raw.write_bytes(b"".join(np.full(n, round(level), "<u2").tobytes() for level, n in planes) * 25)
    # Not as options for the output: FFmpeg 9 would convert the picture to them.
    tag = ("-vf", f"setparams=range=tv:{_NAMES[space]}") if named else ()
    source = ("-f", "rawvideo", "-s", "64x36", "-r", "25", "-pix_fmt", "yuv420p10le", "-i", raw)
    argv = [resolve_ffmpeg(), "-v", "error", "-y", *source, *tag, "-c:v", "ffv1", path]
    subprocess.run([str(a) for a in argv], check=True)
    return path


def _picture(argv: tuple[str, ...], size: tuple[int, int]) -> Callable[[float, float], np.ndarray]:
    """The first frame that *argv* makes, read as BT.709 video: its color at x, y from 0 to 1."""
    w, h = size
    raw = ("-frames:v", "1", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")
    data = subprocess.run(
        [*argv[: argv.index("-c:v")], *raw], capture_output=True, check=True, timeout=60
    ).stdout

    def at(x: float, y: float) -> np.ndarray:
        luma = (data[w * int(h * y) + int(w * x)] - 16) / 219
        chroma = w // 2 * int(h // 2 * y) + int(w // 2 * x)
        blue = (data[w * h + chroma] - 128) / 224 * 1.8556
        red = (data[w * h * 5 // 4 + chroma] - 128) / 224 * 1.5748
        green = (-0.2126 * red - 0.0722 * blue) / 0.7152
        return np.array([luma + red, luma + green, luma + blue])

    return at


def _export(source: Path | None, colors: SourceColors, **options: object) -> tuple[str, ...]:
    return build_chunk_render_args(
        source,
        "out.mp4",
        preset=_PRESET,
        availability=resolve_preset_availability(_PRESET, _PROBE),
        chunk=_CHUNK,
        probe=_PROBE,
        options=ChunkRenderOptions(
            fps=25,
            source_start_sec=0.2,
            colors=colors,
            ffmpeg_bin=resolve_ffmpeg(),
            **options,  # type: ignore[arg-type]
        ),
    )


def _grid(*cameras: tuple[Path, SourceColors]) -> tuple[str, ...]:
    tiles = [
        CompositeTileInput(f"c{n}", path, 0.2, source_dims=(64, 36), colors=colors)
        for n, (path, colors) in enumerate(cameras)
    ]
    return build_composite_chunk_render_args(
        tiles,
        "out.mp4",
        preset=_PRESET,
        availability=resolve_preset_availability(_PRESET, _PROBE),
        chunk=_CHUNK,
        probe=_PROBE,
        options=ChunkRenderOptions(fps=25, ffmpeg_bin=resolve_ffmpeg()),
    )


def _broll(source: Path, colors: SourceColors) -> tuple[str, ...]:
    overlay = VideoOverlay(
        overlay_id="b",
        kind="broll",
        row=0,
        start_sec=0.0,
        end_sec=0.2,
        content=MediaOverlayContent(asset_id="b", source_start_sec=0.0, fit_mode="cover"),
    )
    rect = resolve_overlay_rect(
        "broll", aspect="16:9", canvas_width=1920, canvas_height=1080, fit_mode="cover"
    )
    item = ChunkOverlayInput(overlay, source, rect, colors=colors)
    return _export(None, colors, source_mode="slate", overlays=(item,))


def _preview(source: Path, colors: SourceColors) -> tuple[str, ...]:
    return build_proxy_transcode_args(
        source,
        "out.mp4",
        tier="proxy_540p",
        source_dims=(1920, 1080),
        probe=_PROBE,
        start_sec=0.0,
        duration_sec=1.0,
        fps=25,
        colors=colors,
        ffmpeg_bin=resolve_ffmpeg(),
    )


def _first_pixel(picture: Path) -> np.ndarray:
    raw = ("-pix_fmt", "rgb24", "-f", "rawvideo", "-")
    argv = [resolve_ffmpeg(), "-v", "error", "-i", str(picture), *raw]
    rgb = subprocess.run(argv, check=True, capture_output=True, timeout=60).stdout
    return np.array(list(rgb[:3])) / 255


def _near(rgb: Color, *, hdr: bool = True) -> object:
    return pytest.approx(to_bt709(np.array(rgb), "hlg") if hdr else np.array(rgb), abs=0.03)


@pytest.mark.parametrize("rgb", [_SKIN, _RED, (0.75, 0.75, 0.75)])
@pytest.mark.parametrize("build", [_export, _broll, _preview])
def test_real_ffmpeg_gives_an_hdr_file_ordinary_colors(
    tmp_path: Path, build: Callable[[Path, SourceColors], tuple[str, ...]], rgb: Color
) -> None:
    size = (960, 540) if build is _preview else (1920, 1080)
    shown = _picture(build(_file(tmp_path / "hdr.mov", rgb), source_colors(_HLG)), size)
    assert shown(0.5, 0.5) == _near(rgb)


def test_an_hdr_file_that_does_not_name_its_colors_is_read_as_bt2020(tmp_path: Path) -> None:
    camera = _file(tmp_path / "hdr.mov", _RED, named=False)
    assert _picture(_export(camera, source_colors(_HLG)), (1920, 1080))(0.5, 0.5) == _near(_RED)


def test_the_cameras_of_a_grid_match_whatever_their_files_are(tmp_path: Path) -> None:
    ordinary = SourceColors()
    argv = _grid(
        (_file(tmp_path / "phone.mov", _RED), source_colors(_HLG)),
        (_file(tmp_path / "camera.mov", _RED, "bt709"), ordinary),
        (_file(tmp_path / "webcam.mov", _RED, "smpte170m"), ordinary),
        (_file(tmp_path / "screen.mov", _RED, "bt709", named=False), SourceColors(named=False)),
    )
    shown = _picture(argv, (1920, 1080))
    assert shown(0.25, 0.25) == _near(_RED)
    for x, y in ((0.75, 0.25), (0.25, 0.75), (0.75, 0.75)):
        assert shown(x, y) == _near(_RED, hdr=False), (x, y)


@pytest.mark.parametrize(
    ("space", "named"), [("bt709", True), ("smpte170m", True), ("bt709", False)]
)
def test_a_preview_and_a_still_of_an_ordinary_file_match_its_export(
    tmp_path: Path, space: str, named: bool
) -> None:
    clip = _file(tmp_path / "clip.mov", _RED, space, named=named)
    colors = SourceColors(named=named)
    for argv, size in ((_preview(clip, colors), (960, 540)), (_export(clip, colors), (1920, 1080))):
        assert _picture(argv, size)(0.5, 0.5) == _near(_RED, hdr=False)
    still = tmp_path / "still.jpg"
    plan = plan_full_res_still("a" * 64, 0.5, duration_sec=1.0)
    argv = build_full_res_still_args(clip, still, plan, colors=colors, ffmpeg_bin=resolve_ffmpeg())
    subprocess.run(argv, check=True, capture_output=True, timeout=60)
    assert _first_pixel(still) == _near(_RED, hdr=False)


@pytest.mark.parametrize("space", ["bt709", "smpte170m"])
def test_broll_over_an_hdr_camera_keeps_its_own_colors(tmp_path: Path, space: str) -> None:
    clip = _file(tmp_path / "clip.mov", _RED, space)
    assert _picture(_broll(clip, SourceColors()), (1920, 1080))(0.5, 0.5) == _near(_RED, hdr=False)


def test_real_ffmpeg_stills_have_the_right_color(tmp_path: Path) -> None:
    colors, ffmpeg = source_colors(_HLG), resolve_ffmpeg()
    clip = _file(tmp_path / "hdr.mov", _SKIN)
    still, sheet, picture = (tmp_path / n for n in ("still.jpg", "sheet.jpg", "broll.png"))
    plan = plan_full_res_still("a" * 64, 0.5, duration_sec=1.0)
    grid = plan_sprite_sheets("a" * 64, 1.0)
    builds = (
        build_full_res_still_args(clip, still, plan, colors=colors, ffmpeg_bin=ffmpeg),
        build_sprite_sheet_args(clip, sheet, grid.sheets[0], colors=colors, ffmpeg_bin=ffmpeg),
        build_clip_picture_args(
            clip, picture, 0.5, crop=None, width=64, height=36, colors=colors, ffmpeg_bin=ffmpeg
        ),
    )
    for argv, path in zip(builds, (still, sheet, picture), strict=True):
        subprocess.run(argv, check=True, capture_output=True, timeout=60)
        assert _first_pixel(path) == _near(_SKIN), path.name


def test_pieces_of_an_hdr_file_have_a_key_of_their_own() -> None:
    hdr = SourceColors(Path("/colors/hlg-to-bt709-1.cube"))
    single = ResolvedSlice(_CHUNK, Path("cam.mov"), "cam", 0.0)
    tiles = (CompositeTileSlice("a", Path("cam.mov"), "cam", 0.0),) * 2
    keys = {
        chunk_sync_cache_key("base", slices)
        for slices in (
            [single],
            [dataclasses.replace(single, colors=hdr)],
            [dataclasses.replace(single, tiles=tiles)],
            [
                dataclasses.replace(
                    single, tiles=(tiles[0], dataclasses.replace(tiles[1], colors=hdr))
                )
            ],
        )
    }
    assert len(keys) == 4
