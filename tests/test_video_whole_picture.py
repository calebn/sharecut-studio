"""A picture of another shape can be shown whole, in every place alike (#6037, #6045)."""

from __future__ import annotations

import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from tests.test_video_grid_gaps import _episode, _piece

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.video_composite_args import compute_composite_tile_rects
from podcast_mcp.engines.video_encoder_tier import probe_video_encoder_tier
from podcast_mcp.engines.video_export_presets import get_export_preset
from podcast_mcp.engines.video_handoff import render_fcpxml, render_otio
from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.engines.video_reframe import fit_inside
from podcast_mcp.models import (
    EpisodeProject,
    FrameBox,
    Overlay,
    Shot,
    SourceRecording,
    save_project,
)
from podcast_mcp.models.video import VideoStreamInfo
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import apply_camera_label, draw_overlay_picture
from podcast_mcp.services.media import video_render as svc
from podcast_mcp.services.media._video_export_handoff import build_handoff_spec
from podcast_mcp.util.binaries import FFmpegPairResolutionError

_WIDE, _TALL = (320, 180), (180, 320)
_ALL = {aspect: FrameBox(aspect=aspect, whole=True) for aspect in ("16:9", "9:16", "1:1")}
_EDGES = {
    "left": (255, 0, 0),
    "right": (0, 0, 255),
    "top": (0, 255, 0),
    "bottom": (255, 255, 0),
}
_WHITE, _BLACK = (255, 255, 255), (0, 0, 0)
Rect = tuple[int, int, int, int]


@pytest.fixture(scope="module")
def engine() -> FFmpegEngine:
    try:
        found = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")
    if probe_video_encoder_tier(found).tier == "none":
        pytest.skip("No compatible H.264 encoder available in this environment")
    return found


def _edged(size: tuple[int, int]) -> str:
    """A white picture with an edge of its own color on each side."""
    w, h = size
    edge = 24
    boxes = (
        (0, 0, w, edge, "lime"),
        (0, h - edge, w, edge, "yellow"),
        (0, edge, edge, h - 2 * edge, "red"),
        (w - edge, edge, edge, h - 2 * edge, "blue"),
    )
    drawn = ",".join(f"drawbox=x={x}:y={y}:w={bw}:h={bh}:c={c}:t=fill" for x, y, bw, bh, c in boxes)
    return f"color=white:s={w}x{h}:r=30:d=6,{drawn}"


