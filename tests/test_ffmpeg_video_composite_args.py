"""Tests for pure FFmpeg multi-camera composite tile layout & argv builder (VID-11, #6269)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from podcast_mcp.engines.ffmpeg.video_args import (
    ChunkOverlayInput,
    ChunkRenderOptions,
)
from podcast_mcp.engines.ffmpeg.video_composite_args import (
    CompositeTileInput,
    CompositeTileRect,
    build_composite_chunk_render_args,
    compute_composite_tile_rects,
    compute_tile_cover_crop,
)
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe, degraded_none_probe
from podcast_mcp.engines.video_export_presets import (
    VIDEO_EXPORT_PRESETS,
    ExportChunk,
    resolve_preset_availability,
)
from podcast_mcp.engines.video_overlays import MediaOverlayContent, OverlayRect, VideoOverlay
from podcast_mcp.engines.video_reframe import PixelCrop
from podcast_mcp.util.coded_error import CodedValueError


def _hw_probe(encoder: str = "h264_videotoolbox") -> VideoEncoderProbe:
    return VideoEncoderProbe("hw", encoder, "ok", (encoder,), (), "a" * 64)


def _assert_non_overlapping_even(
    rects: tuple[CompositeTileRect, ...], canvas_w: int, canvas_h: int
) -> None:
    for r in rects:
        assert r.x >= 0 and r.y >= 0
        assert r.x % 2 == 0 and r.y % 2 == 0
        assert r.width % 2 == 0 and r.height % 2 == 0
        assert r.x + r.width <= canvas_w and r.y + r.height <= canvas_h
    for i, a in enumerate(rects):
        for b in rects[i + 1 :]:
            disjoint = (
                a.x + a.width <= b.x
                or b.x + b.width <= a.x
                or a.y + a.height <= b.y
                or b.y + b.height <= a.y
            )
            assert disjoint


def test_compute_composite_tile_rects_layouts_and_guards() -> None:
    # 2-up landscape (side-by-side) and square (side-by-side) vs vertical (top/bottom)
    r2_land = compute_composite_tile_rects(2, 1920, 1080)
    assert r2_land == (
        CompositeTileRect(0, 0, 960, 1080),
        CompositeTileRect(960, 0, 960, 1080),
    )
    _assert_non_overlapping_even(r2_land, 1920, 1080)

    r2_sq = compute_composite_tile_rects(2, 1080, 1080)
    assert r2_sq == (
        CompositeTileRect(0, 0, 540, 1080),
        CompositeTileRect(540, 0, 540, 1080),
    )
    _assert_non_overlapping_even(r2_sq, 1080, 1080)

    r2_vert = compute_composite_tile_rects(2, 1080, 1920)
    assert r2_vert == (
        CompositeTileRect(0, 0, 1080, 960),
        CompositeTileRect(0, 960, 1080, 960),
    )
    _assert_non_overlapping_even(r2_vert, 1080, 1920)

    # 3-up landscape (hero left + 2 stacked right) & portrait (hero top + 2 bottom)
    r3_land = compute_composite_tile_rects(3, 1920, 1080)
    assert r3_land == (
        CompositeTileRect(0, 0, 960, 1080),
        CompositeTileRect(960, 0, 960, 540),
        CompositeTileRect(960, 540, 960, 540),
    )
    _assert_non_overlapping_even(r3_land, 1920, 1080)

    r3_vert = compute_composite_tile_rects(3, 1080, 1920)
    assert r3_vert == (
        CompositeTileRect(0, 0, 1080, 960),
        CompositeTileRect(0, 960, 540, 960),
        CompositeTileRect(540, 960, 540, 960),
    )
    _assert_non_overlapping_even(r3_vert, 1080, 1920)

    # 4-up 2x2 grid
    r4 = compute_composite_tile_rects(4, 1920, 1080)
    assert r4 == (
        CompositeTileRect(0, 0, 960, 540),
        CompositeTileRect(960, 0, 960, 540),
        CompositeTileRect(0, 540, 960, 540),
        CompositeTileRect(960, 540, 960, 540),
    )
    _assert_non_overlapping_even(r4, 1920, 1080)

    for bad_call in (
        lambda: compute_composite_tile_rects(1, 1920, 1080),
        lambda: compute_composite_tile_rects(10, 1920, 1080),
        lambda: compute_composite_tile_rects(9, 4, 4),
        lambda: compute_composite_tile_rects(2, 2, 1080),
        lambda: CompositeTileRect(1, 0, 100, 100),
        lambda: CompositeTileRect(0, 0, 101, 100),
    ):
        with pytest.raises(CodedValueError):
            bad_call()


def _old_two_three_four(count: int, w: int, h: int) -> tuple[CompositeTileRect, ...]:
    cw, ch = w - w % 2, h - h % 2
    wa, ha = (cw // 2) & ~1, (ch // 2) & ~1
    wb, hb = cw - wa, ch - ha
    rect = CompositeTileRect
    if count == 2:
        if cw >= ch:
            return (rect(0, 0, wa, ch), rect(wa, 0, wb, ch))
        return (rect(0, 0, cw, ha), rect(0, ha, cw, hb))
    if count == 3:
        if cw >= ch:
            return (rect(0, 0, wa, ch), rect(wa, 0, wb, ha), rect(wa, ha, wb, hb))
        return (rect(0, 0, cw, ha), rect(0, ha, wa, hb), rect(wa, ha, wb, hb))
    return (rect(0, 0, wa, ha), rect(wa, 0, wb, ha), rect(0, ha, wa, hb), rect(wa, ha, wb, hb))


@pytest.mark.parametrize("size", [(1080, 1350), (1366, 768), (854, 480), (1081, 1081), (722, 1282)])
@pytest.mark.parametrize("count", [2, 3, 4])
def test_two_to_four_tiles_draw_as_before_on_odd_half_sizes(
    count: int, size: tuple[int, int]
) -> None:
    assert compute_composite_tile_rects(count, *size) == _old_two_three_four(count, *size)


def test_grids_past_four_center_a_short_last_row() -> None:
    r5 = compute_composite_tile_rects(5, 1920, 1080)
    assert r5 == (
        CompositeTileRect(0, 0, 640, 540),
        CompositeTileRect(640, 0, 640, 540),
        CompositeTileRect(1280, 0, 640, 540),
        CompositeTileRect(320, 540, 640, 540),
        CompositeTileRect(960, 540, 640, 540),
    )
    r9 = compute_composite_tile_rects(9, 1920, 1080)
    assert {(r.width, r.height) for r in r9} == {(640, 360)}
    assert r9[-1] == CompositeTileRect(1280, 720, 640, 360)
    r7_vert = compute_composite_tile_rects(7, 1080, 1920)
    assert r7_vert[-1] == CompositeTileRect(270, 1440, 540, 480)
    assert compute_composite_tile_rects(6, 1080, 1080)[3] == CompositeTileRect(0, 540, 360, 540)
    for count in range(5, 10):
        for w, h in ((1920, 1080), (1080, 1920), (1080, 1080), (1080, 1350), (1282, 722)):
            rects = compute_composite_tile_rects(count, w, h)
            assert len(rects) == count
            _assert_non_overlapping_even(rects, w, h)


def test_build_composite_chunk_render_args_lays_out_nine_tiles() -> None:
    probe = _hw_probe()
    preset = VIDEO_EXPORT_PRESETS["youtube_1080p"]
    avail = resolve_preset_availability(preset, probe, fps=30)
    chunk = ExportChunk(0, 0, 30, 30, 0.0, 1.0, 1.0, "")
    tiles = [
        CompositeTileInput(f"cam_{i}", f"raw/cam_{i}.mp4", 0.0, source_dims=(1920, 1080))
        for i in range(9)
    ]
    argv = build_composite_chunk_render_args(
        tiles, "c.mp4", preset=preset, availability=avail, chunk=chunk, probe=probe
    )
    graph = argv[argv.index("-filter_complex") + 1]
    assert sum(f"raw/cam_{i}.mp4" in argv for i in range(9)) == 9
    assert "overlay=x=1280:y=720" in graph


def test_build_composite_chunk_render_args_tiles_crop_overlays_and_ass() -> None:
    probe = _hw_probe()
    preset = VIDEO_EXPORT_PRESETS["youtube_1080p"]
    avail = resolve_preset_availability(preset, probe, fps=30)
    chunk = ExportChunk(0, 0, 30, 30, 0.0, 1.0, 1.0, "")
    ov = VideoOverlay(
        overlay_id="ov_b",
        kind="broll",
        row=0,
        start_sec=0.2,
        end_sec=0.8,
        content=MediaOverlayContent(asset_id="src_ov", source_start_sec=0.0),
    )
    # 3-up mixing play + cross-aspect source_dims (triggers crop), hold, slate, overlay & ASS
    tiles = (
        CompositeTileInput(
            camera_id="cam_a",
            source_path="raw/cam_a.mp4",
            source_start_sec=0.0,
            source_mode="play",
            source_dims=(1920, 1080),
        ),
        CompositeTileInput(
            camera_id="cam_b",
            source_path="raw/cam_b.mp4",
            source_start_sec=4.5,
            source_mode="hold",
            crop=PixelCrop(100, 0, 720, 540),
        ),
        CompositeTileInput(
            camera_id="cam_c",
            source_path=None,
            source_start_sec=None,
            source_mode="slate",
        ),
    )
    argv = build_composite_chunk_render_args(
        tiles,
        "cache/comp.mp4",
        preset=preset,
        availability=avail,
        chunk=chunk,
        probe=probe,
        options=ChunkRenderOptions(
            fps=30,
            subtitles_ass_path="export/caps.ass",
            overlays=(ChunkOverlayInput(ov, "raw/broll.mp4", OverlayRect(0, 0, 1920, 1080)),),
        ),
    )
    fc = argv[argv.index("-filter_complex") + 1]
    assert (
        "[0:v]setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709,setsar=1[v0]"
        in fc
    )
    # Tile 1 (hero left 960x1080 from 1920x1080 -> auto center cover crop to 960x1080)
    assert (
        "[1:v]settb=AVTB,setpts=max(PTS-(0.000000+0.002000)/TB\\,0),"
        "tpad=stop_mode=clone:stop_duration=3.000000,fps=fps=30:start_time=0:round=up,trim=end_frame=30,"
        "crop=960:1080:480:0,scale=960:1080" in fc
    )
    assert "[v0][tile1]overlay=x=0:y=0:shortest=0[comp1]" in fc
    # Tile 2 explicit crop + tpad EOF-safe hold at 4.5s (top right)
    assert (
        "setpts=max(PTS-(0.500000-0.000002)/TB\\,0),tpad=stop_mode=clone:stop_duration=2.033333"
        in fc
    )
    assert "crop=720:540:100:0,scale=960:540:flags=lanczos,setsar=1[tile2]" in fc
    assert "[comp1][tile2]overlay=x=960:y=0:shortest=0[comp2]" in fc
    # Tile 3 black slate tile (bottom right)
    assert (
        "[3:v]setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709,setsar=1[tile3]"
        in fc
    )
    assert "[comp2][tile3]overlay=x=960:y=540:shortest=0[comp3]" in fc
    assert "overlay=x=0:y=0:enable='between(t,0.183333,0.783333)'[vc4]" in fc
    assert "[vc4]ass=filename=export/caps.ass:fontsdir=" in fc
    assert argv[argv.index("-map") + 1] == "[vout]"
    assert argv[argv.index("-frames:v") + 1] == "30"

    # Cross-aspect 2-up triggers automatic cover crop on 16:9 source in 960x1080 half-tile
    argv_2up = build_composite_chunk_render_args(
        (
            CompositeTileInput("cam_a", "raw/cam_a.mp4", 0.0, "play", source_dims=(1920, 1080)),
            CompositeTileInput("cam_b", "raw/cam_b.mp4", 0.0, "play", source_dims=(1080, 1920)),
        ),
        "cache/c2.mp4",
        preset=preset,
        availability=avail,
        chunk=chunk,
        probe=probe,
    )
    fc_2up = argv_2up[argv_2up.index("-filter_complex") + 1]
    assert "crop=960:1080:480:0,scale=960:1080:flags=lanczos" in fc_2up
    assert "crop=1080:1216:0:352,scale=960:1080:flags=lanczos" in fc_2up

    # Odd effective dimensions floor cleanly to even lavfi canvas matching tile rects
    odd_avail = replace(avail, effective_width=1921, effective_height=1081)
    argv_odd = build_composite_chunk_render_args(
        (
            CompositeTileInput("cam_a", "raw/cam_a.mp4", 0.0, "play"),
            CompositeTileInput("cam_b", "raw/cam_b.mp4", 0.0, "play"),
        ),
        "cache/odd.mp4",
        preset=preset,
        availability=odd_avail,
        chunk=chunk,
        probe=probe,
    )
    assert any("color=c=black:s=1920x1080:" in tok for tok in argv_odd)


def test_composite_input_validation_errors() -> None:
    probe = _hw_probe()
    preset = VIDEO_EXPORT_PRESETS["youtube_1080p"]
    avail = resolve_preset_availability(preset, probe, fps=30)
    chunk = ExportChunk(0, 0, 30, 30, 0.0, 1.0, 1.0, "")
    t_ok = CompositeTileInput("cam_a", "raw/cam_a.mp4", 0.0)
    bad_mode: Any = "bad"
    bad_crop: Any = "bad_crop"

    t_slate_with_path = CompositeTileInput(
        "cam_c", "raw/cam_c.mp4", None, "slate", source_dims=(640, 480)
    )
    assert t_slate_with_path.source_path == "raw/cam_c.mp4"
    bad_tiles: Any = "not-a-seq"
    bad_item: Any = ["not-a-tile"]
    bad_dims: Any = (1920,)
    for bad_fn in (
        lambda: CompositeTileInput("", "raw/a.mp4"),
        lambda: CompositeTileInput("cam_a", "raw/a.mp4", source_mode=bad_mode),
        lambda: CompositeTileInput("cam_a", None, source_mode="play"),
        lambda: CompositeTileInput("cam_a", "raw/a.mp4", crop=bad_crop),
        lambda: CompositeTileInput("cam_a", "raw/a.mp4", source_dims=(1, 1080)),
        lambda: CompositeTileInput("cam_a", "raw/a.mp4", source_dims=bad_dims),
        lambda: build_composite_chunk_render_args(
            bad_tiles, "c.mp4", preset=preset, availability=avail, chunk=chunk, probe=probe
        ),
        lambda: build_composite_chunk_render_args(
            [t_ok, bad_item[0]],
            "c.mp4",
            preset=preset,
            availability=avail,
            chunk=chunk,
            probe=probe,
        ),
        lambda: build_composite_chunk_render_args(
            [t_ok], "c.mp4", preset=preset, availability=avail, chunk=chunk, probe=probe
        ),
        lambda: build_composite_chunk_render_args(
            [t_ok] * 10,
            "c.mp4",
            preset=preset,
            availability=avail,
            chunk=chunk,
            probe=probe,
        ),
        lambda: build_composite_chunk_render_args(
            [t_ok, t_ok],
            "c.mp4",
            preset=VIDEO_EXPORT_PRESETS["youtube_4k"],
            availability=avail,
            chunk=chunk,
            probe=probe,
        ),
        lambda: build_composite_chunk_render_args(
            [t_ok, t_ok],
            "c.mp4",
            preset=preset,
            availability=resolve_preset_availability(preset, degraded_none_probe(), fps=30),
            chunk=chunk,
            probe=probe,
        ),
    ):
        with pytest.raises(CodedValueError):
            bad_fn()


def test_compute_tile_cover_crop_pan_zoom_and_validation() -> None:
    rect_land = CompositeTileRect(0, 0, 960, 1080)
    assert compute_tile_cover_crop((1920, 1080), rect_land) == PixelCrop(480, 0, 960, 1080)
    assert compute_tile_cover_crop((1920, 1080), rect_land, cx=0.2, cy=0.5, zoom=1.0) == PixelCrop(
        0, 0, 960, 1080
    )
    assert compute_tile_cover_crop((1920, 1080), rect_land, cx=0.8, cy=0.5, zoom=1.0) == PixelCrop(
        960, 0, 960, 1080
    )
    zoomed = compute_tile_cover_crop((1920, 1080), rect_land, cx=0.2, cy=0.5, zoom=2.0)
    assert zoomed == PixelCrop(144, 270, 480, 540)

    rect_port = CompositeTileRect(0, 0, 1080, 960)
    assert compute_tile_cover_crop((1080, 1920), rect_port, cx=0.5, cy=0.2, zoom=1.0) == PixelCrop(
        0, 0, 1080, 960
    )
    assert compute_tile_cover_crop((1080, 1920), rect_port, cx=0.5, cy=0.8, zoom=1.0) == PixelCrop(
        0, 960, 1080, 960
    )

    assert compute_tile_cover_crop((960, 1080), rect_land, cx=0.2, cy=0.8, zoom=1.0) is None
    assert compute_tile_cover_crop((960, 1080), rect_land, cx=0.8, cy=0.2, zoom=2.0) == PixelCrop(
        480, 0, 480, 540
    )

    bad_dims: Any = (1920,)
    bad_rect: Any = (0, 0, 960, 1080)
    for bad in (
        lambda: compute_tile_cover_crop(bad_dims, rect_land),
        lambda: compute_tile_cover_crop((1, 1080), rect_land),
        lambda: compute_tile_cover_crop((1920, 1080), bad_rect),
        lambda: compute_tile_cover_crop((1920, 1080), rect_land, cx=1.2),
        lambda: compute_tile_cover_crop((1920, 1080), rect_land, cy=-0.1),
        lambda: compute_tile_cover_crop((1920, 1080), rect_land, zoom=0.5),
    ):
        with pytest.raises(CodedValueError):
            bad()
