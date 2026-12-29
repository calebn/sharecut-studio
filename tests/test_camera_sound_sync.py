"""Cameras line up with the recording by the sound in their own files (#6033)."""

from __future__ import annotations

import subprocess
import wave
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
from fastapi import FastAPI
from tests.test_video_ingest_routes import _make_client
from tests.test_video_sound_sync import LEAD, RATE, heard, lead_part, speech

from podcast_mcp.engines.camera_frame import CameraFrame, camera_syncs
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import Clip, EpisodeProject, SourceRecording, Track, save_project
from podcast_mcp.models.timeline import MediaAsset
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EpisodeService
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.jobs import JobManager
from podcast_mcp.services.media import (
    camera_sound_sync,
    remove_camera,
    sync_cameras_from_sound,
)
from podcast_mcp.services.media._video_shown_camera import sync_refusal, unsynced_cameras
from podcast_mcp.services.media.camera_sync import SyncEvidence, place_camera, sync_camera_to_track
from podcast_mcp.services.media.video_ingest import import_video_camera
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.pcm_stream import PcmDecodeError
from podcast_mcp.util.progress import CancelledProgress

FFMPEG = "ffmpeg"
#: The rest of a result in which every camera was found by its sound.
NOTHING_ELSE: dict[str, list[str]] = {
    name: [] for name in ("not_heard", "missing", "changed", "by_timecode", "to_check")
}


def _wav(path: Path, pcm: np.ndarray) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    scaled = pcm / float(np.max(np.abs(pcm)) + 1e-9) * 20_000.0
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(scaled.astype("<i2").tobytes())
    return path


def _camera(
    path: Path, sound: np.ndarray | None, *, picture_late: float = 0.0, clock: float = 0.0
) -> Path:
    """A small camera file, whose picture can start after its sound and whose clock past zero."""
    seconds = 20.0 if sound is None else sound.size / RATE
    argv = [FFMPEG, "-v", "error", "-y", "-itsoffset", str(picture_late), "-f", "lavfi"]
    argv += ["-i", f"color=gray:s=64x48:r=10:d={seconds - picture_late}"]
    if sound is not None:
        argv += ["-i", str(_wav(path.with_suffix(".wav"), sound)), "-c:a", "aac", "-map", "1:a"]
    argv += ["-map", "0:v", "-c:v", "prores_ks", "-output_ts_offset", str(clock), str(path)]
    subprocess.run(argv, check=True)
    return path


@pytest.fixture
def ws(tmp_path: Path) -> ProjectWorkspace:
    root = tmp_path / "ep"
    _wav(root / "raw" / "lead.wav", LEAD)
    proj = EpisodeProject.create("Ep", str(root))
    seconds = LEAD.size / RATE
    proj.sources = [
        SourceRecording(id="lead", path="raw/lead.wav", speaker="Host", duration_sec=seconds)
    ]
    media = MediaAsset(path="raw/lead.wav", duration_sec=seconds)
    proj.timeline.tracks = [Track(id="host", label="Host", speaker="Host", media=media)]
    proj.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_id="lead",
            source_start=0,
            source_end=seconds,
            timeline_start=0,
        )
    ]
    return ProjectWorkspace.open(save_project(proj))


def _inputs(path: Path, *tracks: np.ndarray, last_late: float = 0.0) -> Path:
    """A camera file with a sound track for each of *tracks*."""
    argv = [FFMPEG, "-v", "error", "-y", "-f", "lavfi"]
    argv += ["-i", f"color=gray:s=64x48:r=10:d={tracks[0].size / RATE}"]
    maps = ["-map", "0:v"]
    for n, track in enumerate(tracks, 1):
        late = last_late if n == len(tracks) else 0.0
        wav = _wav(path.with_name(f"{path.stem}-{n}.wav"), track)
        argv += ["-itsoffset", str(late), "-i", str(wav)]
        maps += ["-map", f"{n}:a"]
    argv += [*maps, "-c:v", "prores_ks", "-c:a", "pcm_s16le", str(path)]
    subprocess.run(argv, check=True)
    return path