def _write(engine: FFmpegEngine, path: Path, size: tuple[int, int]) -> None:
    how = ["-frames:v", "1"] if path.suffix == ".png" else ["-c:v", "mpeg4", "-q:v", "2"]
    argv = [engine.ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", _edged(size), *how]
    subprocess.run([*argv, str(path)], check=True, timeout=60)


def _show(root: Path, shots: list[Shot]) -> ProjectWorkspace:
    """A show with a wide camera "a" and an upright one "b"."""
    ws = _episode(root, {"a": [(0.0, 6.0, "")], "b": [(0.0, 6.0, "")]}, shots)
    upright = ws.project.source_by_id("b0")
    assert upright is not None and upright.video is not None
    upright.video.width, upright.video.height = _TALL
    return ws


def _film(engine: FFmpegEngine, project: EpisodeProject, path: Path, size: tuple[int, int]) -> None:
    _write(engine, path, size)
    source = project.source_by_id(path.stem)
    assert source is not None and source.storage is not None
    source.storage.quick_fp = compute_quick_fp(path).digest


def _add_picture(project: EpisodeProject, name: str, size: tuple[int, int]) -> None:
    video = VideoStreamInfo(
        codec="mpeg4", width=size[0], height=size[1], fps_num=30, fps_den=1, duration_sec=6.0
    )
    known = video if name.endswith(".mp4") else None
    project.sources.append(
        SourceRecording(id=name, path=f"raw/{name}", duration_sec=6.0, video=known)
    )


def _frame(engine: FFmpegEngine, video: Path, at: float, size: tuple[int, int]) -> np.ndarray:
    argv = [engine.ffmpeg, "-v", "error", "-ss", f"{at}", "-i", str(video), "-frames:v", "1"]
    raw = subprocess.check_output([*argv, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], timeout=60)
    return np.frombuffer(raw, np.uint8).reshape(size[1], size[0], 3)


def _is(pixels: np.ndarray, x: float, y: float, rgb: tuple[int, int, int]) -> None:
    seen = pixels[round(y), round(x), :3].astype(int)
    assert np.abs(seen - rgb).max() < 60, ((round(x), round(y)), seen.tolist(), rgb)


def _shows_whole(pixels: np.ndarray, place: Rect, source: tuple[int, int]) -> None:
    """All of the *source* picture is where ``fit_inside`` has it in *place*, black beside it."""
    x, y, w, h = place
    fx, fy, fw, fh = fit_inside(source, w, h)
    left, top, right, bottom = x + fx, y + fy, x + fx + fw, y + fy + fh
    near = 8
    _is(pixels, (left + right) / 2, (top + bottom) / 2, _WHITE)
    _is(pixels, left + near, (top + bottom) / 2, _EDGES["left"])
    _is(pixels, right - near, (top + bottom) / 2, _EDGES["right"])
    for px in (left + near, right - near):  # All four corners of the picture are there.
        _is(pixels, px, top + near, _EDGES["top"])
        _is(pixels, px, bottom - near, _EDGES["bottom"])
    if fx or fy:
        for px, py in ((x + 2, y + 2), (x + w - 3, y + h - 3), (x + 2, y + h - 3)):
            _is(pixels, px, py, _BLACK)
    if fx:
        _is(pixels, left - near, (top + bottom) / 2, _BLACK)
        _is(pixels, right + near, (top + bottom) / 2, _BLACK)
    if fy:
        _is(pixels, (left + right) / 2, top - near, _BLACK)
        _is(pixels, (left + right) / 2, bottom + near, _BLACK)


def _fills(pixels: np.ndarray, size: tuple[int, int], source: tuple[int, int]) -> None:
    """No black anywhere, and the two edges that are over the frame are cut off."""
    w, h = size
    over = source[0] * h - w * source[1]
    cut = ("left", "right") if over > 0 else ("top", "bottom") if over < 0 else ()
    middles = {
        "left": (6, h / 2),
        "right": (w - 7, h / 2),
        "top": (w / 2, 6),
        "bottom": (w / 2, h - 7),
    }
    for side, (px, py) in middles.items():
        _is(pixels, px, py, _WHITE if side in cut else _EDGES[side])


@pytest.mark.parametrize(
    "preset_id", ["youtube_1080p", "social_vertical", "social_square", "social_portrait"]
)
def test_an_export_shows_all_of_every_picture_that_asks_for_it(
    tmp_path: Path, engine: FFmpegEngine, preset_id: Any
) -> None:
    fills = {aspect: FrameBox(aspect=aspect) for aspect in _ALL}
    shots = [
        Shot(id="wide", start=0.0, end=1.0, cam="a"),
        Shot(id="tall", start=1.0, end=2.0, cam="b"),
        Shot(id="grid", start=2.0, end=3.0, cam="a", also=["b"]),
        # A shot can fill the frame with a camera that shows whole, and lies under the overlays.
        Shot(id="over", start=3.0, end=6.0, cam="a", framing=fills),
    ]
    ws = _show(tmp_path / "ep", shots)
    project, raw = ws.project, tmp_path / "ep" / "raw"
    for camera in project.timeline.cameras:
        camera.framing = dict(_ALL)
    for name, size in (("a0.mp4", _WIDE), ("b0.mp4", _TALL)):
        _film(engine, project, raw / name, size)
    for name, size in (("slide.png", _WIDE), ("photo.png", _TALL), ("phone.mp4", _TALL)):
        _add_picture(project, name, size)
        _write(engine, raw / name, size)
    overlay = {"framing": dict(_ALL)}
    project.timeline.program.overlays = [
        Overlay(id="slide", kind="still", start=3.5, end=4.0, ref="slide.png", **overlay),
        Overlay(id="photo", kind="still", start=4.0, end=4.5, ref="photo.png", **overlay),
        Overlay(id="phone", kind="broll", start=4.5, end=5.0, ref="phone.mp4", **overlay),
        # As every overlay was before there was a choice.
        Overlay(id="old", kind="still", start=5.0, end=5.5, ref="photo.png"),
    ]
    ws = ProjectWorkspace.open(save_project(project))
    out = tmp_path / "ep" / "export" / "whole.mp4"
    options = svc.VideoRenderOptions(
        preset_id=preset_id, output_path=out, require_master_audio=False
    )
    svc.render_project_video(ws, options=options, ffmpeg_bin=engine.ffmpeg)

    preset = get_export_preset(preset_id)
    size = (preset.width, preset.height)
    full = (0, 0, *size)
    _shows_whole(_frame(engine, out, 0.5, size), full, _WIDE)
    _shows_whole(_frame(engine, out, 1.5, size), full, _TALL)
    pair = _frame(engine, out, 2.5, size)
    for rect, source in zip(compute_composite_tile_rects(2, *size), (_WIDE, _TALL), strict=True):
        _shows_whole(pair, (rect.x, rect.y, rect.width, rect.height), source)
    _fills(_frame(engine, out, 3.2, size), size, _WIDE)
    _shows_whole(_frame(engine, out, 3.75, size), full, _WIDE)
    _shows_whole(_frame(engine, out, 4.25, size), full, _TALL)
    _shows_whole(_frame(engine, out, 4.75, size), full, _TALL)
    _fills(_frame(engine, out, 5.25, size), size, _TALL)


def test_a_clip_shows_all_of_the_picture_too(tmp_path: Path, engine: FFmpegEngine) -> None:
    ws = _show(tmp_path / "ep", [Shot(id="s1", start=0.0, end=6.0, cam="a")])
    ws.project.timeline.cameras[0].framing = {"9:16": _ALL["9:16"]}
    _film(engine, ws.project, tmp_path / "ep" / "raw" / "a0.mp4", _WIDE)
    ws = ProjectWorkspace.open(save_project(ws.project))
    options = svc.SocialClipRenderOptions(require_master_audio=False, write_sidecar=False)
    made = svc.render_project_social_clip(
        ws,
        clip_id="clip",
        start_sec=1.0,
        end_sec=2.0,
        options=options,
        ffmpeg_bin=engine.ffmpeg,
    )
    size = (1080, 1920)
    out = tmp_path / "ep" / made.video_relpath
    _shows_whole(_frame(engine, out, 0.5, size), (0, 0, *size), _WIDE)


def _overlay_pixels(
    engine: FFmpegEngine, project: EpisodeProject, root: Path, aspect: Any, size: tuple[int, int]
) -> np.ndarray:
    picture = draw_overlay_picture(project, root, "o", aspect, ffmpeg_bin=engine.ffmpeg)
    argv = [engine.ffmpeg, "-v", "error", "-i", "-", "-f", "rawvideo", "-pix_fmt", "rgba", "-"]
    raw = subprocess.run(argv, input=picture, capture_output=True, check=True, timeout=60).stdout
    return np.frombuffer(raw, np.uint8).reshape(size[1], size[0], 4)


_SIZES = [("16:9", (1920, 1080)), ("9:16", (1080, 1920)), ("1:1", (1080, 1080))]


@pytest.mark.parametrize(("aspect", "size"), [*_SIZES, ("4:5", (1080, 1350))])
def test_the_app_draws_an_overlay_whole_as_the_export_does(
    tmp_path: Path, engine: FFmpegEngine, aspect: Any, size: tuple[int, int]
) -> None:
    root = tmp_path / "ep"
    project = _show(root, []).project
    for name, source in (("photo.png", _TALL), ("slide.png", _WIDE), ("phone.mp4", _TALL)):
        _write(engine, root / "raw" / name, source)
        _add_picture(project, name, source)
        kind: Any = "broll" if name.endswith(".mp4") else "still"
        overlay = Overlay(id="o", kind=kind, start=0.0, end=2.0, ref=name, framing=dict(_ALL))
        project.timeline.program.overlays = [overlay]
        pixels = _overlay_pixels(engine, project, root, aspect, size)
        _shows_whole(pixels, (0, 0, *size), source)
        assert pixels[:, :, 3].min() == 255  # The room beside it hides the show.


_PALETTE = "split[a][b];[a]palettegen=reserve_transparent=1[p];[b][p]paletteuse"


@pytest.mark.parametrize("saved_with", ["null", _PALETTE], ids=["rgba", "palette"])
def test_a_logo_that_is_see_through_itself_keeps_the_show_around_it(
    tmp_path: Path, engine: FFmpegEngine, saved_with: str
) -> None:
    root = tmp_path / "ep"
    project = _show(root, []).project
    half = "color=c=lime:s=100x200:r=1:d=1,format=rgba,pad=200:200:0:0:black@0"
    logo = root / "raw" / "logo.png"
    argv = [engine.ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", f"{half},{saved_with}"]
    subprocess.run([*argv, "-frames:v", "1", str(logo)], check=True, timeout=60)
    _add_picture(project, "logo.png", (200, 200))
    overlay = Overlay(id="o", kind="still", start=0.0, end=2.0, ref="logo.png", framing=dict(_ALL))
    project.timeline.program.overlays = [overlay]
    pixels = _overlay_pixels(engine, project, root, "16:9", (1920, 1080))
    # The logo is 1080 wide in the middle, and only its left half is there.
    assert np.abs(pixels[540, 700].astype(int) - [0, 255, 0, 255]).max() <= 2
    assert [pixels[540, x, 3] for x in (100, 1200, 1800)] == [0, 0, 0]
    # Cropped to fill the frame, the empty half of it stays empty as well.
    overlay.framing = None
    pixels = _overlay_pixels(engine, project, root, "16:9", (1920, 1080))
    assert [pixels[540, x, 3] for x in (700, 1200)] == [255, 0]


def test_an_export_piece_is_made_again_only_for_a_picture_that_changes(tmp_path: Path) -> None:
    ws = _show(tmp_path / "ep", [Shot(id="s1", start=0.0, end=6.0, cam="a", also=["b"])])
    camera = ws.project.timeline.cameras[1]
    before = _piece(ws)[0]
    camera.framing = {"16:9": FrameBox(aspect="16:9", cx=0.4, zoom=1.5)}
    cropped = _piece(ws)[0]
    camera.framing = {"16:9": FrameBox(aspect="16:9", cx=0.4, zoom=1.5, whole=True)}
    whole = _piece(ws)[0]
    assert len({before, cropped, whole}) == 3
    # The crop that is kept beside it is not in the picture.
    camera.framing = {"16:9": _ALL["16:9"]}
    assert _piece(ws)[0] == whole
    camera.framing = {"9:16": FrameBox(aspect="9:16")}
    upright = _piece(ws)[0]
    camera.framing = {"9:16": _ALL["9:16"]}
    assert _piece(ws)[0] == upright  # Another shape's choice.


def test_a_hand_off_says_which_pictures_show_whole(tmp_path: Path) -> None:
    ws = _show(
        tmp_path / "ep",
        [
            Shot(id="s1", start=0.0, end=3.0, cam="b", framing=dict(_ALL)),
            Shot(id="s2", start=3.0, end=6.0, cam="b"),
        ],
    )
    spec = build_handoff_spec(ws.project, ws.path.parent.resolve(), None)
    whole, fills = spec.video_clips
    assert whole.metadata == {"framing_aspect": "16:9", "framing_whole": True}
    assert not (fills.metadata or {}).get("framing_whole")
    assert '"framing_whole": true' in render_otio(spec)
    assert render_fcpxml(spec).count('<adjust-conform type="fit"') == 1


@pytest.mark.parametrize(
    ("typed", "written"),
    [
        ("Side cam", "Side cam"),
        ("\u200fדנה\u200e", "\u200fדנה\u200e"),
        ("a\u200d\ufdd0\U0001ffff\x07", "a\u200d\ufdd0\U0001ffff"),
    ],
)
def test_a_hand_off_calls_a_camera_by_its_new_name(
    tmp_path: Path, typed: str, written: str
) -> None:
    ws = _show(tmp_path / "ep", [Shot(id="s1", start=0.0, end=3.0, cam="b")])
    apply_camera_label(ws.project, "b", typed)
    spec = build_handoff_spec(ws.project, ws.path.parent.resolve(), None)
    assert spec.video_clips[0].name == written
    xml = render_fcpxml(spec)
    assert f'name="{written}"' in xml
    ET.fromstring(xml)
    render_otio(spec)


def test_a_hand_off_works_with_an_older_name_that_shows_nothing(tmp_path: Path) -> None:
    ws = _show(tmp_path / "ep", [Shot(id="s1", start=0.0, end=3.0, cam="b")])
    ws.project.timeline.cameras[1].label = "\x07\uffff"
    spec = build_handoff_spec(ws.project, ws.path.parent.resolve(), None)
    assert spec.video_clips[0].name == "b"
