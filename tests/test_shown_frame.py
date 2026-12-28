"""The small picture beside a comment: what the show has on screen at that moment (#6044)."""

from __future__ import annotations

import shutil
import subprocess
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from tests.test_review_picture_routes import FP_A, _dist, _seed_camera_episode

from podcast_mcp.gui.routes import review_picture, video_proxies
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import Shot, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.review_shares import create_listen_share
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.media import VideoProxyService, draw_shown_frame, plan_review_picture
from podcast_mcp.services.media.review_picture_plan import moment_shown_at
from podcast_mcp.services.remote_mcp.limits import (
    get_host_limiters,
    reset_host_limiters_for_tests,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.workspace_admission import WorkspaceBusyError, exclusive_relocation

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
RED, GREEN, BLUE = 0, 1, 2


@pytest.fixture
def ws(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Any,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> ProjectWorkspace:
    """A 10 s camera, red for its first half and then blue, with a 360p preview."""
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    request.addfinalizer(reset_host_limiters_for_tests)
    reset_host_limiters_for_tests()
    ws = _seed_camera_episode(minimal_project, sample_wav)
    segment = _preview(ws, "360p")
    _paint(segment, "color=red:s=640x360:d=5[a];color=blue:s=640x360:d=5[b];[a][b]concat")
    return ws


def _paint(segment: Path, scenes: str) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            scenes,
            "-c:v",
            "mpeg4",
            "-q:v",
            "2",
            str(segment),
        ],
        check=True,
    )


def _preview(ws: ProjectWorkspace, size: str) -> Path:
    root = VideoProxyService(ws.path.parent).cache_location().cache_root
    segment = root / FP_A / "proxies" / size / "seg_00000.mp4"
    segment.parent.mkdir(parents=True, exist_ok=True)
    return segment


def _colour(jpeg: bytes) -> int:
    assert jpeg.startswith(b"\xff\xd8")
    raw = subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-i",
            "-",
            "-vf",
            "scale=1:1,format=rgb24",
            "-f",
            "rawvideo",
            "-",
        ],
        input=jpeg,
        capture_output=True,
        check=True,
    ).stdout
    return int(np.argmax(np.frombuffer(raw, np.uint8)))


def _client(tmp_path: Path, project: Path | None = None) -> TestClient:
    return TestClient(create_app(static_dir=_dist(tmp_path), served_project=project))


@needs_ffmpeg
@pytest.mark.parametrize(("at_sec", "colour"), [(0.0, RED), (4.9, RED), (5.0, BLUE), (9.999, BLUE)])
def test_a_moment_shows_the_frame_on_screen_then(
    ws: ProjectWorkspace, at_sec: float, colour: int
) -> None:
    jpeg = draw_shown_frame(ws.project, ws.path.parent, at_sec)
    assert _colour(jpeg) == colour
    assert len(jpeg) < 20_000
    # A published version reads its frozen plan the same way.
    assert draw_shown_frame(plan_review_picture(ws.project), ws.path.parent, at_sec) == jpeg


@needs_ffmpeg
def test_a_moment_past_the_first_preview_file_reads_the_one_it_is_in(ws: ProjectWorkspace) -> None:
    second = _preview(ws, "360p").with_name("seg_00001.mp4")
    _paint(second, "color=lime:s=640x360:d=5[a];color=red:s=640x360:d=5[b];[a][b]concat")
    plan = plan_review_picture(ws.project)
    (piece,) = plan.pieces
    files = {key: replace(file, duration_sec=20.0) for key, file in plan.files.items()}
    frames = tuple(replace(frame, end=20.0) for frame in plan.frames or ())
    plan = replace(plan, files=files, pieces=(replace(piece, end=20.0),), frames=frames)
    # The last one is a rounding error before the second file starts.
    for at_sec, colour in ((9.99, BLUE), (10.0, GREEN), (14.9, GREEN), (15.0, RED), (20.0, RED)):
        assert _colour(draw_shown_frame(plan, ws.path.parent, at_sec)) == colour, at_sec
    assert _colour(draw_shown_frame(plan, ws.path.parent, 10.0 - 1e-9)) == GREEN


@needs_ffmpeg
def test_the_larger_preview_stands_in_for_a_missing_one(ws: ProjectWorkspace) -> None:
    _preview(ws, "360p").rename(_preview(ws, "540p"))
    assert _colour(draw_shown_frame(ws.project, ws.path.parent, 1.0)) == RED
    _preview(ws, "540p").unlink()
    with pytest.raises(CodedValueError, match="no preview yet"):
        draw_shown_frame(ws.project, ws.path.parent, 1.0)


@needs_ffmpeg
def test_one_moment_agrees_with_the_whole_plan(ws: ProjectWorkspace) -> None:
    project = ws.project
    (clip,) = [c for c in project.clips if c.track_id == "t1"]
    # Cut 2 to 4 s of the camera out, so the show jumps from second 2 to second 4 of the file.
    head = clip.model_copy(update={"id": "head", "source_end": clip.source_start + 2.0})
    tail = clip.model_copy(
        update={"id": "tail", "source_start": clip.source_start + 4.0}
        | {"timeline_start": clip.timeline_start + 2.0}
    )
    project.clips = [c for c in project.clips if c is not clip] + [head, tail]
    project.timeline.program.shots = [Shot(id="sh_1", start=0.0, end=20.0, cam="cam_a")]
    plan = plan_review_picture(project)
    for at in (0.0, 1.0, 1.999, 2.0, 2.5, 7.0):
        (one,), (whole,) = moment_shown_at(project, at).tiles, moment_shown_at(plan, at).tiles
        assert (one.tile, one.file) == (whole.tile, whole.file)
        assert one.file_sec == pytest.approx(whole.file_sec)
    for at, file_sec in ((1.0, 1.0), (2.5, 4.5)):
        assert moment_shown_at(project, at).tiles[0].file_sec == pytest.approx(file_sec)


