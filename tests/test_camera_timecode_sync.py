"""A camera without sound gets a place proposed by its timecode, for a person to take (#6033)."""

from __future__ import annotations

import json
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Any

import click
import numpy as np
import pytest
from tests.test_camera_cli import _cli
from tests.test_camera_sound_sync import FFMPEG, NOTHING_ELSE, _file_second_at, _import, _wav
from tests.test_camera_sound_sync import ws as ws  # the fixture
from tests.test_video_ingest_routes import _make_client
from tests.test_video_sound_sync import RATE, heard, lead_part
from tests.test_video_timecode import NOON, NTSC, label
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.engines.camera_frame import camera_syncs
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import Clip, SourceRecording, Track
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import program_view
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.media import (
    CameraFileRow,
    import_camera,
    list_cameras,
    place_camera,
    remove_camera,
    sync_cameras_from_sound,
    use_timecode_place,
)


def _clip(
    folder: Path,
    name: str,
    start: float | None,
    *,
    zero: float = NOON,
    fps: Fraction = Fraction(25),
    drop: bool = False,
    seconds: float = 20.0,
    sound: bool = False,
    counts: Fraction | None = None,
    timecode: str | None = None,
) -> Path:
    """A camera file that begins *start* seconds into the recording, at a clock of *zero* there."""
    counts = counts or fps
    code = timecode or label((zero + (start or 0.0)) % 86400.0, counts, drop=drop)
    path = folder / f"{name}.mov"
    color = ["-f", "lavfi", "-i", f"color=gray:s=64x48:r={fps}:d={seconds}"]
    argv = [FFMPEG, "-v", "error", "-y", *color]
    maps = ["-map", "0:v"]
    if sound:
        assert start is not None
        wav = _wav(path.with_suffix(".wav"), heard(lead_part(start, start + seconds)))
        argv += ["-i", str(wav)]
        maps += ["-map", "1:a", "-c:a", "pcm_s16le"]
    if counts != fps:  # its timecode track comes from a file of that rate
        slow = folder / f"{name}-timecode.mov"
        source = f"color=gray:s=64x48:r={counts}:d=1"
        made = ["-f", "lavfi", "-i", source, "-c:v", "mpeg4", "-timecode", code, str(slow)]
        subprocess.run([FFMPEG, "-v", "error", "-y", *made], check=True)
        argv += ["-i", str(slow)]
        maps += ["-map", f"{1 + sound}:d", "-c:d", "copy"]
    else:
        maps += ["-timecode", code]
    subprocess.run([*argv, *maps, "-c:v", "prores_ks", str(path)], check=True)
    return path


def _in_place(ws: ProjectWorkspace, path: Path, name: str, start: float) -> str:
    camera = _import(ws, path, name)
    place_camera(ProjectWorkspace.open(ws.path), camera_id=camera, offset_sec=start)
    return camera


def _two_cameras(ws: ProjectWorkspace, folder: Path, zero: float = NOON) -> None:
    for name, start in (("Ann", 10.0), ("Bob", 31.0)):
        _in_place(ws, _clip(folder, name, start, zero=zero), name, start)


def _refused(ws: ProjectWorkspace, *args: str) -> str:
    done = CliRunner().invoke(app, ["video", "camera", *args, "--project", str(ws.path)])
    assert done.exit_code != 0, done.output
    return " ".join(click.unstyle(done.output).replace("│", " ").split())


def _row(ws: ProjectWorkspace, camera_id: str, file: int = 0) -> CameraFileRow:
    project = ProjectWorkspace.open(ws.path).project
    cameras = list_cameras(project, ws.path.parent)
    return next(row for row in cameras if row.camera_id == camera_id).files[file]


def _use(ws: ProjectWorkspace, camera_id: str, seen: CameraFileRow | None = None) -> None:
    seen = seen or _row(ws, camera_id)
    assert seen.lead_source_id is not None and seen.starts_at_sec is not None
    use_timecode_place(
        ProjectWorkspace.open(ws.path),
        camera_id=camera_id,
        media_id=seen.media_id,
        lead_source_id=seen.lead_source_id,
        starts_at_sec=seen.starts_at_sec,
    )


