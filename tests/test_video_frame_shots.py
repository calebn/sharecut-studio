"""Auto-frame of every shot by itself, saved in one step (#6037)."""

from __future__ import annotations

import json
import subprocess
import wave
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import numpy as np
import pytest
from fastapi import FastAPI
from tests.test_video_ingest_routes import _make_client
from typer.testing import CliRunner

from actors import HOST_AGENT
from podcast_mcp.cli.main import app
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.video_encoder_tier import probe_video_encoder_tier
from podcast_mcp.gui.routes.deps import ERROR_CODE_HEADER
from podcast_mcp.mcp.tools.video import video_picture_tool
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    Clip,
    EpisodeProject,
    FrameBox,
    Shot,
    SourceRecording,
    Track,
    VideoStreamInfo,
    load_project,
    save_project,
)
from podcast_mcp.models.actor import acting_as
from podcast_mcp.models.timeline import MediaAsset
from podcast_mcp.models.video import MediaStorage, RemoteCopy
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.held import HeldForHost
from podcast_mcp.services.document_sync.host_submit import submit_host_command_result
from podcast_mcp.services.jobs import JobManager
from podcast_mcp.services.media import (
    FaceDetection,
    FaceLandmarks,
    Point2D,
    _shot_frames,
    frame_all_shots,
    video_frame_shots,
)
from podcast_mcp.services.media import video_render as svc
from podcast_mcp.util import process
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.model_missing import ModelMissing
from podcast_mcp.util.progress import CancelledProgress, RecordingProgress, bind_progress

W, H = 640, 360
#: From when, and where across the picture the face is.
Places = list[tuple[float, float]]
SEC = 40.0
ANN: Places = [(0.0, 0.3), (12.0, 0.31), (20.0, 0.7), (28.0, 0.71), (36.0, 0.3)]
BOB: Places = [(0.0, 0.5)]


@pytest.fixture(scope="module")
def engine() -> FFmpegEngine:
    try:
        found = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")
    if probe_video_encoder_tier(found).tier == "none":
        pytest.skip("No compatible H.264 encoder available in this environment")
    return found


