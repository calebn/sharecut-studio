"""Overlays in the app's picture as an export draws them (#6045)."""

from __future__ import annotations

import re
import shutil
import struct
import subprocess
import zlib
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from tests.test_video_reframe_routes import _make_client, _save_project_fixture
from tests.text_ffmpeg import needs_text_ffmpeg

from podcast_mcp.engines.ffmpeg.video_args import ChunkOverlayInput, _append_overlays_and_ass
from podcast_mcp.engines.ffmpeg.video_picture_args import build_clip_picture_args
from podcast_mcp.engines.video_export_presets import ExportChunk, FrameRate
from podcast_mcp.engines.video_overlays import (
    MediaOverlayContent,
    OverlayKind,
    OverlayRect,
    VideoOverlay,
)
from podcast_mcp.engines.video_reframe import OverlayCrop
from podcast_mcp.models import EpisodeProject, Overlay, SourceRecording, load_project, save_project
from podcast_mcp.models.video import FrameBox, VideoStreamInfo
from podcast_mcp.services.media import draw_overlay_picture
from podcast_mcp.services.media._drawn_picture import draw_picture
from podcast_mcp.services.media._video_render_captions import _title_text, lower_thirds_on_canvas
from podcast_mcp.services.media._video_render_overlays import resolve_overlay_media
from podcast_mcp.util.coded_error import CodedValueError

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
W, H = 1920, 1080


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args], check=True)


def _pixels(picture: bytes, width: int = W, height: int = H) -> np.ndarray:
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", "-", "-pix_fmt", "rgba", "-f", "rawvideo", "-"],
        input=picture,
        capture_output=True,
        check=True,
    ).stdout
    return np.frombuffer(raw, np.uint8).reshape(height, width, 4)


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


@needs_text_ffmpeg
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


@needs_text_ffmpeg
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


@needs_text_ffmpeg
@pytest.mark.parametrize("aspect", ["16:9", "9:16"])
def test_name_titles_up_together_stand_one_above_the_other(episode: Path, aspect: Any) -> None:
    project = load_project(episode)
    size = (1920, 1080) if aspect == "16:9" else (1080, 1920)

    def rows(overlay_id: str) -> tuple[int, int]:
        picture = draw_overlay_picture(project, episode.parent, overlay_id, aspect)
        drawn = np.flatnonzero(_pixels(picture, *size)[:, :, 3].any(axis=1))
        return int(drawn.min()), int(drawn.max())

    def titles(*others: Overlay) -> None:
        first = Overlay(id="a", kind="lower_third", start=0.0, end=4.0, ref="host", name="Alice")
        project.timeline.program.overlays = [first, *others]

    def other(overlay_id: str, start: float, z: int, **text: Any) -> Overlay:
        return Overlay(
            id=overlay_id, kind="lower_third", start=start, end=start + 3, ref="host", z=z, **text
        )

    titles()
    usual = rows("a")
    titles(other("b", 1.0, 1, name="Bo", subtitle="Guest"), other("c", 2.0, 2, name="Cy"))
    assert rows("a") == usual
    b, c = rows("b"), rows("c")
    assert c[1] < b[0] <= b[1] < usual[0]
    # Bo's box is its full height there, and both keep clear by the same little gap.
    assert usual[0] - b[1] == pytest.approx(b[0] - c[1], abs=2)
    assert 0 < usual[0] - b[1] < size[1] // 50
    # One that comes later, or stands at the other side, keeps its usual place.
    titles(other("b", 4.0, 1, name="Bo"), other("c", 1.0, 2, name="Cy", align="right"))
    assert rows("b") == rows("c") == usual


def test_the_line_under_a_long_name_stays_smaller_than_the_name() -> None:
    text = _title_text(
        "Professor Alexandria Montgomery-Fitzgerald", "Host", "inter", height=1920, width=864
    ).text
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