def _undo(ws: ProjectWorkspace) -> None:
    now = ProjectWorkspace.open(ws.path)
    with write_grant(WriteGrantKind.DISPATCHER):
        now.undo()


def _steps(ws: ProjectWorkspace) -> int:
    return len(ProjectWorkspace.open(ws.path).project.history.entries)


def _data(ws: ProjectWorkspace) -> dict[str, Any]:
    return ProjectWorkspace.open(ws.path).project.model_dump()


def test_a_silent_camera_waits_for_a_person_and_lands_beside_two_that_have_sound(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    """One Sync finds all of them, and the show uses the silent one only after a press."""
    for name, start in {"Ann": 12.3, "Bob": 40.7}.items():
        _import(ws, _clip(tmp_path, name, start, seconds=50.0, sound=True), name)
    silent = _import(ws, _clip(tmp_path, "Wide", 63.26), "Wide")
    done = sync_cameras_from_sound(ws.path)
    assert done.to_dict() == {**NOTHING_ELSE, "synced": ["Ann", "Bob"], "proposed": ["Wide"]}
    project = ProjectWorkspace.open(ws.path).project
    assert silent not in SessionTimeline(project).eligible_cameras(70.0)
    seen = _row(ws, silent)
    assert (seen.synced, seen.proposed, seen.sync_method) == (False, True, "timecode")
    assert seen.starts_at_sec == pytest.approx(63.26, abs=0.045)

    _use(ws, silent)
    row = _row(ws, silent)
    assert (row.synced, row.proposed, row.sync_method) == (True, False, "timecode")
    assert _file_second_at(ws, silent, 70.0) == pytest.approx(70.0 - 63.26, abs=0.045)
    # What a person took stays, whatever is listened to again.
    assert sync_cameras_from_sound(ws.path, camera_id=silent, remeasure=True).proposed == ()
    assert _row(ws, silent) == row

    _undo(ws)
    assert _row(ws, silent) == seen
    _undo(ws)
    project = ProjectWorkspace.open(ws.path).project
    assert all(not camera_syncs(project, c) for c in project.timeline.cameras)
    assert not _row(ws, silent).proposed


@pytest.mark.parametrize(
    ("fps", "counts", "drop", "zero"),
    [
        (Fraction(24) * NTSC, None, False, NOON),
        (Fraction(30) * NTSC, None, True, NOON),
        (Fraction(60) * NTSC, None, True, NOON),
        (Fraction(50), None, False, NOON),
        (Fraction(50), Fraction(25), False, NOON),
        (Fraction(60) * NTSC, Fraction(30) * NTSC, True, NOON),
        (Fraction(25), None, False, 86400.0 - 50.0),
    ],
    ids=["23.976", "29.97", "59.94", "50", "50-counts-25", "59.94-counts-29.97", "midnight"],
)
def test_it_lands_within_a_frame_at_each_rate(
    ws: ProjectWorkspace,
    tmp_path: Path,
    fps: Fraction,
    counts: Fraction | None,
    drop: bool,
    zero: float,
) -> None:
    def clip(name: str, start: float) -> Path:
        return _clip(tmp_path, name, start, zero=zero, fps=fps, counts=counts, drop=drop)

    for name, start in (("Ann", 10.0), ("Bob", 31.0)):
        _in_place(ws, clip(name, start), name, start)
    silent = _import(ws, clip("Wide", 63.26), "Wide")
    assert sync_cameras_from_sound(ws.path).proposed == ("Wide",)
    _use(ws, silent)
    frame = float(1 / (counts or fps))
    assert _file_second_at(ws, silent, 70.0) == pytest.approx(70.0 - 63.26, abs=frame + 0.004)


def test_the_app_shows_the_place_and_takes_the_one_it_showed(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ann = _in_place(ws, _clip(tmp_path, "Ann", 10.0), "Ann", 15.0)
    silent = _import(ws, _clip(tmp_path, "Wide", 63.24), "Wide")
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    client, _ = _make_client(served_project=ws.path)

    def shown() -> dict[str, Any]:
        rows = client.get("/api/video/cameras").json()["cameras"]
        assert rows[0]["media"][0]["proposed"] is None
        media = next(row for row in rows if row["camera_id"] == silent)["media"][0]
        view = program_view(ProjectWorkspace.open(ws.path).project).cameras
        starts = next(row for row in view if row.id == silent).proposed_starts
        place = media["proposed"]
        assert starts == ({media["media_id"]: place["starts_at_sec"]} if place else {})
        return media

    def press(place: dict[str, Any]) -> tuple[int, str]:
        body = {"camera_id": silent, "media_id": f"{silent}_m1", **place}
        res = client.post("/api/video/cameras/sync/timecode", json=body)
        return res.status_code, res.json().get("detail", "")

    assert shown()["proposed"] is None
    sync_cameras_from_sound(ws.path)
    first = shown()["proposed"]
    assert first == {"lead_source_id": "lead", "starts_at_sec": pytest.approx(68.24, abs=0.001)}

    # Ann is put right, so the place in the row is 5 s late. The press shows the new one.
    place_camera(ProjectWorkspace.open(ws.path), camera_id=ann, offset_sec=10.0)
    assert shown()["proposed"] == first
    moved = "The camera's clock gives Wide another place now, so nothing was moved. "
    assert press(first) == (400, f"{moved}Look at the new place before you use it.")
    second = shown()["proposed"]
    assert second["starts_at_sec"] == pytest.approx(63.24, abs=0.001)
    steps = _steps(ws)
    assert press(first)[0] == 400  # a window that still shows the old one
    assert press({**second, "lead_source_id": "other"})[0] == 400
    assert (shown()["proposed"], _steps(ws)) == (second, steps)

    assert press(second) == (200, "")
    media = shown()
    assert (media["synced"], media["proposed"]) == (True, None)
    assert [row["method"] for row in media["sync"] if row["synced"]] == ["timecode"]
    before = _data(ws)
    assert press(second) == (400, "Wide is in sync by now, so nothing was moved.")
    assert _data(ws) == before

    # Without a file in place, no clock tells anything.
    _undo(ws)
    remove_camera(ProjectWorkspace.open(ws.path), camera_id=ann)
    assert press(second) == (
        400,
        "The camera's clock gives Wide no place now, so nothing was moved. Set its offset by hand.",
    )
    assert not _row(ws, silent).proposed


def test_every_sync_works_the_proposals_out_anew(ws: ProjectWorkspace, tmp_path: Path) -> None:
    ann = _in_place(ws, _clip(tmp_path, "Ann", 10.0, sound=True, seconds=50.0), "Ann", 15.0)
    silent = _import(ws, _clip(tmp_path, "Wide", 63.24), "Wide")
    sync_cameras_from_sound(ws.path)
    assert _row(ws, silent).starts_at_sec == pytest.approx(68.24, abs=0.001)
    # Ann alone is listened to, and it was typed 5 s off.
    done = sync_cameras_from_sound(ws.path, camera_id=ann, remeasure=True)
    assert (done.synced, done.proposed, done.not_heard) == (("Ann",), ("Wide",), ())
    assert _row(ws, silent).starts_at_sec == pytest.approx(63.24, abs=0.01)
    before = _data(ws)
    assert sync_cameras_from_sound(ws.path).proposed == ("Wide",)
    assert _data(ws) == before  # nothing new is no undo step

    # Ann goes, and the clock of the camera that comes was set to a full hour.
    remove_camera(ProjectWorkspace.open(ws.path), camera_id=ann)
    preset = _clip(tmp_path, "Bob", 40.0, sound=True, seconds=50.0, timecode="01:00:00:00")
    other = _import(ws, preset, "Bob")
    done = sync_cameras_from_sound(ws.path, camera_id=other)
    assert (done.synced, done.proposed, done.not_heard) == (("Bob",), (), ("Wide",))
    assert not _row(ws, silent).proposed


def test_what_the_command_line_says(ws: ProjectWorkspace, tmp_path: Path) -> None:
    _in_place(ws, _clip(tmp_path, "Ann", 10.0), "Ann", 10.0)
    silent = _import(ws, _clip(tmp_path, "Wide", 63.24), "Wide")
    use = ("sync", "--camera", silent, "--use-timecode")
    assert "list shows no place by timecode for Wide.mov" in _refused(ws, *use)
    said = (
        "Not in place yet, but the camera's clock suggests where. See list, then use it with "
        "sync --camera and --use-timecode, and check the lips or a clap in Monitor: Wide"
    )
    assert said in _cli(ws, "sync")
    assert "Wide.mov  present  not in sync, may start at 63.240s by its timecode" in _cli(
        ws, "list"
    )
    assert "give --camera" in _refused(ws, "sync", "--use-timecode")
    assert "without other options" in _refused(ws, *use, "--offset", "3")
    assert _cli(ws, *use).strip() == (
        f"{silent} {silent}_m1 at 63.240s by its timecode. Check the lips or a clap in Monitor."
    )
    assert "Wide.mov  present  in sync at 63.240s (timecode)" in _cli(ws, "list")
    paths = [str(_clip(tmp_path, name, at)) for name, at in (("one", 30.0), ("two", 85.0))]
    said = _cli(ws, "import", *paths, "--track", "host", "--label", "Late", "--json")
    assert json.loads(said)["sound"]["proposed"] == ["one.mov of Late", "two.mov of Late"]
    late = json.loads(said)["camera_id"]
    assert "for one file" in _refused(ws, "sync", "--camera", late, "--use-timecode")


def test_a_camera_with_another_sound_gets_no_more_than_a_proposal(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    """Such as a file of last week, at the same hour."""
    _two_cameras(ws, tmp_path)
    noise = np.random.default_rng(3).normal(size=20 * RATE) * 0.1
    sound = _wav(tmp_path / "other.wav", noise)
    clip, path = _clip(tmp_path, "tmp", 63.24), tmp_path / "Wide.mov"
    streams = ["-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "pcm_s16le"]
    code = ["-timecode", label(NOON + 63.24, Fraction(25))]
    argv = [FFMPEG, "-v", "error", "-y", "-i", clip, "-i", sound, *streams, *code, path]
    subprocess.run(argv, check=True)
    other = _import(ws, path, "Wide")
    assert sync_cameras_from_sound(ws.path).proposed == ("Wide",)
    assert (_row(ws, other).synced, _row(ws, other).proposed) == (False, True)


def test_each_file_of_a_camera_is_taken_with_one_press(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    """The second goes by the first once that is taken, and its row says so before the press."""
    for name, start in {"Ann": 12.319, "Bob": 60.761}.items():
        _import(ws, _clip(tmp_path, name, start, seconds=40.0, sound=True), name)
    files = [_clip(tmp_path, f"part{i}", at, seconds=15.0) for i, at in enumerate((14.23, 64.31))]
    camera = _import(ws, files, "Wide")
    assert len(sync_cameras_from_sound(ws.path).proposed) == 2
    before, steps = _row(ws, camera, 1), _steps(ws)
    _use(ws, camera)
    assert _steps(ws) == steps + 1
    seen = _row(ws, camera, 1)
    assert (seen.synced, seen.proposed) == (False, True)
    _use(ws, camera, before)  # as a window shows it that has not heard of the first press
    assert _row(ws, camera, 1).starts_at_sec == seen.starts_at_sec
    assert _row(ws, camera, 1).synced


def test_a_file_that_is_gone_is_only_called_missing(ws: ProjectWorkspace, tmp_path: Path) -> None:
    _two_cameras(ws, tmp_path)
    silent = _import(ws, _clip(tmp_path, "Wide", 63.24), "Wide")
    assert sync_cameras_from_sound(ws.path).proposed == ("Wide",)
    label = ProjectWorkspace.open(ws.path).project.history.entries[-1].label
    assert label == "updated suggested camera places"
    source = ProjectWorkspace.open(ws.path).project.sources[-1]
    path = Path(source.path)
    (path if path.is_absolute() else ws.path.parent / path).unlink()
    done = sync_cameras_from_sound(ws.path)
    assert done.to_dict() == {**NOTHING_ELSE, "synced": [], "missing": ["Wide"]}
    assert _row(ws, silent).proposed


def test_two_files_of_one_camera_at_once_get_no_place(ws: ProjectWorkspace, tmp_path: Path) -> None:
    """The second one was made after a pause that the camera's clock doesn't have."""
    _two_cameras(ws, tmp_path)
    _import(ws, [_clip(tmp_path, "one", 40.0), _clip(tmp_path, "two", 45.0)], "Wide")
    done = sync_cameras_from_sound(ws.path)
    assert (done.proposed, done.not_heard) == ((), ("one.mov of Wide", "two.mov of Wide"))


def test_a_clock_set_to_a_full_hour_proposes_nothing(ws: ProjectWorkspace, tmp_path: Path) -> None:
    _two_cameras(ws, tmp_path)
    _import(ws, _clip(tmp_path, "Wide", None, timecode="12:00:00:00"), "Wide")
    assert sync_cameras_from_sound(ws.path).not_heard == ("Wide",)


def test_a_file_from_outside_the_show_gets_no_place(ws: ProjectWorkspace, tmp_path: Path) -> None:
    _two_cameras(ws, tmp_path)
    _import(ws, _clip(tmp_path, "Morning", -7200.0), "Morning")
    assert sync_cameras_from_sound(ws.path).not_heard == ("Morning",)


def test_a_place_by_hand_or_by_sound_stays(ws: ProjectWorkspace, tmp_path: Path) -> None:
    _two_cameras(ws, tmp_path)
    typed = _in_place(ws, _clip(tmp_path, "Wide", 63.0), "Wide", 70.0)
    done = sync_cameras_from_sound(ws.path, camera_id=typed, remeasure=True)
    assert (done.proposed, done.not_heard) == ((), ("Wide",))
    assert _row(ws, typed).sync_method == "manual"


def test_a_camera_that_follows_another_recording_counts(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    """The guest's recorder began 7 s after the host's, and the show has both, with a cut."""
    _wav(ws.path.parent / "raw" / "guest.wav", lead_part(7.0, 120.0))

    def add_guest(project) -> None:  # type: ignore[no-untyped-def]
        seconds = 113.0
        project.sources.append(
            SourceRecording(id="guest", path="raw/guest.wav", speaker="Guest", duration_sec=seconds)
        )
        project.timeline.tracks.append(Track(id="guest", label="Guest", speaker="Guest"))
        host = project.timeline.clips[0]
        end, host.source_end = host.source_end, 30.0
        rows = [
            ("c2", "host", "lead", 40.0, end, 30.0),
            ("g1", "guest", "guest", 0.0, 23.0, 7.0),
            ("g2", "guest", "guest", 33.0, seconds, 30.0),
        ]
        for name, track, source, first, last, at in rows:
            project.timeline.clips.append(
                Clip(
                    id=name,
                    track_id=track,
                    source_id=source,
                    source_start=first,
                    source_end=last,
                    timeline_start=at,
                )
            )

    submit_system_mutation(
        ws, "add guest", add_guest, mode="mutate", client_id="system:test", projection="full"
    )
    bob = import_camera(
        ws.path,
        source_paths=[_clip(tmp_path, "Bob", 31.0)],
        follows_track_id="guest",
        label="Bob",
        offset_sec=24.0,
    )
    assert bob.camera.lead_source_id == "guest"
    silent = _import(ws, _clip(tmp_path, "Wide", 63.24), "Wide")
    assert sync_cameras_from_sound(ws.path).proposed == ("Wide",)
    _use(ws, silent)
    # 70 s into the host's recording is 60 s into the show, after the cut.
    assert _file_second_at(ws, silent, 60.0) == pytest.approx(6.76, abs=0.045)


def test_a_rate_that_the_file_does_not_say_is_not_guessed(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    _two_cameras(ws, tmp_path)
    clip = _clip(tmp_path, "Wide", 63.24, fps=Fraction(50))
    mkv = tmp_path / "Wide.mkv"
    subprocess.run([FFMPEG, "-v", "error", "-y", "-i", clip, "-c", "copy", mkv], check=True)
    _import(ws, mkv, "Wide")
    assert sync_cameras_from_sound(ws.path).not_heard == ("Wide",)