@needs_ffmpeg
def test_a_moment_with_no_picture_is_refused(ws: ProjectWorkspace) -> None:
    for shown in (ws.project, plan_review_picture(ws.project)):
        with pytest.raises(CodedValueError, match="no picture at this moment") as refused:
            draw_shown_frame(shown, ws.path.parent, 500.0)
        assert refused.value.code == "not_found"


@needs_ffmpeg
def test_the_host_and_each_link_see_their_own_picture(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shares = ShareService(ws)
    ver = ReviewService(ws).publish(label="v1")
    pinned = shares.create(review_version_id=ver["id"])["token"]
    listen = create_listen_share(ws.project, review_version_id=ver["id"])["token"]
    client = _client(tmp_path, ws.path)

    host = client.get("/api/video/frame", params={"at_sec": 6.0})
    guest = client.get(f"/api/review/{pinned}/frame", params={"at_sec": 6.0})
    for answer in (host, guest):
        assert (answer.status_code, answer.headers["content-type"]) == (200, "image/jpeg")
        assert answer.headers["cache-control"] == "private, max-age=60"
        assert _colour(answer.content) == BLUE

    # The edit loses its cameras. The published version still has its picture.
    project = ProjectWorkspace.open(ws.path).project
    project.timeline.cameras = []
    project.timeline.program.shots = []
    save_project(project, ws.path)
    assert client.get("/api/video/frame", params={"at_sec": 6.0}).status_code == 404
    still = client.get(f"/api/review/{pinned}/frame", params={"at_sec": 6.0})
    assert _colour(still.content) == BLUE

    gone = client.get(f"/api/review/{pinned}/frame", params={"at_sec": 500})
    assert gone.status_code == 404
    assert str(ws.path.parent) not in gone.text
    assert client.get(f"/api/review/{listen}/frame", params={"at_sec": 1}).status_code == 403
    assert client.get("/api/review/nope/frame", params={"at_sec": 1}).status_code == 404
    for bad in ("-1", "nan", "inf", ""):
        for url in ("/api/video/frame", f"/api/review/{pinned}/frame"):
            assert client.get(url, params={"at_sec": bad}).status_code == 422
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    for url in ("/api/video/frame", f"/api/review/{pinned}/frame"):
        assert client.get(url, params={"at_sec": 1}).status_code == 403


@needs_ffmpeg
def test_many_pictures_never_use_up_what_the_page_reads_with(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_REVIEW_FRAME_BURST", "3")
    monkeypatch.setenv("PODCAST_REVIEW_FRAME_RPM", "0")
    monkeypatch.setenv("PODCAST_REVIEW_FRAME_CONCURRENT", "1")
    reset_host_limiters_for_tests()
    ver = ReviewService(ws).publish(label="v1")
    token = ShareService(ws).create(review_version_id=ver["id"])["token"]
    client = _client(tmp_path)
    url = f"/api/review/{token}/frame"

    gate = get_host_limiters().review_frame_concurrent
    assert gate.try_enter(token).allowed
    assert client.get(url, params={"at_sec": 1}).status_code == 429
    gate.exit(token)
    # A refused, a failed and a drawn picture all give their place back.
    assert client.get(url, params={"at_sec": 500}).status_code == 404
    assert client.get(url, params={"at_sec": 1}).status_code == 200
    spent = client.get(url, params={"at_sec": 1})
    assert (spent.status_code, "retry-after" in spent.headers) == (429, True)
    assert gate.try_enter(token).allowed
    assert client.get(f"/api/review/{token}/project").status_code == 200


@needs_ffmpeg
def test_the_episode_cannot_move_while_its_picture_is_drawn(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ver = ReviewService(ws).publish(label="v1")
    token = ShareService(ws).create(review_version_id=ver["id"])["token"]
    client = _client(tmp_path, ws.path)
    workspace = ws.project.workspace_ref
    assert workspace is not None
    refused: list[bool] = []

    def move() -> None:
        try:
            with exclusive_relocation(workspace, tmp_path / "moved", timeout=0):
                refused.append(False)
        except WorkspaceBusyError:
            refused.append(True)

    def draw(*args: Any, **kwargs: Any) -> bytes:
        mover = threading.Thread(target=move)
        mover.start()
        mover.join()
        return draw_shown_frame(*args, **kwargs)

    for routes in (review_picture, video_proxies):
        monkeypatch.setattr(routes, "draw_shown_frame", draw)
    for url in (f"/api/review/{token}/frame", "/api/video/frame"):
        assert client.get(url, params={"at_sec": 1}).status_code == 200
    assert refused == [True, True]
    move()
    assert refused[-1] is False
