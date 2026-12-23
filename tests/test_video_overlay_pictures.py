"""Overlays in the app's picture as an export draws them (#6045)."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from tests.test_video_reframe_routes import _make_client, _save_project_fixture

from podcast_mcp.models import EpisodeProject, Overlay, SourceRecording, load_project, save_project
from podcast_mcp.models.video import FrameBox
from podcast_mcp.services.media import draw_overlay_picture
from podcast_mcp.services.media._video_render_captions import _title_text
from podcast_mcp.util.coded_error import CodedValueError

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
W, H = 1920, 1080


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args], check=True)


def _pixels(picture: bytes) -> np.ndarray:
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", "-", "-pix_fmt", "rgba", "-f", "rawvideo", "-"],
        input=picture,
        capture_output=True,
        check=True,
    ).stdout
    return np.frombuffer(raw, np.uint8).reshape(H, W, 4)


@pytest.fixture
def episode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A show with a name title, a logo with a see-through half, and red-then-blue b-roll."""
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    path = _save_project_fixture(tmp_path / "ep", with_video=True)
    project = load_project(path)
    project.sources += [
        SourceRecording(id="logo", path="raw/logo.png"),
        SourceRecording(id="cutaway", path="raw/cutaway.mp4", duration_sec=2.0),
    ]
    project.timeline.program.overlays = [
        Overlay(id="title", kind="lower_third", start=0.0, end=2.0, ref="host"),
        Overlay(id="logo", kind="still", start=1.0, end=3.0, ref="logo"),
        Overlay(id="cutaway", kind="broll", start=2.0, end=5.0, ref="cutaway"),
    ]
    save_project(project, path)
    return path


@pytest.fixture
def media(episode: Path) -> EpisodeProject:
    raw = episode.parent / "raw"
    raw.mkdir(exist_ok=True)
    half = "color=c=lime:s=960x1080,format=rgba,pad=1920:1080:0:0:black@0"
    _ffmpeg("-f", "lavfi", "-i", half, "-frames:v", "1", str(raw / "logo.png"))
    scenes = "color=red:s=320x180:d=1[a];color=blue:s=320x180:d=1[b];[a][b]concat"
    _ffmpeg("-f", "lavfi", "-i", scenes, "-c:v", "mpeg4", "-q:v", "2", str(raw / "cutaway.mp4"))
    return load_project(episode)


@needs_ffmpeg
def test_a_name_title_covers_only_its_own_place(episode: Path) -> None:
    answer = _make_client(served_project=episode).get("/api/video/overlays/title/picture")
    assert answer.status_code == 200, answer.text
    assert answer.headers["content-type"] == "image/png"
    alpha = _pixels(answer.content)[:, :, 3]
    rows, columns = np.flatnonzero(alpha.any(axis=1)), np.flatnonzero(alpha.any(axis=0))
    assert rows.min() > 800 and rows.max() < H - 60
    assert columns.max() < W // 2
    # Drawn whole, not at the start of its fade.
    assert alpha.max() == 255


@needs_ffmpeg
def test_a_name_title_stands_at_its_side_and_never_leaves_the_frame(episode: Path) -> None:
    project = load_project(episode)

    def box(**text: Any) -> tuple[int, int, int, int]:
        title = Overlay(id="t", kind="lower_third", start=0.0, end=2.0, ref="host", **text)
        project.timeline.program.overlays = [title]
        alpha = _pixels(draw_overlay_picture(project, episode.parent, "t", "16:9"))[:, :, 3]
        rows, columns = np.flatnonzero(alpha.any(axis=1)), np.flatnonzero(alpha.any(axis=0))
        # One box, also around two lines of different length.
        inside = alpha[rows.min() + 2 : rows.max() - 1, columns.min() + 2 : columns.max() - 1]
        assert inside.min() > 200
        return int(columns.min()), int(columns.max()), int(rows.min()), int(rows.max())

    left, right = box(name="Alice"), box(name="Alice", align="right")
    middle = box(name="Alice", align="center")
    assert left[0] == pytest.approx(W - 1 - right[1], abs=2)
    assert sum(middle[:2]) / 2 == pytest.approx(W / 2, abs=2)
    two = box(name="Alice", subtitle="Host of a show with a long name")
    assert two[1] > left[1] and two[2] < left[2] and two[3] == left[3]
    long = box(name="W" * 60, subtitle="M" * 60)
    assert long[0] == left[0] and long[1] < W - 100
    # A crop box puts it nearer to an edge, which leaves less room.
    for cx in (0.2, 1.0):
        place = {"16:9": FrameBox(aspect="16:9", cx=cx)}
        placed = box(
            name="PROFESSOR ALEXANDRIA MONTGOMERY-FITZGERALD, KENT UNIVERSITY", framing=place
        )
        assert placed[0] > 100 and placed[1] < W - 100


