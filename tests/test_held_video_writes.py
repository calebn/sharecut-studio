"""An approval never undoes a camera pick, crop or look that the person chose after it was asked."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from tests.test_times_read_at import BOTH, _no_transcript_gate, _propose, _send, _show, cut

from podcast_mcp.models import load_project
from podcast_mcp.models.video import Program

pytestmark = pytest.mark.agent_review_required

__all__ = ["_no_transcript_gate"]

Command = tuple[str, dict[str, Any]]


def _box(cx: float, aspect: str = "9:16") -> dict[str, Any]:
    return {"aspect": aspect, "cx": cx, "zoom": 1.5}


def _approve(path: Path, ids: list[str]) -> list[str]:
    held = _send(path, "ApproveEdits", ids=ids, hold_blocked=True)["held"]
    return [row["code"] for row in held]


def _program(path: Path) -> Program:
    return load_project(path).timeline.program


def _pinned(path: Path) -> list[str]:
    return [shot.cam for shot in _program(path).shots if shot.source == "pinned"]


def _crops(path: Path) -> object:
    (camera,) = [c for c in load_project(path).timeline.cameras if c.id == "camA"]
    return camera.framing


def _captions(path: Path) -> object:
    return _program(path).captions


def _colors(path: Path) -> object:
    return _program(path).colors


def _font(path: Path) -> object:
    return _program(path).font


def _rates(path: Path) -> object:
    return {o.aspect: (o.fps_num, o.fps_den) for o in _program(path).outputs}


def _director(path: Path) -> object:
    return _program(path).director


PIN_B: Command = ("PinShot", {"cam": "camB", "start": 50.0, "end": 55.0})
CASES: list[Any] = [
    pytest.param(
        ("PinShot", {"cam": "camA", "start": 50.0, "end": 55.0}), PIN_B, _pinned, id="pin"
    ),
    pytest.param(("UnpinShots", {"start": 40.0, "end": 60.0}), PIN_B, _pinned, id="unpin"),
    pytest.param(
        ("SetCameraFraming", {"camera_id": "camA", "framing": _box(0.3)}),
        ("SetCameraFraming", {"camera_id": "camA", "framing": _box(0.7)}),
        _crops,
        id="camera crop",
    ),
    pytest.param(
        ("SetCaptions", {"enabled": True, "style_id": "bold"}),
        ("SetCaptions", {"style_id": "clean"}),
        _captions,
        id="captions",
    ),
    pytest.param(
        ("SetVideoColors", {"clear": True}),
        ("SetVideoColors", {"text": "#FF0000"}),
        _colors,
        id="colors",
    ),
    pytest.param(
        ("SetVideoFont", {"font": "nunito"}),
        ("SetVideoFont", {"font": "bebas_neue"}),
        _font,
        id="font",
    ),
    pytest.param(
        ("SetOutputs", {"clear": True}),
        ("SetOutputs", {"outputs": [{"aspect": "16:9", "fps_num": 25}]}),
        _rates,
        id="frame rate",
    ),
    pytest.param(
        ("SetDirectorParams", {"min_shot_sec": 3.0}),
        ("SetDirectorParams", {"min_shot_sec": 1.0}),
        _director,
        id="director",
    ),
]
#: Something for the commands that take away.
FIRST: dict[str, Command] = {
    "UnpinShots": ("PinShot", {"cam": "camA", "start": 42.0, "end": 45.0}),
    "SetVideoColors": ("SetVideoColors", {"box": "#00FF00"}),
    "SetOutputs": ("SetOutputs", {"outputs": [{"aspect": "9:16", "fps_num": 24}]}),
}


@pytest.mark.parametrize(("asked", "chosen", "read"), CASES)
def test_what_was_chosen_since_stays(
    tmp_path: Path, asked: Command, chosen: Command, read: Callable[[Path], object]
) -> None:
    path = _show(tmp_path)
    if asked[0] in FIRST:
        _send(path, FIRST[asked[0]][0], **FIRST[asked[0]][1])
    ids = _propose(path, asked[0], **asked[1])
    _send(path, chosen[0], **chosen[1])
    mine = read(path)

    assert _approve(path, ids) == ["held_times_changed"]
    assert read(path) == mine


@pytest.mark.parametrize(("asked", "chosen", "read"), CASES)
def test_a_cut_and_a_choice_elsewhere_do_not_hold_it_back(
    tmp_path: Path, asked: Command, chosen: Command, read: Callable[[Path], object]
) -> None:
    path = _show(tmp_path)
    if asked[0] in FIRST:
        _send(path, FIRST[asked[0]][0], **FIRST[asked[0]][1])
    _send(path, "PinShot", cam="camB", start=90.0, end=95.0)
    ids = _propose(path, asked[0], **asked[1])
    before = read(path)
    _send(path, "PinShot", cam="camB", start=80.0, end=85.0)
    cut(10.0, 12.0)(path)

    assert _approve(path, ids) == []
    assert read(path) != before


@pytest.mark.parametrize(
    "asked", [{"framing": {"1:1": _box(0.3, "1:1")}}, {"whole": True}], ids=["crop", "whole"]
)
def test_a_crop_for_another_shape_is_kept(tmp_path: Path, asked: dict[str, Any]) -> None:
    path = _show(tmp_path, [(60.0, 64.0)])
    overlay = _program(path).overlays[0].id
    ids = _propose(path, "UpdateOverlay", overlay_id=overlay, **asked)
    _send(path, "UpdateOverlay", overlay_id=overlay, framing={"9:16": _box(0.8)})

    assert _approve(path, ids) == ["held_times_changed"]
    ((aspect, box),) = (_program(path).overlays[0].framing or {}).items()
    assert (aspect, box.cx, box.whole) == ("9:16", 0.8, False)


@pytest.mark.parametrize(
    "chosen",
    [
        ("SetShotAngle", {"cam": "camB"}),
        ("SetShotFraming", {"camera_id": "camA", "framing": _box(0.8)}),
    ],
    ids=["camera", "crop"],
)
def test_a_pinned_shot_that_was_changed_since_keeps_it(tmp_path: Path, chosen: Command) -> None:
    path = _show(tmp_path)
    _send(path, "PinShot", cam="camA", start=50.0, end=55.0)
    (shot,) = [s.id for s in _program(path).shots if s.source == "pinned"]
    ids = _propose(path, "UnpinShots", shot_ids=[shot])
    ids = _propose(path, "PinShot", cam="camB", start=50.0, end=55.0)
    _send(path, chosen[0], shot_id=shot, **chosen[1])
    mine = [s for s in _program(path).shots if s.source == "pinned"]

    assert _approve(path, ids) == ["held_times_changed"] * 2
    assert [s for s in _program(path).shots if s.source == "pinned"] == mine


def test_a_pick_on_a_part_that_was_moved_away_is_kept(tmp_path: Path) -> None:
    path = _show(tmp_path)
    ids = _propose(path, "PinShot", cam="camA", start=50.0, end=60.0)
    move = {"source_start": 55.0, "source_end": 65.0, "insert_at": 20.0, "track_ids": BOTH}
    _send(path, "MoveSegment", **move)
    _send(path, "PinShot", cam="camB", start=21.0, end=23.0)

    assert _approve(path, ids) == ["held_times_changed"]
    assert _pinned(path) == ["camB"]