def _film(ffmpeg: str, path: Path, places: Places, gop: int, seconds: float = SEC) -> None:
    """A gray picture with a magenta face that moves at once from place to place."""
    ends = [at for at, _ in places[1:]] + [seconds + 1]
    faces = ",".join(
        f"drawbox=x={round(x * W) - 20}:y=100:w=40:h=60:c=magenta:t=fill"
        f":enable='gte(t,{at - 0.01})*lt(t,{end - 0.01})'"
        for (at, x), end in zip(places, ends, strict=True)
    )
    canvas = f"color=gray:s={W}x{H}:r=10:d={seconds},{faces}"
    codec = ["-c:v", "mpeg4", "-q:v", "3", "-g", str(gop), "-sc_threshold", "1000000000"]
    argv = [ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", canvas, *codec]
    subprocess.run([*argv, "-pix_fmt", "yuv420p", str(path)], check=True, timeout=60)


def _face_at(x: float, y: float, size: float = 0.06) -> FaceDetection:
    eye = Point2D(x, y)
    marks = FaceLandmarks(eye, eye, eye, eye, eye)
    return FaceDetection(x - size / 2, y - size / 2, size, size, 0.95, marks)


def _find_magenta(picture: np.ndarray) -> tuple[FaceDetection, ...]:
    blue, green, red = (picture[:, :, n].astype(int) for n in range(3))
    ys, xs = np.nonzero((blue - green > 90) & (red - green > 90))
    if xs.size < 20:
        return ()
    return (_face_at(xs.mean() / picture.shape[1], ys.mean() / picture.shape[0]),)


def _shots(*ends_and_cams: tuple[float, str]) -> list[Shot]:
    out, start = [], 0.0
    for n, (end, cam) in enumerate(ends_and_cams, 1):
        out.append(Shot(id=f"s{n}", start=start, end=end, cam=cam))
        start = end
    return out


#: Ann sits left (s1, s3), then right (s4, s5), then left again; Bob is in the middle.
TALK = [(6.0, "a"), (12.0, "b"), (20.0, "a"), (28.0, "a"), (32.0, "a"), (36.0, "b"), (SEC, "a")]


def _show(root: Path, shots: list[Shot], seconds: float = SEC) -> Path:
    (root / "raw").mkdir(parents=True)
    with wave.open(str(root / "raw" / "lead.wav"), "wb") as lead:
        lead.setparams((1, 2, 8000, 0, "NONE", ""))
        lead.writeframes(b"\x00\x08\x00\xf8" * round(4000 * seconds))
    project = EpisodeProject.create("Talk", str(root))
    project.sources = [SourceRecording(id="lead", path="raw/lead.wav", duration_sec=seconds)]
    for cam, name in (("a", "Ann"), ("b", "Bob")):
        video = VideoStreamInfo(
            codec="mpeg4", width=W, height=H, fps_num=10, fps_den=1, duration_sec=seconds
        )
        project.sources.append(
            SourceRecording(id=cam, path=f"raw/{cam}.mp4", duration_sec=seconds, video=video)
        )
        sync = CameraSync(
            id=f"sync-{cam}", lead_source_id="lead", offset_sec=0.0, method="manual", confidence=9.0
        )
        media = CameraMedia(id=f"m-{cam}", source_id=cam, sync=[sync])
        project.timeline.cameras.append(
            Camera(id=cam, label=name, follows_track_id="host", media=[media])
        )
    sound = MediaAsset(path="raw/lead.wav", duration_sec=seconds)
    project.timeline.tracks = [Track(id="host", label="Host", media=sound)]
    project.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_id="lead",
            source_start=0.0,
            source_end=seconds,
            timeline_start=0.0,
        )
    ]
    project.timeline.duration_sec = seconds
    project.timeline.program.shots = shots
    return save_project(project)


@pytest.fixture
def talk(tmp_path: Path, engine: FFmpegEngine) -> Path:
    path = _show(tmp_path / "ep", _shots(*TALK))
    for cam, places in (("a", ANN), ("b", BOB)):
        _film(engine.ffmpeg, path.parent / "raw" / f"{cam}.mp4", places, gop=10)
    return path


