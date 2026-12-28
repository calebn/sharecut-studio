"""A review link shows the show: grids, crops and all of a picture, as an export does (#6044)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from tests.test_review_picture_routes import _dist
from tests.test_video_grid_gaps import _BLUE, _GRID, _RED, _WHOLE, _YELLOW, _episode, _write_color

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import FrameBox, Shot, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.media import (
    PicturePlan,
    VideoProxyService,
    draw_shown_frame,
    plan_review_picture,
)
from podcast_mcp.services.media.review_picture_plan import PictureTile, moment_shown_at
from podcast_mcp.util import process
from podcast_mcp.util.coded_error import CodedValueError

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
_SINGLE = Shot(id="s2", start=3.0, end=6.0, cam="b")


@pytest.fixture
def ws(tmp_path: Path, tmp_workspace: Any) -> ProjectWorkspace:
    """Three seconds of a 3-up, then camera "b" alone. Camera "d" is never on screen."""
    grid = _GRID.model_copy(update={"end": 3.0})
    return _episode(tmp_path / "ep", _WHOLE, [grid, _SINGLE])


def _fp(ws: ProjectWorkspace, camera_file: str) -> str:
    source = ws.project.source_by_id(camera_file)
    assert source is not None and source.storage is not None and source.storage.quick_fp
    return source.storage.quick_fp


def _preview(ws: ProjectWorkspace, camera_file: str, size: str = "360p") -> Path:
    root = VideoProxyService(ws.path.parent).cache_location().cache_root
    segment = root / _fp(ws, camera_file) / "proxies" / size / "seg_00000.mp4"
    segment.parent.mkdir(parents=True, exist_ok=True)
    return segment


def _all_previews(ws: ProjectWorkspace) -> None:
    for camera_file in ("a0", "b0", "b1", "c0", "d0"):
        for size in ("360p", "540p"):
            _preview(ws, camera_file, size).write_bytes(f"{camera_file} {size}".encode())


def _names(plan: PicturePlan) -> list[tuple[float, float, str]]:
    assert plan.frames is not None
    return [
        (round(f.start, 3), round(f.end, 3), "".join(tile.camera_id for tile in f.tiles))
        for f in plan.frames
    ]


def test_every_camera_of_a_shot_has_its_place_and_its_own_file(ws: ProjectWorkspace) -> None:
    plan = plan_review_picture(ws.project)
    assert _names(plan) == [(0.0, 3.0, "abc"), (3.0, 6.0, "b")]
    played = {(p.camera_id, p.media_id, round(p.start, 3), round(p.end, 3)) for p in plan.pieces}
    # "b" goes on from the grid into its own shot, over the 0.3 s in which it holds a frame.
    assert played == {
        ("a", "m-a0", 0.0, 3.0),
        ("b", "m-b0", 0.0, 1.0),
        ("b", "m-b0", 1.0, 1.3),
        ("b", "m-b1", 1.3, 6.0),
        ("c", "m-c0", 0.0, 3.0),
    }
    assert plan.quick_fps() == {_fp(ws, name) for name in ("a0", "b0", "b1", "c0")}


def test_each_tile_has_the_crop_that_an_export_gives_it(ws: ProjectWorkspace) -> None:
    project = ws.project
    a, b, _c, _d = project.timeline.cameras
    a.framing = {"16:9": FrameBox(aspect="16:9", cx=0.2, zoom=2.0)}
    b.framing = {"9:16": FrameBox(aspect="9:16", cx=0.7, zoom=3.0)}
    grid, single = project.timeline.program.shots
    # A shot's own crop is for its first camera alone.
    grid.framing = {"16:9": FrameBox(aspect="16:9", whole=True)}
    second = single.model_copy(update={"id": "s3", "start": 5.0})
    second.framing = {"16:9": FrameBox(aspect="16:9", cy=0.1, zoom=1.5)}
    project.timeline.program.shots = [grid, single.model_copy(update={"end": 5.0}), second]

    plan = plan_review_picture(project)

    assert plan.frames is not None
    # The upright crop lends "b" its center and not its zoom.
    lent = PictureTile("b", 320, 180, cx=0.7)
    assert [frame.tiles for frame in plan.frames] == [
        (PictureTile("a", 320, 180, whole=True), lent, PictureTile("c", 320, 180)),
        (lent,),
        (PictureTile("b", 320, 180, cy=0.1, zoom=1.5),),
    ]
    assert [round(frame.start, 3) for frame in plan.frames] == [0.0, 3.0, 5.0]
    # The next shot goes on in the same file: another crop is no jump in it.
    assert sum(piece.camera_id == "b" and piece.end > 3.0 for piece in plan.pieces) == 1
    stored = PicturePlan.from_json(json.loads(json.dumps(plan.to_json())))
    assert (stored.shape, stored.pieces, stored.frames) == (plan.shape, plan.pieces, plan.frames)


@pytest.mark.parametrize(
    "tile",
    [
        ["a", 320, 180, 0.5, 0.5, 1.0],
        ["a", 0, 180, 0.5, 0.5, 1.0, False],
        ["a", 320, 180, 2.0, 0.5, 1.0, False],
        ["a", 320, 180, 0.5, 0.5, 0.0, False],
    ],
)
def test_a_stored_frame_that_makes_no_sense_is_refused(
    ws: ProjectWorkspace, tile: list[Any]
) -> None:
    raw = {**plan_review_picture(ws.project).to_json(), "frames": [[0.0, 3.0, [tile]]]}
    with pytest.raises(CodedValueError):
        PicturePlan.from_json(raw)


def _link(ws: ProjectWorkspace, *, follow_latest: bool) -> str:
    premix = ws.path.parent / "artifacts" / "premix.wav"
    premix.parent.mkdir(exist_ok=True)
    shutil.copy(ws.path.parent / "raw" / "lead.wav", premix)
    version = ReviewService(ws).publish(label="Cut 1")
    share = ShareService(ws).create(review_version_id=version["id"], follow_latest=follow_latest)
    return str(share["token"])


@pytest.mark.parametrize("follow_latest", [True, False], ids=["live", "published"])
def test_a_guest_gets_the_cameras_on_screen_only_where_they_show(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, follow_latest: bool
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    _all_previews(ws)
    token = _link(ws, follow_latest=follow_latest)
    client = TestClient(create_app(static_dir=_dist(tmp_path)))

    manifest = client.get(f"/api/review/{token}/project").json()["review_picture"]["manifest"]

    plain = {"width": 320, "height": 180}
    assert manifest["frames"] == [
        {"startSec": 0.0, "endSec": 3.0, "tiles": [{"cameraId": c, **plain} for c in "abc"]},
        {"startSec": 3.0, "endSec": 6.0, "tiles": [{"cameraId": "b", **plain}]},
    ]
    assert {entry["cameraId"] for entry in manifest["entries"]} == {"a", "b", "c"}
    for tier in ("proxy_360p", "proxy_540p"):
        indexes = [e["segmentIndex"] for e in manifest["entries"] if e["tier"] == tier]
        assert indexes == list(range(len(indexes)))
    base = f"/api/review/{token}/picture"
    for camera_file, status in (("d0", 404), ("a0", None), ("c0", None)):
        got = client.get(f"{base}/{_fp(ws, camera_file)}/proxies/360p/seg_00000.mp4")
        # "a" and "c" play three of their six seconds, so FFmpeg has to cut these files first,
        # and what is no video can't be cut. It is never sent whole.
        assert got.status_code == (status or 404)
        assert b"360p" not in got.content
    assert client.get(f"{base}/{_fp(ws, 'b0')}/proxies/360p/seg_00000.mp4").status_code == 200


def test_a_version_published_before_grids_still_plays_as_it_did(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    _all_previews(ws)
    project = ws.project
    project.timeline.program.shots = [Shot(id="s1", start=0.0, end=6.0, cam="a")]
    save_project(project, ws.path)
    ws = ProjectWorkspace.open(ws.path)
    token = _link(ws, follow_latest=False)
    (timeline,) = ws.path.parent.glob("artifacts/review/*/timeline.json")
    snapshot = json.loads(timeline.read_text())
    old = snapshot["picture"]
    del old["frames"], old["shape"]
    old["aspects"] = {"a": "16:9", "b": "16:9"}
    timeline.write_text(json.dumps(snapshot))
    client = TestClient(create_app(static_dir=_dist(tmp_path)))

    picture = client.get(f"/api/review/{token}/project").json()["review_picture"]

    assert picture["aspectRatio"] == "16:9"
    assert "frames" not in picture["manifest"]
    rows = [(e["cameraId"], e["startSec"], e["endSec"]) for e in picture["manifest"]["entries"]]
    assert rows == [("a", 0.0, 6.0)] * 2
    url = f"/api/review/{token}/picture/{_fp(ws, 'a0')}/proxies/360p/seg_00000.mp4"
    assert client.get(url).content == b"a0 360p"


def test_the_cache_keeps_every_camera_of_a_published_grid(ws: ProjectWorkspace) -> None:
    _link(ws, follow_latest=False)
    project = ProjectWorkspace.open(ws.path).project
    project.timeline.cameras = []
    project.timeline.program.shots = []
    save_project(project, ws.path)
    kept = ReviewService(ProjectWorkspace.open(ws.path)).shared_picture_files()
    assert kept == {_fp(ws, name) for name in ("a0", "b0", "b1", "c0")}


def _pixels(jpeg: bytes) -> np.ndarray:
    raw = process.run(
        ["ffmpeg", "-v", "error", "-i", "-", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        input=jpeg,
        capture_output=True,
        check=True,
    ).stdout
    return np.frombuffer(raw, np.uint8).reshape(180, 320, 3).astype(int)


def _near(pixel: np.ndarray, color: str) -> bool:
    wanted = {_RED: (255, 0, 0), _BLUE: (0, 0, 255), _YELLOW: (255, 255, 0), "black": (0, 0, 0)}
    return bool(np.abs(pixel - np.array(wanted[color])).max() < 60)


@needs_ffmpeg
def test_the_picture_beside_a_comment_is_the_grid(ws: ProjectWorkspace) -> None:
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    for camera_file, color in (("a0", _RED), ("b1", _YELLOW), ("c0", _BLUE)):
        _write_color(ffmpeg, _preview(ws, camera_file), color, 6.0)
    for shown in (ws.project, plan_review_picture(ws.project)):
        picture = _pixels(draw_shown_frame(shown, ws.path.parent, 2.0))
        # 3-up: the lead on the left, the others on the right.
        places = {(90, 80): _RED, (45, 240): _YELLOW, (135, 240): _BLUE}
        assert all(_near(picture[at], color) for at, color in places.items())

    # One without a preview leaves its place black, and the others stay.
    _preview(ws, "c0").unlink()
    picture = _pixels(draw_shown_frame(ws.project, ws.path.parent, 2.0))
    assert _near(picture[135, 240], "black") and _near(picture[90, 80], _RED)


@needs_ffmpeg
def test_the_picture_beside_a_comment_is_cropped_like_the_show(ws: ProjectWorkspace) -> None:
    halves = "color=red:s=320x360:r=30:d=6[l];color=blue:s=320x360:r=30:d=6[r];[l][r]hstack"
    argv = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", halves, "-c:v", "mpeg4", "-q:v", "2"]
    process.run([*argv, str(_preview(ws, "b1"))], check=True)
    cases = {
        (_RED, _BLUE): None,
        (_RED, _RED): FrameBox(aspect="16:9", cx=0.0, zoom=2.0),
        (_BLUE, _BLUE): FrameBox(aspect="16:9", cx=1.0, zoom=2.0),
    }
    for (left, right), box in cases.items():
        shot = ws.project.timeline.program.shots[1]
        shot.framing = None if box is None else {"16:9": box}
        picture = _pixels(draw_shown_frame(ws.project, ws.path.parent, 4.0))
        assert _near(picture[90, 40], left) and _near(picture[90, 280], right)

    # An upright file that is shown whole has room beside it.
    video = next(s.video for s in ws.project.sources if s.id == "b1")
    assert video is not None
    video.width, video.height = 180, 320
    ws.project.timeline.program.shots[1].framing = {"16:9": FrameBox(aspect="16:9", whole=True)}
    moment = moment_shown_at(ws.project, 4.0)
    assert moment.shape == "16:9" and moment.tiles[0].tile == PictureTile("b", 180, 320, whole=True)
    tall = "color=red:s=360x640:r=30:d=6"
    argv[argv.index(halves)] = tall
    process.run([*argv, "-y", str(_preview(ws, "b1"))], check=True)
    picture = _pixels(draw_shown_frame(ws.project, ws.path.parent, 4.0))
    assert _near(picture[90, 160], _RED)
    assert _near(picture[90, 40], "black") and _near(picture[90, 280], "black")
