from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.engines.video_plan_layers import (
    Rect,
    framing_for,
    layout_for,
    pixel_crop,
    slot_rects,
)
from podcast_mcp.engines.video_reframe import center_crop_rect
from podcast_mcp.models import Camera, Shot
from podcast_mcp.models.video import FrameBox, ProgramOutput, VideoStreamInfo
from podcast_mcp.util.coded_error import CodedValueError

CROPS = json.loads((Path(__file__).parent / "fixtures/camera_crops.json").read_text("utf-8"))


def stream(width: int = 1920, height: int = 1080, rotation: int = 0) -> VideoStreamInfo:
    return VideoStreamInfo(
        codec="h264", width=width, height=height, fps_num=30, rotation=rotation, duration_sec=60.0
    )


def test_layouts_follow_the_camera_count() -> None:
    assert [layout_for(n) for n in (1, 2, 3, 4)] == ["single", "split_2up", "grid_3up", "grid_4up"]
    assert [layout_for(n) for n in range(5, 10)] == [f"grid_{n}up" for n in range(5, 10)]
    with pytest.raises(CodedValueError) as raised:
        layout_for(10)
    assert raised.value.code == "plan_too_many_layers"


def test_slots_match_the_compositor_grid() -> None:
    assert slot_rects("single", 1920, 1080) == (Rect(0, 0, 1920, 1080),)
    assert slot_rects("split_2up", 1920, 1080) == (Rect(0, 0, 960, 1080), Rect(960, 0, 960, 1080))
    assert slot_rects("split_2up", 1080, 1920) == (Rect(0, 0, 1080, 960), Rect(0, 960, 1080, 960))
    assert slot_rects("grid_3up", 1080, 1920) == (
        Rect(0, 0, 1080, 960),
        Rect(0, 960, 540, 960),
        Rect(540, 960, 540, 960),
    )
    assert slot_rects("grid_4up", 1920, 1080)[3] == Rect(960, 540, 960, 540)


def test_grids_past_four_center_the_short_last_row() -> None:
    assert slot_rects("grid_5up", 1920, 1080)[3:] == (
        Rect(320, 540, 640, 540),
        Rect(960, 540, 640, 540),
    )
    assert slot_rects("grid_9up", 1920, 1080)[8] == Rect(1280, 720, 640, 360)
    assert slot_rects("grid_9up", 1080, 1920)[8] == Rect(270, 1536, 540, 384)


def test_a_full_frame_slot_crops_nothing() -> None:
    assert pixel_crop(stream(), Rect(0, 0, 1920, 1080), None) == Rect(0, 0, 1920, 1080)


def test_a_vertical_slot_takes_the_centre_crop() -> None:
    centre = center_crop_rect(1920, 1080, "9:16").to_pixel_crop(1920, 1080)
    found = pixel_crop(stream(), Rect(0, 0, 1080, 1920), None)
    assert found == Rect(centre.x, centre.y, centre.width, centre.height) == Rect(656, 0, 608, 1080)


def test_a_frame_box_moves_and_zooms_the_crop_inside_the_frame() -> None:
    box = FrameBox(aspect="16:9", cx=0.95, cy=0.5, zoom=2.0)
    assert pixel_crop(stream(), Rect(0, 0, 1920, 1080), box) == Rect(960, 270, 960, 540)


def test_a_rotated_stream_crops_its_upright_frame() -> None:
    assert pixel_crop(stream(rotation=90), Rect(0, 0, 1080, 1920), None) == Rect(0, 0, 1080, 1920)


def test_framing_prefers_the_shot_then_the_camera_then_the_output() -> None:
    shot_box = FrameBox(aspect="9:16", cx=0.2)
    cam_box = FrameBox(aspect="9:16", cx=0.4, zoom=1.5)
    out_box = FrameBox(aspect="9:16", cx=0.6)
    camera = Camera(id="cam0", label="A", follows_track_id="t", framing={"9:16": cam_box})
    bare = Camera(id="cam1", label="B", follows_track_id="t")
    shot = Shot(id="s", start=0.0, end=1.0, cam="cam0", framing={"9:16": shot_box})
    output = ProgramOutput(id="o", aspect="9:16", framing_default=out_box)
    assert framing_for("9:16", camera, shot, output) == shot_box
    assert framing_for("9:16", camera, None, output) == cam_box
    # Another shape takes only where the crop looks, not how close it is.
    assert framing_for("16:9", camera, shot, output) == FrameBox(aspect="9:16", cx=0.4)
    assert framing_for("9:16", bare, shot, output) == out_box
    assert framing_for("9:16", bare, None, ProgramOutput(id="o", aspect="9:16")) is None


@pytest.mark.parametrize("case", CROPS["cases"], ids=lambda c: f"{c['for']} from {c['has']}")
def test_a_camera_crops_each_shape_for_itself(case: dict[str, Any]) -> None:
    boxes = {name: FrameBox.model_validate(box) for name, box in CROPS["crops"].items()}
    framing = {name: boxes[name] for name in case["has"]} or None
    camera = Camera.model_validate(
        {"id": "c", "label": "A", "follows_track_id": "t", "framing": framing}
    )
    box = None if case["gives"] is None else boxes[case["gives"]]
    if box is not None and not case["own"]:
        box = box.model_copy(update={"zoom": 1.0, "whole": False})
    assert camera.crop_for(case["for"]) == box
