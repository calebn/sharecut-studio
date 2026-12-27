"""A camera file with sound makes a new person: a track, and the camera in step with it (#6033)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from tests.test_camera_cli import _cli
from tests.test_video_import_plan import _payload, _volume
from tests.test_video_ingest_routes import RUN_IMPORT, _make_client
from tests.test_video_sound import beep, beep_at, samples, video_with, ws

from podcast_mcp.engines.camera_frame import CameraFrame
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EpisodeService, HistoryService
from podcast_mcp.services.jobs import JobManager
from podcast_mcp.services.media import (
    CameraToImport,
    VideoImportOptions,
    _video_import_plan,
    camera_batch_import,
    import_cameras,
    import_video_camera,
    plan_camera_import,
    remove_camera,
    video_ingest,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress

__all__ = ["ws"]

FRAME_SEC = 1 / 25


def _now(ws: ProjectWorkspace) -> EpisodeProject:
    return ProjectWorkspace.open(ws.path).project


def _add(ws: ProjectWorkspace, *paths: Path, name: str = "Ava", **given: Any) -> str:
    done = import_video_camera(ws, source_paths=paths, new_person=True, label=name, **given)
    return done.camera_id


def _flash_in_file(project: EpisodeProject, camera: int, at: float) -> tuple[str, float]:
    """The camera file on screen at *at*, and how far into it, on the clock of the file."""
    frame = SessionTimeline(project).camera_frame_at(project.timeline.cameras[camera], at)
    assert isinstance(frame, CameraFrame)
    return frame.media_id, frame.pts_sec


@pytest.mark.parametrize("storage", ["copy", "reference"])
@pytest.mark.parametrize(("late", "picture_late"), [(0.0, 0.0), (0.7, 0.0), (0.0, 0.52)])
@pytest.mark.parametrize("name", ["Ava.mp4", "Ava.mkv"])
def test_one_step_makes_the_track_and_the_camera_in_step(
    ws: ProjectWorkspace, tmp_path: Path, name: str, late: float, picture_late: float, storage: str
) -> None:
    video = video_with(
        tmp_path / name,
        beep(3.0),
        codec="flac" if name.endswith("mkv") else "aac",
        late=late,
        picture_late=picture_late,
        flash_at=1.0 + late,
    )
    _add(ws, video, storage_mode=storage)
    project = _now(ws)
    assert project_invariant_violations(project) == []
    (track,), (camera,) = project.tracks, project.timeline.cameras
    assert (track.id, track.label, track.speaker) == ("ava", "Ava", "Ava")
    assert (camera.label, camera.follows_track_id) == ("Ava", "ava")
    assert track.media is not None and track.media.path == "raw/Ava.wav"
    # The beep in the show, and the flash in the picture that the show has for that moment.
    heard = beep_at(samples(ws.path.parent / track.media.path), 48_000)
    _, seen = _flash_in_file(project, 0, heard)
    assert seen == pytest.approx(1.0 + late, abs=0.0015)
    (row,) = camera.media[0].sync
    assert row.usable and row.method == "ledger" and row.drift_ppm == 0.0

    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ProjectWorkspace.open(ws.path)).undo()
    assert (_now(ws).tracks, _now(ws).timeline.cameras) == ([], [])


def test_a_rotated_file_and_a_second_person_of_the_same_name(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    turned = ("-metadata:s:v:0", "rotate=90")
    _add(ws, video_with(tmp_path / "a" / "Ava.mov", beep(2.0), codec="pcm_s16le", extra=turned))
    _add(ws, video_with(tmp_path / "b" / "Ava.mov", beep(2.0, at=0.5), codec="pcm_s16le"))
    project = _now(ws)
    assert [t.id for t in project.tracks] == ["ava", "ava_2"]
    assert [t.media.path for t in project.tracks if t.media] == ["raw/Ava.wav", "raw/Ava_2.wav"]


def test_files_in_a_row_follow_each_other_in_the_track_and_the_picture(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    files = [
        video_with(tmp_path / f"Ava_part{n}.mov", beep(4.0, at=at), codec="pcm_s16le", flash_at=at)
        for n, at in ((1, 1.0), (2, 2.0))
    ]
    _add(ws, files[1], files[0])
    project = _now(ws)
    assert project_invariant_violations(project) == []
    clips = sorted(project.clips, key=lambda clip: clip.timeline_start)
    assert [(c.timeline_start, c.source_end) for c in clips] == [(0.0, 4.0), (4.0, 4.0)]
    assert project.timeline.duration_sec == 8.0
    camera = project.timeline.cameras[0]
    assert [m.label for m in camera.media] == ["Ava_part1.mov", "Ava_part2.mov"]
    assert _flash_in_file(project, 0, 1.0) == (camera.media[0].id, pytest.approx(1.0))
    assert _flash_in_file(project, 0, 6.0) == (camera.media[1].id, pytest.approx(2.0))


def test_the_next_file_waits_for_a_picture_that_outlasts_the_sound(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    files = [
        video_with(tmp_path / f"{name}.mov", beep(3.0, at=at), codec="pcm_s16le")
        for name, at in (("a", 1.0), ("b", 2.0))
    ]
    _add(ws, *files)
    assert sorted(c.timeline_start for c in _now(ws).clips) == [0.0, pytest.approx(4.0)]


def test_the_track_stays_without_its_camera_and_with_the_camera_removed(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    camera_id = _add(ws, video_with(tmp_path / "Ava.mp4", beep(2.0)))
    with pytest.raises(CodedValueError, match="follows this track"):
        EpisodeService(ProjectWorkspace.open(ws.path)).remove_track("ava")
    remove_camera(ProjectWorkspace.open(ws.path), camera_id=camera_id)
    project = _now(ws)
    assert [t.id for t in project.tracks] == ["ava"] and project.timeline.cameras == []
    assert (ws.path.parent / "raw" / "Ava.wav").is_file()


def test_a_file_that_is_in_the_show_makes_nobody_new(ws: ProjectWorkspace, tmp_path: Path) -> None:
    video = video_with(tmp_path / "Ava.mp4", beep(2.0))
    _add(ws, video)
    with pytest.raises(CodedValueError, match=r"^Ava\.mp4 is already in Ava\.$"):
        _add(ProjectWorkspace.open(ws.path), video, name="Again")
    plan = plan_camera_import(
        ProjectWorkspace.open(ws.path), source_paths=[video], people_from=[video]
    )
    assert [row.refusal for row in plan.files] == ["Ava.mp4 is already in Ava."]


@pytest.mark.parametrize("when", ["copying", "sound", "saving"])
def test_a_stop_at_any_moment_leaves_the_show_and_its_folder_as_they_were(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    video = video_with(tmp_path / "Ava.mp4", beep(2.0))
    if when == "saving":

        def fails(*_args: Any, **_given: Any) -> Any:
            raise RuntimeError("no")

        monkeypatch.setattr(video_ingest, "redirect_after_media", fails)

    def tell(_share: float, text: str) -> None:
        if text.startswith({"copying": "Copying", "sound": "Taking"}.get(when, "never")):
            raise CancelledProgress("stop")

    with pytest.raises((CancelledProgress, RuntimeError)):
        _add(ws, video, storage_mode="copy", options=VideoImportOptions(on_progress=tell))
    raw = ws.path.parent / "raw"
    assert [path for path in raw.rglob("*") if path.is_file()] == []
    assert list(raw.rglob(".import-*")) == []
    assert _now(ws).tracks == []


def test_everyone_new_comes_in_and_nobody_is_listened_to(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def listens(*_args: Any, **_given: Any) -> Any:
        raise AssertionError("their cameras are in step")

    monkeypatch.setattr(camera_batch_import, "sync_cameras_from_sound", listens)
    people = [
        CameraToImport((video_with(tmp_path / f"{name}.mp4", beep(2.0, at=at)),), name, None)
        for name, at in (("Ava", 0.5), ("Ben", 1.0))
    ]
    people.append(CameraToImport((video_with(tmp_path / "Wide.mp4"),), "Wide", None))
    done = import_cameras(ws.path, cameras=people)
    assert (done.imported, done.new_people) == (("Ava", "Ben"), ("Ava", "Ben"))
    assert [(r.label, r.reason) for r in done.refused] == [
        ("Wide", "Wide.mp4 has no sound, so it can't make a new person. Pick whose camera it is.")
    ]
    assert [t.label for t in _now(ws).tracks] == ["Ava", "Ben"]


def _planned(
    ws: ProjectWorkspace, paths: list[Path], monkeypatch: pytest.MonkeyPatch, **clocks: float
) -> dict[str, list[str]]:
    """Who the files make, by name. *clocks* are when some of them began, by their own clock."""

    def probe(path: Path) -> dict[str, Any]:
        payload = _payload()
        payload["streams"].append(
            {"codec_type": "audio", "codec_name": "aac", "channels": 2, "sample_rate": "48000"}
        )
        if (at := clocks.get(path.stem)) is not None:
            noted = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=at)
            payload["format"]["tags"] = {"creation_time": noted.isoformat()}
        return payload

    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(path.name.encode())
    plan = plan_camera_import(
        ws, source_paths=paths, people_from=paths, options=VideoImportOptions(probe=probe)
    )
    return {person.label: [paths[at].name for at in person.files] for person in plan.people}


def test_who_the_files_make(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    show = tmp_path / "Tea show"
    ava, ben = show / "Ava.mp4", show / "ben-video.mp4"
    assert _planned(ws, [ava, ben], monkeypatch) == {"Ava": ["Ava.mp4"], "Ben": ["ben-video.mp4"]}
    # A phone's names say nobody's, so the folder does. One after the other is one person.
    one, two = tmp_path / "Cleo" / "IMG_0001.mov", tmp_path / "Cleo" / "IMG_0002.mov"
    in_a_row = {"IMG_0001": 0.0, "IMG_0002": 100.0}
    assert _planned(ws, [one, two], monkeypatch, **in_a_row) == {"Cleo": [one.name, two.name]}
    together = {"IMG_0001": 0.0, "IMG_0002": 10.0}
    assert _planned(ws, [one, two], monkeypatch, **together) == {
        "Cleo": [one.name],
        "Cleo 2": [two.name],
    }
    parts = [show / "Dee_part2.mp4", show / "Dee_part1.mp4"]
    assert _planned(ws, parts, monkeypatch) == {"Dee": ["Dee_part1.mp4", "Dee_part2.mp4"]}
    zoom = tmp_path / "2026-12-27 Tea" / "GMT20261227-100000_Recording_1920x1080.mp4"
    assert list(_planned(ws, [zoom], monkeypatch)) == ["Tea"]


def test_a_name_that_the_show_has_gets_a_number(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        EpisodeService(ws).add_empty_track("ava", label="Ava")
    files = [tmp_path / "Ava.mp4"]
    assert list(_planned(ProjectWorkspace.open(ws.path), files, monkeypatch)) == ["Ava 2"]


def test_the_check_counts_the_sound_and_says_which_track(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    two = video_with(tmp_path / "Ava.mkv", beep(4.0), beep(4.0), codec="flac")
    silent = video_with(tmp_path / "Wide.mp4")
    plan = plan_camera_import(
        ws, source_paths=[silent, two], people_from=[silent, two], label="Everyone"
    )
    assert plan.people == (_video_import_plan.PlannedPerson("Everyone", (1,)),)
    assert plan.sound_bytes == pytest.approx(4.0 * 48_000 * 3, rel=0.02)
    notes = {Path(row.path).name: (row.sound_note, row.refusal) for row in plan.files}
    assert notes == {
        "Ava.mkv": ("Ava.mkv has 2 sound tracks, and ShareCut uses number 1.", None),
        "Wide.mp4": (
            None,
            "Wide.mp4 has no sound, so it can't make a new person. Pick whose camera it is.",
        ),
    }


def test_the_sound_has_to_fit_on_the_disk_too(ws: ProjectWorkspace, tmp_path: Path) -> None:
    video = video_with(tmp_path / "Ava.mp4", beep(4.0))
    needed = plan_camera_import(ws, source_paths=[video], people_from=[video])
    room = needed.copy_bytes + needed.preview_bytes + needed.sound_bytes // 2

    options = VideoImportOptions(volume_probe=_volume(room))
    plan = plan_camera_import(ws, source_paths=[video], people_from=[video], options=options)
    assert plan.enough_space is False and not plan.ready
    assert plan_camera_import(ws, source_paths=[video], options=options).ready
    with pytest.raises(CodedValueError, match="enough disk space"):
        _add(ws, video, options=options)


def test_the_panel_checks_and_adds_two_people(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    client, app = _make_client(served_project=ws.path)
    files = [
        video_with(tmp_path / f"{name}.mp4", beep(2.0, at=at))
        for name, at in (("Ava", 0.5), ("Ben", 1.0))
    ]
    paths = [str(path) for path in files]
    asked = ["../bad.mp4", *paths]
    checked = client.post(
        "/api/video/cameras/preflight", json={"source_paths": asked, "new_people_paths": asked}
    ).json()
    assert checked["people"] == [{"label": "Ava", "files": [1]}, {"label": "Ben", "files": [2]}]
    assert checked["sound_bytes"] > 0
    cameras = [
        {"source_paths": [asked[at] for at in row["files"]], "label": row["label"]}
        for row in checked["people"]
    ]
    started = client.post(
        RUN_IMPORT, json={"cameras": [{**row, "follows_track_id": None} for row in cameras]}
    )
    assert started.status_code == 200, started.text
    jobs: JobManager = cast(FastAPI, app).state.jobs
    job = jobs.get_job(started.json()["job_id"])
    assert job is not None
    assert jobs.wait(job, timeout=60).snapshot()["result"]["new_people"] == ["Ava", "Ben"]
    # Whom a camera films has to be said, or that it is someone new.
    assert client.post(RUN_IMPORT, json={"cameras": cameras}).status_code == 422


def test_the_command_line_adds_a_new_person(ws: ProjectWorkspace, tmp_path: Path) -> None:
    video = video_with(tmp_path / "ava-video.mp4", beep(2.0))
    ben = video_with(tmp_path / "Ben.mp4", beep(2.0, at=1.5))
    wide = video_with(tmp_path / "Wide.mp4")
    said = _cli(ws, "check", video, ben, "--new-person")
    assert "the sound takes" in said
    assert "Ava: 1 file(s), a new person\nBen: 1 file(s), a new person" in said
    said = _cli(ws, "import", video, ben, wide, "--new-person", exit_code=1)
    assert "New in the show: Ava, Ben" in said
    assert "Wide.mp4: not taken. Wide.mp4 has no sound" in said
    assert _cli(ws, "list").count("in sync at 0.000s") == 2
    parts = [video_with(tmp_path / f"part{n}.mp4", beep(2.0, at=n / 4)) for n in (2, 3)]
    said = _cli(ws, "import", *parts, "--new-person", "--label", "Cleo")
    assert "New in the show: Cleo" in said
    _cli(ws, "import", video, "--new-person", "--track", "ava", exit_code=2)
    _cli(ws, "import", video, "--new-person", "--offset", "1", exit_code=2)


def test_a_folder_makes_new_people_only_without_audio_files(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    folder = tmp_path / "in"
    for name, at in (("Ava", 0.5), ("Ben", 1.0), ("Cleo", 1.5)):
        video_with(folder / f"{name}.mp4", beep(2.0, at=at))
    said = _cli(ws, "import", folder, exit_code=1)
    assert "Ava: not taken. No track of the show has this name." in said
    (folder / "Ava.wav").write_bytes(b"")
    plan = json.loads(_cli(ws, "check", folder, "--new-person", "--json", exit_code=1))
    assert plan["cameras"] == []
    reasons = {row["label"]: row["reason"] for row in plan["left_out"]}
    assert reasons["Ava"] == "Add Ava.wav to the show first. It has their sound."
    assert reasons["Ben"] == camera_batch_import._MAYBE_SOMEONE_HERE
    (folder / "Ava.wav").unlink()
    said = _cli(ws, "import", folder, "--new-person")
    assert "New in the show: Ava, Ben, Cleo" in said