def _lying(photo: Path, *, cut_off: bool = False) -> None:
    """Mark *photo* as lying on its side, as a phone saves a portrait."""
    lies = (0x0112, 3, 1, 6, 0)
    # FFmpeg reads no note at all when an entry points past its end.
    other = (0x010F, 2, 999, 38) if cut_off else (0x010F, 2, 1, 0)
    note = struct.pack(">2sHIHHHIHHHHIII", b"MM", 42, 8, 2, *lies, *other, 0)
    data = photo.read_bytes()
    if photo.suffix == ".png":
        chunk = b"eXIf" + note
        added = struct.pack(">I", len(note)) + chunk + struct.pack(">I", zlib.crc32(chunk))
        photo.write_bytes(data[:33] + added + data[33:])
    else:
        added = b"Exif\x00\x00" + note
        photo.write_bytes(
            data[:2] + b"\xff\xe1" + struct.pack(">H", 2 + len(added)) + added + data[2:]
        )


_LEFT_RED_RIGHT_BLUE = "color=red:s=180x200[a];color=blue:s=180x200[b];[a][b]hstack"


@needs_ffmpeg
@pytest.mark.parametrize("saved", [False, True])
@pytest.mark.parametrize(("aspect", "size"), [("16:9", (W, H)), ("9:16", (H, W))])
def test_a_phone_photo_stands_upright_in_the_picture(
    media: EpisodeProject, episode: Path, aspect: Any, size: tuple[int, int], saved: bool
) -> None:
    photo = episode.parent / "raw" / "photo.jpg"
    _ffmpeg("-f", "lavfi", "-i", _LEFT_RED_RIGHT_BLUE, "-frames:v", "1", str(photo))
    _lying(photo)
    logo = next(source for source in media.sources if source.id == "logo")
    logo.path = "raw/photo.jpg"
    if saved:  # The project knows the size on its side.
        logo.video = VideoStreamInfo(
            codec="jpeg", width=360, height=200, fps_num=1, fps_den=1, duration_sec=0.0
        )
    width, height = size
    pixels = _pixels(draw_overlay_picture(media, episode.parent, "logo", aspect), width, height)
    top, bottom = pixels[height // 5, width // 2], pixels[height * 4 // 5, width // 2]
    assert top[0] > 200 and top[2] < 60
    assert bottom[2] > 200 and bottom[0] < 60


@needs_ffmpeg
@pytest.mark.parametrize("aspect", ["16:9", "9:16", "1:1", "4:5"])
@pytest.mark.parametrize(
    "name", ["a.jpg", "lying.jpg", "cut_off.jpg", "a.png", "lying.png", "a.gif"]
)
def test_an_export_shows_any_still_for_exactly_its_own_frames(
    tmp_path: Path, name: str, aspect: Any
) -> None:
    still = tmp_path / name
    red_then_white = (
        "color=red:s=360x200:r=5:d=0.2[a];color=white:s=360x200:r=5:d=1[b];[a][b]concat"
    )
    count = "3" if name == "a.gif" else "1"  # An animated one stands still on its first picture.
    _ffmpeg("-f", "lavfi", "-i", red_then_white, "-frames:v", count, str(still))
    if not name.startswith("a."):
        _lying(still, cut_off=name.startswith("cut_off"))
    crop = OverlayCrop(aspect, 0.9, 0.1, 2.0)
    frames = _over_white(still, 0.0, (0.5, 1.2), 10, kind="still", crop=crop)
    assert len(frames) == 15
    shown = np.flatnonzero((frames[:, :, :, 2] < 60).all(axis=(1, 2)))
    assert shown.tolist() == list(range(5, 12))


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
def test_b_roll_that_starts_later_in_its_clip_shows_that_moment(
    media: EpisodeProject, episode: Path
) -> None:
    clip = next(o for o in media.timeline.program.overlays if o.id == "cutaway")
    clip.source_start = 1.2
    pixels = _pixels(draw_overlay_picture(media, episode.parent, "cutaway", "16:9"))
    assert pixels[H // 2, W // 2, 2] > 200 and pixels[H // 2, W // 2, 0] < 60


@needs_ffmpeg
@pytest.mark.parametrize(("fps", "on"), [(30, (1.0, 2.0)), (30, (3.7, 3.9)), (60, (2 / 3, 1.5))])
def test_an_overlay_covers_exactly_its_own_frames(
    tmp_path: Path, fps: int, on: tuple[float, float]
) -> None:
    clip = tmp_path / "red.mp4"
    _ffmpeg("-f", "lavfi", "-i", "color=red:s=64x36:d=2", "-c:v", "mpeg4", str(clip))
    frames = _over_white(clip, 0.0, on, fps, chunk_sec=4.0)
    covered = np.flatnonzero(frames[:, 18, 32, 2] < 100)
    assert covered.tolist() == list(range(round(on[0] * fps), round(on[1] * fps)))


@needs_ffmpeg
def test_a_see_through_clip_lets_the_show_through(media: EpisodeProject, episode: Path) -> None:
    clip = episode.parent / "raw" / "cutaway.mov"
    half = "color=c=lime:s=160x180:d=1,format=rgba,pad=320:180:0:0:black@0"
    _ffmpeg("-f", "lavfi", "-i", half, "-c:v", "qtrle", str(clip))
    media.sources[-1].path = "raw/cutaway.mov"
    drawn = _pixels(draw_overlay_picture(media, episode.parent, "cutaway", "16:9"))
    assert (drawn[540, 400, 3], drawn[540, 1500, 3]) == (255, 0)


@needs_ffmpeg
@pytest.mark.parametrize(
    ("start", "length", "shown"),
    [
        # Red, green and blue start at 0, 2 and 4 s and nothing comes in between.
        (0.5, 6.0, ["red", "red"]),
        (3.0, 6.0, ["green", "blue"]),
        # The clip runs out, or starts after its end.
        (5.5, 6.0, ["blue", "blue"]),
        (30.0, 6.0, ["blue", "blue"]),
        (4.5, None, ["blue", "blue"]),
    ],
)
def test_an_export_holds_the_frame_on_screen(
    tmp_path: Path, start: float, length: float | None, shown: list[str]
) -> None:
    colours = {"red": 0, "green": 1, "blue": 2}
    scenes = "".join(f"color={c.replace('green', 'lime')}:s=64x36:r=1/2:d=2[{c}];" for c in colours)
    clip = tmp_path / "held.mp4"
    graph = scenes + "[red][green][blue]concat=n=3"
    _ffmpeg("-f", "lavfi", "-i", graph, "-c:v", "mpeg4", "-q:v", "2", "-r", "1/2", str(clip))
    frames = _over_white(clip, start, (0.0, 1.5), 10, length=length)
    assert len(frames) == 15
    for frame, colour in zip((frames[0], frames[-1]), shown, strict=True):
        middle = frame[18, 32]
        assert middle[colours[colour]] > 200 and middle.sum() < 330


def _over_white(
    clip: Path,
    start: float,
    span: tuple[float, float],
    fps: int,
    *,
    length: float | None = None,
    chunk_sec: float = 1.5,
    kind: OverlayKind = "broll",
    crop: OverlayCrop | None = None,
) -> np.ndarray:
    """The frames of a white slice with *clip* over it for *span*, as an export makes them."""
    item = ChunkOverlayInput(
        VideoOverlay("o", kind, 0, *span, MediaOverlayContent("cutaway", start)),
        clip,
        OverlayRect(0, 0, 64, 36),
        crop=crop,
        media_length_sec=length,
    )
    count = round(chunk_sec * fps)
    chains: list[str] = [f"color=c=white:s=64x36:r={fps}:d={chunk_sec}[vbase]"]
    inputs, out = _append_overlays_and_ass(
        chains=chains,
        cur_label="vbase",
        chunk=ExportChunk(0, 0, count, count, 0.0, chunk_sec, chunk_sec, ""),
        rate=FrameRate(fps, 1),
        subtitles_ass_path=None,
        active_overlays=[item],
        input_offset=0,
    )
    raw = subprocess.run(
        [
            *("ffmpeg", "-loglevel", "error", *inputs, "-filter_complex", ";".join(chains)),
            *("-map", out, "-pix_fmt", "rgb24", "-f", "rawvideo", "-"),
        ],
        capture_output=True,
        check=True,
    ).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, 36, 64, 3)


@needs_ffmpeg
@pytest.mark.parametrize(
    ("start", "on", "length"),
    [(12.0, 0.0, 16.0), (5.0, 0.0, None), (2.0, 0.35, 16.0), (15.0, 0.0, 16.0)],
)
def test_an_export_plays_each_frame_of_a_clip_with_few_keyframes(
    tmp_path: Path, start: float, on: float, length: float | None
) -> None:
    # Frame n shows grey step n of 24, over and over, and only frame 0 is a keyframe.
    clip = tmp_path / "ramp.mp4"
    ramp = "color=black:s=64x36:r=10:d=16,format=gray,geq=lum='16+9*mod(N\\,24)'"
    _ffmpeg("-f", "lavfi", "-i", ramp, "-c:v", "mpeg4", "-q:v", "1", "-g", "600", str(clip))
    frames = _over_white(clip, start, (on, 4.0), 10, length=length, chunk_sec=4.0)
    assert len(frames) == 40
    levels = frames[:, 18, 32].mean(axis=1)
    first = int(np.ceil(on * 10))
    assert (levels[:first] > 250).all()
    steps = np.round((levels[first:] - 16) / 9)
    # The moment at each output frame, from the start of the overlay.
    moments = start + np.arange(first, 40) / 10 - on
    wanted = np.minimum(np.floor(moments * 10 + 0.02), 159)
    assert steps.tolist() == (wanted % 24).tolist()


@needs_ffmpeg
def test_a_paused_clip_shows_the_frame_an_export_shows(tmp_path: Path) -> None:
    count = 28
    clip = tmp_path / "greys.mp4"
    greys = b"".join(bytes([16 + 8 * n]) * (64 * 36) for n in range(count))
    raw = ("-f", "rawvideo", "-pix_fmt", "gray", "-s", "64x36", "-r", "30000/1001", "-i", "-")
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", *raw, "-c:v", "mpeg4", "-q:v", "2", str(clip)],
        input=greys,
        check=True,
    )
    exported = _over_white(clip, 0.0, (0.0, 0.9), 30, chunk_sec=0.9)
    for frame in range(1, len(exported)):
        # The clip's own frame starts a little after the export's.
        picture = draw_picture(
            lambda ffmpeg, out, at=frame / 30: build_clip_picture_args(  # type: ignore[misc]
                clip, out, at, crop=None, width=64, height=36, ffmpeg_bin=ffmpeg
            )
        )
        shown = _pixels(picture, 64, 36)[18, 32, :3].mean()
        assert abs(shown - exported[frame][18, 32].mean()) < 4, frame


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


def test_a_4_5_picture_borrows_the_crop_made_for_upright_ones(episode: Path) -> None:
    project = load_project(episode)
    file = episode.parent / "raw" / "cutaway.mp4"
    file.parent.mkdir(exist_ok=True)
    file.write_bytes(b"video")
    boxes = {name: FrameBox(aspect=name, cx=0.8, cy=0.4, zoom=1.5) for name in ("9:16",)}
    title, _logo, cutaway = project.timeline.program.overlays
    title.framing = cutaway.framing = boxes
    canvas = (1080, 1350, "4:5")
    shown = resolve_overlay_media(project, episode.parent, cutaway, canvas, (2.0, 5.0))
    assert shown.overlay_input.crop == OverlayCrop("4:5", 0.8, 0.4, 1.5)
    [name] = lower_thirds_on_canvas(project, canvas)
    title.framing = None
    [usual] = lower_thirds_on_canvas(project, canvas)
    assert name.pos_x is not None and usual.pos_x is None