def _import(ws: ProjectWorkspace, path: Path | list[Path], label: str) -> str:
    paths = path if isinstance(path, list) else [path]
    return import_video_camera(
        ws, source_paths=paths, follows_track_id="host", label=label, storage_mode="reference"
    ).camera_id


def _file_second_at(ws: ProjectWorkspace, camera_id: str, lead_sec: float) -> float:
    """How far into the camera's file the picture of *lead_sec* is."""
    project = ProjectWorkspace.open(ws.path).project
    frame = SessionTimeline(project).camera_frame_at(camera_id, lead_sec)
    assert isinstance(frame, CameraFrame)
    camera = next(c for c in project.timeline.cameras if c.id == camera_id)
    source = project.source_by_id(camera.media[0].source_id)
    assert source is not None and source.video is not None
    return frame.pts_sec - source.video.start_pts_sec


@pytest.mark.parametrize("name", ["late.mov", "late.mkv"])
def test_a_late_picture_counts_once_in_the_length(
    ws: ProjectWorkspace, tmp_path: Path, name: str
) -> None:
    _import(ws, _camera(tmp_path / name, speech(20.0, seed=3), picture_late=3.0), "Late")
    (source,) = [s for s in ProjectWorkspace.open(ws.path).project.sources if s.video]
    assert source.video is not None and source.duration_sec == source.video.duration_sec
    assert source.video.duration_sec == pytest.approx(20.0, abs=0.15)
    assert (source.video.fps_num, source.video.fps_den, source.video.vfr) == (10, 1, False)


@pytest.mark.parametrize(
    ("name", "picture_late", "clock"),
    [
        ("a.mov", 0.0, 0.0),
        ("late-picture.mov", 0.6, 0.0),
        ("late-clock.mkv", 0.0, 7.0),
        ("late-picture.mkv", 3.0, 0.0),
    ],
)
def test_a_camera_lines_up_by_its_own_sound(
    ws: ProjectWorkspace, tmp_path: Path, name: str, picture_late: float, clock: float
) -> None:
    sound = heard(lead_part(50.0, 110.0))
    path = _camera(tmp_path / name, sound, picture_late=picture_late, clock=clock)
    camera = _import(ws, path, "Wide")
    result = sync_cameras_from_sound(ws.path)
    assert result.to_dict() == {"synced": ["Wide"], **NOTHING_ELSE}
    # The sound of 80 s into the recording is 30 s into the camera's sound, wherever its picture
    # starts. FFmpeg 6 fails here on MKV: it plays the 1024 samples that an AAC encoder adds.
    assert _file_second_at(ws, camera, 80.0) == pytest.approx(30.0, abs=0.005)


@pytest.mark.parametrize("late", [0.0, 0.4])
def test_the_microphone_can_be_on_any_sound_track(
    ws: ProjectWorkspace, tmp_path: Path, late: float
) -> None:
    """The first input is not plugged in, and the second has another room's sound."""
    sound = heard(lead_part(50.0, 110.0))
    silence, other = np.zeros(sound.size), speech(60.0, seed=81)
    path = _inputs(tmp_path / "in.mov", silence, other, sound[round(late * RATE) :], last_late=late)
    camera = _import(ws, path, "Wide")
    assert sync_cameras_from_sound(ws.path).synced == ("Wide",)
    assert _file_second_at(ws, camera, 80.0) == pytest.approx(30.0, abs=0.005)