def _run(
    path: Path, *, before_saving: Callable[[], object] = lambda: None, **given: Any
) -> video_frame_shots.AllShotsFramed:
    def submit(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        before_saving()
        return submit_host_command_result(path, "AutoFrameShots", payload)

    detect = given.pop("face_detector", _find_magenta)
    return frame_all_shots(ProjectWorkspace.open(path), submit, face_detector=detect, **given)


def _send(path: Path, command: Any, **payload: Any) -> dict[str, Any]:
    return dict(submit_host_command_result(path, command, payload))


def _cut(path: Path, start: float, end: float) -> None:
    cut = {"start": start, "end": end, "mode": "ripple", "override_audio_checks": True}
    assert not _send(path, "CutRange", **cut, use_inaudible_opt=False).get("unchanged")


def _crops(path: Path, aspect: Any = "9:16") -> dict[str, float | None]:
    """Where across the picture each camera's and each shot's own crop is."""
    timeline = load_project(path).timeline
    boxes = {row.id: (row.framing or {}).get(aspect) for row in timeline.cameras}
    boxes |= {shot.id: (shot.framing or {}).get(aspect) for shot in timeline.program.shots}
    return {name: box and round(box.cx, 2) for name, box in boxes.items()}


def _picture(path: Path) -> tuple[str, list[str]]:
    timeline = load_project(path).timeline
    return timeline.program.model_dump_json(), [c.model_dump_json() for c in timeline.cameras]


def _near(found: dict[str, float | None], wanted: dict[str, float | None]) -> None:
    assert found.keys() == wanted.keys()
    for name, x in wanted.items():
        assert found[name] == (None if x is None else pytest.approx(x, abs=0.02)), (name, found)


# With keyframes a second apart, with one at the start of the file only, and with nothing else.
@pytest.mark.parametrize("gop", [10, 600, 1])
def test_every_shot_gets_a_crop_around_its_own_face_in_one_undo_step(
    tmp_path: Path, engine: FFmpegEngine, gop: int
) -> None:
    path = _show(tmp_path / "ep", _shots(*TALK))
    for cam, places in (("a", ANN), ("b", BOB)):
        _film(engine.ffmpeg, path.parent / "raw" / f"{cam}.mp4", places, gop=gop)
    before, steps = _picture(path), len(load_project(path).history.entries)

    done = _run(path)

    # Ann is on the left in most of her shots, so her camera looks there, and only the shots where
    # she sits on the right have a crop of their own: the same one, though she moved a little.
    left = {"s1": None, "s3": None, "s7": None}
    _near(
        _crops(path), {"a": 0.31, "b": None, "s2": None, "s6": None, "s4": 0.7, "s5": 0.7, **left}
    )
    assert done.to_dict()["summary"] == "Framed all 7 shots in 9:16."
    project = load_project(path)
    assert {shot.source for shot in project.timeline.program.shots} == {"auto"}
    assert project.history.entries[-1].label == "after auto-frame shots"
    after = _picture(path)

    again = _run(path)
    assert (again.changed, _picture(path)) == (False, after)
    assert again.summary == "Nothing to change: all 7 shots are framed in 9:16 already."
    _send(path, "UndoHistory", expected_head_id=load_project(path).history.head_id())
    assert _picture(path) == before
    assert len(project.history.entries) - steps <= 2  # the step, and where it began


def test_a_camera_looks_at_one_of_two_seats_and_not_between_them(
    tmp_path: Path, engine: FFmpegEngine
) -> None:
    path = _show(tmp_path / "ep", _shots((10.0, "a"), (20.0, "b"), (30.0, "a"), (SEC, "b")))
    for cam, places in (("a", ANN), ("b", BOB)):
        _film(engine.ffmpeg, path.parent / "raw" / f"{cam}.mp4", places, gop=10)
    _run(path)
    _near(_crops(path), {"a": 0.3, "b": None, "s1": None, "s2": None, "s3": 0.7, "s4": None})


def test_only_one_camera_and_another_shape(talk: Path) -> None:
    assert _run(talk, camera_id="b", aspect="1:1").shots == 2
    assert set(_crops(talk, "1:1").values()) == {None}
    done = _run(talk, camera_id="a", aspect="1:1")
    assert (done.shots, done.framed, done.changed) == (5, 5, True)
    assert _crops(talk)["a"] is None and _crops(talk, "1:1")["s4"] == pytest.approx(0.7, abs=0.02)


def test_a_crop_someone_set_stays_and_the_result_says_so(talk: Path) -> None:
    by_hand = {"aspect": "9:16", "cx": 0.2, "zoom": 2.0}
    _send(talk, "SetShotFraming", shot_id="s4", framing=by_hand)
    _send(talk, "SetShotFraming", shot_id="s2", framing={"aspect": "9:16", "whole": True})
    _send(talk, "PinShot", cam="b", start=32.0, end=36.0)
    done = _run(talk)
    assert _crops(talk)["s4"] == 0.2
    assert (done.pinned, done.whole, done.framed) == (1, 1, 5)
    assert done.summary == (
        "Framed 5 of 7 shots in 9:16. 1 shot is pinned and keeps its crop. "
        "1 shot shows all of the picture."
    )


def test_a_camera_that_has_a_crop_keeps_it_and_its_zoom_goes_to_its_shots(talk: Path) -> None:
    _send(
        talk, "SetCameraFraming", camera_id="a", framing={"aspect": "9:16", "cx": 0.7, "zoom": 1.5}
    )
    _run(talk)
    project = load_project(talk)
    (own, _) = project.timeline.cameras
    assert own.framing == {"9:16": FrameBox(aspect="9:16", cx=0.7, zoom=1.5)}
    crops = {s.id: (s.framing or {}).get("9:16") for s in project.timeline.program.shots}
    assert crops["s1"] is not None and crops["s1"].zoom == 1.5
    assert crops["s1"].cx == pytest.approx(0.3, abs=0.02)
    # The eyes are a third of the way down the crop, which with this zoom can move up and down.
    assert crops["s1"].cy < 0.5


def test_what_changed_while_it_looked_stays(talk: Path) -> None:
    def edit() -> None:
        _send(talk, "SetShotFraming", shot_id="s4", framing={"aspect": "9:16", "cx": 0.5})
        _send(talk, "SetShotAngle", shot_id="s5", cam="b")
        _cut(talk, 0.0, 12.0)

    done = _run(talk, before_saving=edit)
    crops = _crops(talk)
    assert (crops["a"], crops["s4"]) == (pytest.approx(0.31, abs=0.02), 0.5)
    assert "s1" not in crops
    assert crops["s5"] is None
    # s1 and s2 were cut out meanwhile, so the show has 5 shots by now.
    assert (done.newer, done.changed) == (2, True)
    assert done.summary == (
        "Framed 3 of 5 shots in 9:16. 2 shots changed meanwhile, so they stay as they are."
    )


def test_a_shot_made_while_it_looked_counts_as_changed(talk: Path) -> None:
    def edit() -> None:
        _send(talk, "PinShot", cam="b", start=1.0, end=4.0)
        _send(talk, "SetShotFraming", shot_id="s2", framing={"aspect": "9:16", "whole": True})

    done = _run(talk, before_saving=edit)
    # The pin splits s1 in two around itself. The two new shots were not looked at.
    assert (done.shots, done.framed, done.newer, done.whole) == (9, 6, 2, 1)


def test_a_camera_crop_set_while_it_looked_wins_for_the_shots_that_show_it(talk: Path) -> None:
    newer = {"aspect": "9:16", "cx": 0.45, "zoom": 1.2}
    done = _run(
        talk, before_saving=lambda: _send(talk, "SetCameraFraming", camera_id="a", framing=newer)
    )
    assert _crops(talk)["a"] == 0.45
    assert {_crops(talk)[shot] for shot in ("s4", "s5")} == {None}
    # Ann's other three shots show the crop that her camera has by now.
    assert (done.newer, done.framed, done.changed) == (5, 2, False)


def test_a_shot_without_a_clear_face_uses_the_crop_of_its_camera(talk: Path) -> None:
    def shy(picture: np.ndarray) -> tuple[FaceDetection, ...]:
        found = _find_magenta(picture)
        return tuple(face for face in found if face.landmarks.eye_center_x < 0.6)

    _run(talk)
    assert _crops(talk)["s4"] is not None
    done = _run(talk, face_detector=shy)
    assert _crops(talk)["s4"] is None
    assert done.summary == (
        "Framed 5 of 7 shots in 9:16. 2 shots show no clear face, so they use their camera's crop."
    )
    nobody = _run(talk, face_detector=lambda _picture: ())
    assert (nobody.framed, nobody.changed) == (0, False)
    assert nobody.summary.startswith("Framed no shot in 9:16. 7 shots show no clear face")


def test_two_people_who_do_not_both_fit_are_counted(talk: Path) -> None:
    pair = (_face_at(0.2, 0.4, 0.1), _face_at(0.8, 0.4, 0.09))
    done = _run(talk, camera_id="a", face_detector=lambda _picture: pair)
    assert done.one_of_two == done.framed == 5
    assert "5 shots show one of two people who don't both fit." in done.summary


@pytest.mark.parametrize("how", ["gone", "broken"])
def test_a_file_that_cannot_be_read_leaves_its_shots_and_names_the_camera(
    talk: Path, how: str
) -> None:
    file = talk.parent / "raw" / "b.mp4"
    if how == "gone":
        file.unlink()
    else:
        file.write_bytes(b"not a video")
    done = _run(talk)
    assert (done.unreadable, done.unreadable_cameras, done.framed) == (2, ("Bob",), 5)
    assert done.summary.endswith(
        "The video of Bob can't be read for 2 shots, so they use their camera's crop."
    )
    assert _crops(talk)["s4"] is not None


def test_a_shot_after_the_real_end_of_its_file_uses_the_crop_of_its_camera(
    talk: Path, engine: FFmpegEngine
) -> None:
    _film(engine.ffmpeg, talk.parent / "raw" / "b.mp4", [(0.0, 0.3)], gop=10, seconds=20.0)
    done = _run(talk)
    assert (_crops(talk)["b"], _crops(talk)["s6"]) == (pytest.approx(0.3, abs=0.02), None)
    assert done.summary == (
        "Framed 6 of 7 shots in 9:16. "
        "The video of Bob can't be read for 1 shot, so it uses its camera's crop."
    )


def test_a_shot_that_can_no_longer_be_read_keeps_the_crop_it_has(talk: Path) -> None:
    _run(talk)
    before = _picture(talk)
    (talk.parent / "raw" / "a.mp4").unlink()
    done = _run(talk)
    assert (_picture(talk), done.changed) == (before, False)
    assert (done.unreadable, done.unreadable_own) == (5, 2)
    assert done.summary.endswith(
        "The video of Ann can't be read for 5 shots, "
        "so they keep the crop they have or use their camera's."
    )


@pytest.mark.parametrize(
    ("shots", "shows"),
    [
        (1, "for 1 shot, so it keeps the crop it has."),
        (3, "for 3 shots, so they keep the crops they have."),
    ],
)
def test_the_words_for_shots_that_all_keep_a_crop(shots: int, shows: str) -> None:
    done = video_frame_shots.AllShotsFramed(
        changed=False,
        aspect="9:16",
        shots=shots + 1,
        framed=1,
        unreadable=shots,
        unreadable_own=shots,
        unreadable_cameras=("Ann", "Bob"),
    )
    assert done.summary.endswith(f"The video of Ann and Bob can't be read {shows}")


def test_an_original_that_is_only_in_the_bucket_is_refused_before_it_looks(talk: Path) -> None:
    project = load_project(talk)
    source = project.source_by_id("b")
    assert source is not None
    remote = RemoteCopy(
        profile="p", key="k", sha256="a" * 64, size_bytes=1, verified_at="2026-12-01", released=True
    )
    source.storage = MediaStorage(mode="copy", sha256="a" * 64, size_bytes=1, remote=remote)
    save_project(project)
    (talk.parent / "raw" / "b.mp4").unlink()
    with pytest.raises(CodedValueError) as refused:
        _run(talk, face_detector=lambda _picture: pytest.fail("it looked"))
    assert refused.value.code == "source_released"


@pytest.mark.parametrize("asked", [0, 1, 4])
def test_a_cancel_changes_nothing(talk: Path, asked: int) -> None:
    before = _picture(talk)
    left = iter([False] * asked)
    with pytest.raises(CancelledProgress):
        _run(talk, cancel_check=lambda: next(left, True))
    assert _picture(talk) == before


def _count_reads(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    started: list[Any] = []
    run = process.run
    monkeypatch.setattr(
        _shot_frames.process, "run", lambda argv, **how: (started.append(argv), run(argv, **how))[1]
    )
    return started


def test_neighbouring_shots_are_read_together(
    tmp_path: Path, engine: FFmpegEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    ends = [(end / 2, "ab"[end % 2]) for end in range(5, 81, 5)]
    path = _show(tmp_path / "ep", _shots(*ends))
    for cam, places in (("a", ANN), ("b", BOB)):
        _film(engine.ffmpeg, path.parent / "raw" / f"{cam}.mp4", places, gop=10)
    started = _count_reads(monkeypatch)
    recorded = RecordingProgress()
    with bind_progress(recorded):
        assert _run(path).framed == len(ends) == 16
    assert len(started) == 2  # one for each file
    task = [event for event in recorded.events if event.task_id == "video_frame"]
    assert (task[0].total, max(event.current or 0 for event in task)) == (16, 16)


def test_a_file_with_only_keyframes_is_read_shot_by_shot(
    tmp_path: Path, engine: FFmpegEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A shared read of the first minute would stop at 17 s, a little into the second shot.
    shots = _shots((14.0, "a"), (36.0, "a"), (58.0, "a"), (80.0, "a"), (100.0, "a"))
    path = _show(tmp_path / "ep", shots, 100.0)
    places = [(0.0, 0.3), (18.0, 0.7), (36.0, 0.3)]
    _film(engine.ffmpeg, path.parent / "raw" / "a.mp4", places, gop=1, seconds=100.0)
    monkeypatch.setattr(_shot_frames, "spare_core_workers", lambda *_, **__: 1)
    started = _count_reads(monkeypatch)
    _run(path)
    assert _crops(path)["s2"] == pytest.approx(0.7, abs=0.02)
    # The first of the two stretches shows what kind of file it is, and the second is spared.
    assert sum("-skip_frame" in argv for argv in started) == 1


def test_a_second_run_finds_the_same_place_without_the_pinned_shots(
    tmp_path: Path, engine: FFmpegEngine
) -> None:
    seats = [0.3, 0.3, 0.32, 0.5, 0.7, 0.7, 0.7]
    path = _show(tmp_path / "ep", _shots(*[(5.0 * n + 5.0, "a") for n in range(len(seats))]))
    places = [(5.0 * n, x) for n, x in enumerate(seats)]
    _film(engine.ffmpeg, path.parent / "raw" / "a.mp4", places, gop=10)
    for shot in ("s1", "s2"):
        _send(path, "SetShotAngle", shot_id=shot, cam="a", also=["b"])
    _run(path)
    crops = _crops(path)
    assert (crops["a"], crops["s3"]) == (pytest.approx(0.7, abs=0.02), crops["s2"])
    after = _picture(path)
    again = _run(path)
    assert (again.changed, _picture(path)) == (False, after)
    assert again.summary == (
        "Nothing to change: 5 of 7 shots are framed in 9:16 already. "
        "2 shots are pinned and keep their crops."
    )


@pytest.mark.parametrize(
    "pin",
    [
        {"start": 20.0, "end": 28.0},
        {"start": 24.0},  # from the playhead to the next cut
        {"start": 22.0, "end": 26.0},  # a live switch
        {"start": 15.0, "end": 27.0},  # over two shots: the one that showed longest
    ],
)
def test_a_pin_of_the_camera_that_shows_keeps_its_crop(talk: Path, pin: dict[str, float]) -> None:
    _run(talk)
    before = {s.id: s.framing for s in load_project(talk).timeline.program.shots}
    pinned = _send(talk, "PinShot", cam="a", **pin)["shot_id"]
    shots = {s.id: s for s in load_project(talk).timeline.program.shots}
    assert before["s4"] is not None
    assert (shots[pinned].source, shots[pinned].framing) == ("pinned", before["s4"])
    # It counts as framed by hand from then on.
    assert _run(talk).pinned == 1


def test_a_pin_never_takes_the_crop_of_another_camera(talk: Path) -> None:
    _run(talk)
    pinned = _send(talk, "PinShot", cam="b", start=20.0, end=28.0)["shot_id"]
    assert _crops(talk)[pinned] is None


def test_an_unpinned_shot_can_get_another_crop(talk: Path) -> None:
    _send(talk, "SetShotFraming", shot_id="s4", framing={"aspect": "9:16", "cx": 0.2})
    _run(talk)
    assert _crops(talk)["s4"] == 0.2
    _send(talk, "UnpinShots", shot_ids=["s4"])
    assert _run(talk).framed == 7
    assert _crops(talk)["s4"] == pytest.approx(0.7, abs=0.02)


def test_a_cut_shot_and_a_grid(talk: Path) -> None:
    _send(talk, "SetShotAngle", shot_id="s4", cam="a", also=["b"])
    _cut(talk, 22.0, 23.0)
    _run(talk)
    # The crop is for the first camera of the grid; Bob's tile uses his camera's.
    assert _crops(talk)["s4"] == pytest.approx(0.7, abs=0.02)


def test_an_export_shows_the_face_in_the_middle_of_every_shot(
    talk: Path, engine: FFmpegEngine
) -> None:
    assert _run(talk).framed == 7
    ws = ProjectWorkspace.open(talk)
    out = talk.parent / "export" / "upright.mp4"
    options = svc.VideoRenderOptions(
        preset_id="social_vertical", output_path=out, require_master_audio=False
    )
    svc.render_project_video(ws, options=options, ffmpeg_bin=engine.ffmpeg)
    for shot in ws.project.timeline.program.shots:
        at = (shot.start + shot.end) / 2
        argv = [engine.ffmpeg, "-v", "error", "-ss", f"{at}", "-i", str(out), "-frames:v", "1"]
        raw = subprocess.check_output([*argv, "-f", "rawvideo", "-pix_fmt", "bgr24", "-"])
        (face,) = _find_magenta(np.frombuffer(raw, np.uint8).reshape(1920, 1080, 3))
        assert face.landmarks.eye_center_x == pytest.approx(0.5, abs=0.12), shot.id


def test_a_shot_that_the_automatic_cameras_cut_again_takes_over_the_crop(talk: Path) -> None:
    from podcast_mcp.edits.program_direct import write_plan
    from podcast_mcp.engines.video_director_types import DirectorShot

    _run(talk)
    project = load_project(talk)
    crop = next(s.framing for s in project.timeline.program.shots if s.id == "s4")
    plan = [
        DirectorShot("k:s1", 0.0, 6.0, "camera", "a"),
        DirectorShot("n1", 6.0, 20.0, "camera", "b"),
        DirectorShot("n2", 20.0, 25.0, "camera", "b"),
        DirectorShot("n3", 25.0, SEC, "camera", "a"),
    ]
    write_plan(project, plan, {f"k:s{n}" for n in range(1, 8)})
    made = [(s.cam, s.framing) for s in project.timeline.program.shots]
    assert made == [("a", None), ("b", None), ("b", None), ("a", crop)]


@pytest.fixture
def finder(monkeypatch: pytest.MonkeyPatch) -> None:
    """The face finder is on this computer, and finds magenta."""
    monkeypatch.setattr(video_frame_shots, "require_model", lambda _asset: None)
    monkeypatch.setattr(video_frame_shots, "yunet_path", lambda: Path("yunet"))
    monkeypatch.setattr(
        video_frame_shots, "YuNetSession", lambda _path: SimpleNamespace(detect_bgr=_find_magenta)
    )


def _cli(path: Path, *args: str) -> Any:
    argv = ["video", "framing", "auto", "--project", str(path), "--all-shots", *args]
    return CliRunner().invoke(app, argv)


@pytest.mark.usefixtures("finder")
def test_the_command_line_and_the_assistant_say_the_same(
    talk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for marker in ("CLAUDECODE", "PODCAST_ACTOR"):
        monkeypatch.delenv(marker, raising=False)
    monkeypatch.setenv("PODCAST_ACTOR", "host")
    said = _cli(talk, "--camera", "a")
    assert said.stdout == "Framed all 5 shots in 9:16.\n", said.output
    reply = json.loads(_cli(talk, "--json").stdout)
    assert (reply["shots"], reply["changed"]) == (7, False)
    with acting_as(HOST_AGENT):
        assert json.loads(video_picture_tool(str(talk), "auto_frame_all")) == reply
        with pytest.raises(HeldForHost, match="Frame 2 shots around the faces at 1:1"):
            video_picture_tool(str(talk), "auto_frame_all", aspect="1:1")
        with pytest.raises(CodedValueError, match="auto_frame_all takes camera_id or nothing"):
            video_picture_tool(str(talk), "auto_frame_all", shot_id="s1")
    assert set(_crops(talk, "1:1").values()) == {None}
    (held,) = [e for e in load_project(talk).edit_decisions if e.command_proposal is not None]
    _send(talk, "ApproveEdits", ids=[held.id])
    # Ann's camera lends the center of its upright crop to the square one, so only two need theirs.
    assert _crops(talk, "1:1")["s4"] == pytest.approx(0.7, abs=0.02)
    assert _crops(talk, "1:1")["a"] is None
    assert _cli(talk, "--shot", "s1").exit_code == 2


def test_nothing_starts_without_the_face_finder_or_for_a_wrong_target(
    talk: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(tmp_path / "cache"))
    monkeypatch.delenv("PODCAST_MCP_YUNET_MODEL", raising=False)
    submit = partial(submit_host_command_result, talk, "AutoFrameShots")
    with pytest.raises(ModelMissing):
        frame_all_shots(ProjectWorkspace.open(talk), submit)
    client, _ = _make_client(served_project=talk)
    run = "/api/video/shots/auto-frame/run"
    needed = client.post(run, json={})
    assert (needed.status_code, needed.headers[ERROR_CODE_HEADER]) == (409, "model_needed")
    unknown = client.post(run, json={"camera_id": "z"})
    assert (unknown.status_code, unknown.headers[ERROR_CODE_HEADER]) == (400, "camera_not_found")
    assert client.post(run, json={"aspect": "4:5"}).status_code == 422
    assert cast(FastAPI, client.app).state.jobs.get_job() is None


@pytest.mark.usefixtures("finder")
def test_the_app_runs_it_as_a_job_one_at_a_time(
    talk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    client, _ = _make_client(served_project=talk)
    jobs: JobManager = cast(FastAPI, client.app).state.jobs
    run = "/api/video/shots/auto-frame/run"
    started = client.post(run, json={"aspect": "9:16"})
    busy = client.post(run, json={})
    assert started.status_code == 200 and started.json()["job"]["kind"] == "video_frame"
    assert busy.status_code == 409 and "auto-frame of all shots" in busy.json()["detail"]
    job = jobs.get_job(started.json()["job_id"])
    assert job is not None
    done = jobs.wait(job, timeout=60).snapshot()
    assert (done["status"], done["current"], done["total"]) == ("ok", 7, 7)
    assert done["result"] is not None
    assert done["result"]["summary"] == "Framed all 7 shots in 9:16."
    assert _crops(talk)["s4"] == pytest.approx(0.7, abs=0.02)

    _send(talk, "UndoHistory", expected_head_id=load_project(talk).history.head_id())
    before = _picture(talk)

    def cancelled_meanwhile(*_: Any, check: Callable[[], None], **__: Any) -> None:
        (running,) = jobs.slot_jobs()
        jobs.cancel(running.id)
        check()

    monkeypatch.setattr(video_frame_shots, "look_at_shots", cancelled_meanwhile)
    job = jobs.get_job(client.post(run, json={}).json()["job_id"])
    assert job is not None
    ended = jobs.wait(job, timeout=60).snapshot()
    assert ended["status"] == "cancelled"
    assert ended["message"] == "Auto-frame cancelled. No crop was changed."
    assert _picture(talk) == before


def test_no_shots_are_no_error(tmp_path: Path) -> None:
    done = _run(_show(tmp_path / "ep", []))
    assert (done.changed, done.summary) == (False, "There are no shots to frame.")