def test_the_line_under_a_long_name_stays_smaller_than_the_name() -> None:
    text = _title_text("Professor Alexandria Montgomery-Fitzgerald", "Host", height=1920, width=864)
    name, under = (int(size) for size in re.findall(r"\\fs(\d+)", text))
    assert under < name < 56


@needs_ffmpeg
def test_a_still_keeps_its_see_through_part_and_its_crop(
    media: EpisodeProject, episode: Path
) -> None:
    whole = _pixels(draw_overlay_picture(media, episode.parent, "logo", "16:9"))
    assert tuple(whole[540, 400]) == (0, 255, 0, 255)
    assert whole[540, 1500, 3] == 0
    media.timeline.program.overlays[1].framing = {
        "16:9": FrameBox(aspect="16:9", cx=0.25, cy=0.5, zoom=2.0)
    }
    close = _pixels(draw_overlay_picture(media, episode.parent, "logo", "16:9"))
    assert close[540, 1500, 3] == 255


@needs_ffmpeg
@pytest.mark.parametrize(("at_sec", "colour"), [(0.2, 0), (1.5, 2), (2.9, 2)])
def test_b_roll_shows_the_moment_and_holds_its_last_frame(
    media: EpisodeProject, episode: Path, at_sec: float, colour: int
) -> None:
    picture = draw_overlay_picture(media, episode.parent, "cutaway", "16:9", at_sec=at_sec)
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
        input=picture,
        capture_output=True,
        check=True,
    ).stdout
    assert int(np.argmax(np.frombuffer(raw, np.uint8))) == colour


@needs_ffmpeg
def test_a_see_through_clip_lets_the_show_through(media: EpisodeProject, episode: Path) -> None:
    clip = episode.parent / "raw" / "cutaway.mov"
    half = "color=c=lime:s=160x180:d=1,format=rgba,pad=320:180:0:0:black@0"
    _ffmpeg("-f", "lavfi", "-i", half, "-c:v", "qtrle", str(clip))
    media.sources[-1].path = "raw/cutaway.mov"
    drawn = _pixels(draw_overlay_picture(media, episode.parent, "cutaway", "16:9"))
    assert (drawn[540, 400, 3], drawn[540, 1500, 3]) == (255, 0)


def test_a_missing_overlay_or_file_is_refused(episode: Path) -> None:
    client = _make_client(served_project=episode)
    unknown = client.get("/api/video/overlays/nope/picture")
    assert (unknown.status_code, unknown.json()["detail"]) == (400, "The show has no such overlay.")
    gone = client.get("/api/video/overlays/cutaway/picture")
    assert (gone.status_code, gone.json()["detail"]) == (
        400,
        "Overlay 'cutaway' media file is absent on disk.",
    )
    assert client.get("/api/video/overlays/title/picture?at_sec=-1").status_code == 422
    assert client.get("/api/video/overlays/title/picture?aspect=2:1").status_code == 422


def test_a_file_outside_the_project_is_not_read(episode: Path) -> None:
    project = load_project(episode)
    project.sources[-1].path = "../elsewhere.mp4"
    with pytest.raises(CodedValueError):
        draw_overlay_picture(project, episode.parent, "cutaway", "16:9")