def test_a_damaged_sound_track_does_not_stop_the_next(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sound = heard(lead_part(50.0, 110.0))
    path = _inputs(tmp_path / "in.mov", speech(60.0, seed=81), sound)
    _import(ws, path, "Wide")
    decode = FFmpegEngine.decode_window_f32

    def broken(self: FFmpegEngine, file: Path, *args: Any, track: Any = None) -> Any:
        if file == path and track is None:
            raise PcmDecodeError("decode failed", returncode=69, cmd=["ffmpeg"])
        return decode(self, file, *args, track=track)

    monkeypatch.setattr(FFmpegEngine, "decode_window_f32", broken)
    assert sync_cameras_from_sound(ws.path).synced == ("Wide",)


def test_only_what_was_heard_is_saved_in_one_undo_step(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    good = _import(ws, _camera(tmp_path / "good.mov", heard(lead_part(10.0, 60.0))), "Good")
    other = _import(ws, _camera(tmp_path / "other.mov", speech(50.0, seed=70)), "Other talk")
    mute = _import(ws, _camera(tmp_path / "mute.mov", None), "No sound")
    gone_file = _camera(tmp_path / "gone.mov", heard(lead_part(0.0, 20.0)))
    gone = _import(ws, gone_file, "Unplugged")
    gone_file.unlink()
    by_hand = _import(ws, _camera(tmp_path / "hand.mov", heard(lead_part(100.0, 150.0))), "Hand")
    ws = ProjectWorkspace.open(ws.path)
    typed = SyncEvidence(manual_offset_sec=99.0)
    sync_camera_to_track(ws, camera_id=by_hand, media_id=f"{by_hand}_m1", evidence=typed)

    result = sync_cameras_from_sound(ws.path)
    assert result.synced == ("Good",)
    assert result.not_heard == ("Other talk", "No sound")
    assert result.missing == ("Unplugged",)

    ws = ProjectWorkspace.open(ws.path)
    rows = {c.id: c.media[0].sync[0] for c in ws.project.timeline.cameras}
    assert rows[good].usable and rows[good].method == "audio"
    assert rows[by_hand].method == "manual"  # an offset that was typed stays
    assert all(rows[c].unsynced for c in (other, mute, gone))
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    assert ws.project.timeline.cameras[0].media[0].sync[0].unsynced

    # Asked to, a camera that is in sync is measured again.
    assert sync_cameras_from_sound(ws.path, camera_id=by_hand).synced == ()
    assert sync_cameras_from_sound(ws.path, camera_id=by_hand, remeasure=True).synced == ("Hand",)
    again = ProjectWorkspace.open(ws.path).project.timeline.cameras[-1].media[0].sync[0]
    assert again.method == "audio" and again.offset_sec == pytest.approx(-100.0, abs=0.05)
    assert sync_cameras_from_sound(ws.path, camera_id=other).not_heard == ("Other talk",)


def test_cameras_that_share_a_name_are_told_apart(ws: ProjectWorkspace, tmp_path: Path) -> None:
    for n, sound in enumerate((heard(lead_part(10.0, 50.0)), speech(30.0, seed=60))):
        _import(ws, _camera(tmp_path / f"C000{n}.MOV", sound), "Ann")
    ws = ProjectWorkspace.open(ws.path)
    blocked = sync_refusal(ws.project, unsynced_cameras(ws.project))
    assert blocked == "First sync Ann (camera 1) and Ann (camera 2) in Cameras."
    with pytest.raises(CodedValueError, match=r"cameras Ann \(camera 1\), Ann \(camera 2\) follow"):
        EpisodeService(ws).remove_track("host")
    with pytest.raises(CodedValueError, match=r"C0001\.MOV is already in Ann \(camera 2\)\."):
        again = [tmp_path / "C0001.MOV"]
        import_video_camera(ws, source_paths=again, camera_id="cam2", storage_mode="reference")
    result = sync_cameras_from_sound(ws.path)
    assert result.synced == ("Ann (camera 1)",)
    assert result.not_heard == ("Ann (camera 2)",)


def test_each_file_of_a_camera_has_its_own_place(ws: ProjectWorkspace, tmp_path: Path) -> None:
    """The first of three was recorded before the show started."""
    early = _camera(tmp_path / "GX010001.MOV", speech(30.0, seed=60))
    parts = [
        _camera(tmp_path / f"GX0{n}0001.MOV", heard(lead_part(at, at + 40.0)))
        for n, at in ((2, 10.0), (3, 50.0))
    ]
    camera = _import(ws, [early, *parts], "Wide")
    result = sync_cameras_from_sound(ws.path)
    assert result.not_heard == ("GX010001.MOV of Wide",)
    assert result.synced == ("GX020001.MOV of Wide", "GX030001.MOV of Wide")
    media = ProjectWorkspace.open(ws.path).project.timeline.cameras[0].media
    offsets = [m.sync[0].offset_sec for m in media[1:]]
    assert offsets == pytest.approx([-10.0, -50.0], abs=0.005)
    one = sync_cameras_from_sound(ws.path, camera_id=camera, media_id=media[2].id, remeasure=True)
    assert one.synced == ("GX030001.MOV of Wide",)


def test_a_damaged_file_does_not_stop_the_others(ws: ProjectWorkspace, tmp_path: Path) -> None:
    path = _camera(tmp_path / "bad.mov", heard(lead_part(10.0, 60.0)))
    _import(ws, path, "Bad")
    _import(ws, _camera(tmp_path / "good.mov", heard(lead_part(10.0, 60.0))), "Good")

    def broken(file: Path, *args: Any, **picked: Any) -> Any:
        if file == path:
            raise PcmDecodeError("decode failed", returncode=69, cmd=["ffmpeg"])
        return decode(FFmpegEngine(), file, *args, **picked)

    decode = FFmpegEngine.decode_window_f32
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            FFmpegEngine, "decode_window_f32", lambda _self, *args, **kw: broken(*args, **kw)
        )
        result = sync_cameras_from_sound(ws.path)
    assert (result.synced, result.not_heard) == (("Good",), ("Bad",))


def test_a_camera_that_follows_no_recording_does_not_stop_the_others(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    path = _camera(tmp_path / "a.mov", heard(lead_part(10.0, 60.0)))
    lost = _import(ws, path, "Lost")
    _import(ws, _camera(tmp_path / "b.mov", heard(lead_part(10.0, 60.0))), "Good")

    def to_music(project: EpisodeProject) -> None:
        guest = project.timeline.tracks[0].model_copy(update={"id": "guest", "role": "music"})
        project.timeline.tracks.append(guest)
        project.timeline.cameras[0].follows_track_id = "guest"

    submit_system_mutation(ws, "music", to_music, mode="mutate", client_id="test")
    result = sync_cameras_from_sound(ws.path)
    assert (result.synced, result.missing) == (("Good",), ("Lost",))
    with pytest.raises(CodedValueError, match="not a dialogue track"):
        sync_cameras_from_sound(ws.path, camera_id=lost)


def test_a_camera_removed_meanwhile_is_not_called_synced(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _import(ws, _camera(tmp_path / "a.mov", heard(lead_part(10.0, 60.0))), "A")
    measure = camera_sound_sync._measure

    def then_remove(*args: Any) -> Any:
        found = measure(*args)
        other = ProjectWorkspace.open(ws.path)
        submit_system_mutation(
            other, "gone", lambda p: p.timeline.cameras.clear(), mode="mutate", client_id="test"
        )
        return found

    monkeypatch.setattr(camera_sound_sync, "_measure", then_remove)
    assert sync_cameras_from_sound(ws.path).synced == ()
    assert ProjectWorkspace.open(ws.path).project.timeline.cameras == []


@pytest.mark.parametrize("remeasure", [True, False])
def test_an_offset_typed_while_listening_stays(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remeasure: bool
) -> None:
    camera = _import(ws, _camera(tmp_path / "a.mov", heard(lead_part(10.0, 60.0))), "Wide")
    _import(ws, _camera(tmp_path / "b.mov", heard(lead_part(20.0, 70.0))), "Guest")
    if remeasure:
        sync_cameras_from_sound(ws.path)
    measure = camera_sound_sync._measure
    typed = iter([10.25])

    def then_type(*args: Any) -> Any:
        found = measure(*args)
        for offset in typed:
            place_camera(ProjectWorkspace.open(ws.path), camera_id=camera, offset_sec=offset)
        return found

    monkeypatch.setattr(camera_sound_sync, "_measure", then_type)
    result = sync_cameras_from_sound(ws.path, remeasure=remeasure)
    assert (result.synced, result.changed) == (("Guest",), ("Wide",))
    assert result.not_heard == result.missing == ()
    wide = ProjectWorkspace.open(ws.path).project.timeline.cameras[0].media[0].sync[0]
    assert (wide.offset_sec, wide.method) == (-10.25, "manual")
    assert sync_cameras_from_sound(ws.path, remeasure=True).synced == ("Wide", "Guest")


def test_an_offset_typed_for_a_file_whose_sound_does_not_match_is_not_asked_for_again(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    typed = _import(ws, _camera(tmp_path / "a.mov", None), "Wide")
    _import(ws, _camera(tmp_path / "b.mov", None), "Guest")
    measure = camera_sound_sync._measure
    later = iter([10.25])

    def then_type(*args: Any) -> Any:
        found = measure(*args)
        for offset in later:
            place_camera(ProjectWorkspace.open(ws.path), camera_id=typed, offset_sec=offset)
        return found

    monkeypatch.setattr(camera_sound_sync, "_measure", then_type)
    result = sync_cameras_from_sound(ws.path)
    assert (result.not_heard, result.changed) == (("Guest",), ("Wide",))
    assert result.synced == result.missing == ()


def test_a_cancel_saves_nothing_and_an_unknown_camera_is_refused(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    _import(ws, _camera(tmp_path / "a.mov", heard(lead_part(10.0, 60.0))), "A")
    asked = iter([False, False, False])
    with pytest.raises(CancelledProgress):
        sync_cameras_from_sound(ws.path, cancel_check=lambda: next(asked, True))
    rows = ProjectWorkspace.open(ws.path).project.timeline.cameras[0].media[0].sync
    assert rows[0].unsynced
    with pytest.raises(CodedValueError, match="no such camera"):
        sync_cameras_from_sound(ws.path, camera_id="cam9")


def test_the_app_starts_it_as_a_job_and_a_busy_slot_refuses(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    camera = _import(ws, _camera(tmp_path / "a.mov", heard(lead_part(10.0, 60.0))), "A")
    client, _ = _make_client(served_project=ws.path)
    jobs: JobManager = cast(FastAPI, client.app).state.jobs
    run = "/api/video/cameras/sync/run"

    started = client.post(run, json={"camera_id": camera, "lip_offset_ms": 20})
    assert started.status_code == 200 and started.json()["job"]["kind"] == "video_sync"
    busy = client.post(run, json={})
    job = jobs.get_job(started.json()["job_id"])
    assert job is not None
    done = jobs.wait(job, timeout=60).snapshot()
    assert done["status"] == "ok"
    assert done["result"] == {"synced": ["A"], **NOTHING_ELSE}
    assert busy.status_code == 409 and "still running" in busy.json()["detail"]
    row = client.get("/api/video/cameras").json()["cameras"][0]["media"][0]["sync"][0]
    assert (row["synced"], row["method"], row["lip_offset_ms"]) == (True, "audio", 20)

    assert client.post(run, json={"camera_id": "cam9"}).status_code == 400


def test_a_file_that_took_the_place_of_the_heard_one_gets_no_offset(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _import(ws, _camera(tmp_path / "wrong.mov", heard(lead_part(10.0, 60.0))), "Wrong")
    right = _camera(tmp_path / "right.mov", heard(lead_part(90.0, 140.0)))
    save = camera_sound_sync.save_sound_syncs

    def swap_first(ws_: ProjectWorkspace, *found: Any) -> set[str]:
        remove_camera(ws, camera_id="cam1")
        assert _import(ws, right, "Right") == "cam1"  # the free id is used again
        return save(ws_, *found)

    monkeypatch.setattr(camera_sound_sync, "save_sound_syncs", swap_first)
    assert sync_cameras_from_sound(ws.path).synced == ()
    project = ProjectWorkspace.open(ws.path).project
    (camera,) = project.timeline.cameras
    assert (camera.label, camera_syncs(project, camera)) == ("Right", {})
