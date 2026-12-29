"""A camera without sound goes in place by its timecode, next to cameras that have some (#6033)."""

from __future__ import annotations

import json
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest
from tests.test_camera_cli import _cli
from tests.test_camera_sound_sync import FFMPEG, _file_second_at, _import, _wav
from tests.test_camera_sound_sync import ws as ws  # the fixture
from tests.test_video_ingest_routes import _make_client
from tests.test_video_sound_sync import heard, lead_part
from tests.test_video_timecode import NOON, NTSC, label

from podcast_mcp.engines.camera_frame import camera_syncs
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_sync import timecode_measurement
from podcast_mcp.models import Clip, SourceRecording, Track
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.media import import_camera, list_cameras, sync_cameras_from_sound
from podcast_mcp.services.media.camera_sync import SyncEvidence, place_camera, sync_camera_to_track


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


def _label(ws: ProjectWorkspace, camera_id: str) -> tuple[str, float]:
    camera = next(
        c for c in ProjectWorkspace.open(ws.path).project.timeline.cameras if c.id == camera_id
    )
    row = camera.media[0].sync[0]
    return row.method, row.confidence


def test_a_silent_camera_lands_beside_two_that_have_sound(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    """All of them come in, and one Sync puts them in place in one undo step."""
    sound_from = {"Ann": 12.3, "Bob": 40.7}
    for name, start in sound_from.items():
        _import(ws, _clip(tmp_path, name, start, seconds=50.0, sound=True), name)
    silent = _import(ws, _clip(tmp_path, "Wide", 63.26), "Wide")
    done = sync_cameras_from_sound(ws.path)
    assert (done.synced, done.by_timecode) == (("Ann", "Bob"), ("Wide",))
    assert (done.not_heard, done.to_check, done.changed) == ((), (), ())
    assert _label(ws, silent) == ("timecode", 4.0)
    assert _file_second_at(ws, silent, 70.0) == pytest.approx(70.0 - 63.26, abs=0.045)
    ws = ProjectWorkspace.open(ws.path)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    assert all(not camera_syncs(ws.project, c) for c in ws.project.timeline.cameras)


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
    assert sync_cameras_from_sound(ws.path).by_timecode == ("Wide",)
    frame = float(1 / (counts or fps))
    assert _file_second_at(ws, silent, 70.0) == pytest.approx(70.0 - 63.26, abs=frame + 0.004)


def test_one_other_camera_gives_a_place_to_check(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The show doesn't use it before someone says so."""
    _in_place(ws, _clip(tmp_path, "Ann", 10.0), "Ann", 10.0)
    silent = _import(ws, _clip(tmp_path, "Wide", 63.24), "Wide")
    done = sync_cameras_from_sound(ws.path)
    assert (done.to_check, done.by_timecode, done.not_heard) == (("Wide",), (), ())
    project = ProjectWorkspace.open(ws.path).project
    assert SessionTimeline(project).eligible_cameras(70.0) == []
    row = list_cameras(project, ws.path.parent)[1].files[0]
    assert (row.synced, row.to_check, row.sync_method) == (False, True, "timecode")
    assert row.starts_at_sec == pytest.approx(63.24, abs=0.04)

    monkeypatch.setenv("PODCAST_VIDEO", "1")
    client, _ = _make_client(served_project=ws.path)
    ann, wide = client.get("/api/video/cameras").json()["cameras"]
    assert ann["media"][0]["start_to_check_sec"] is None
    assert wide["media"][0]["start_to_check_sec"] == pytest.approx(row.starts_at_sec)

    assert "Wide.mov  present  not in sync, may start at 63.240s by its timecode" in _cli(
        ws, "list"
    )
    _cli(ws, "sync", "--camera", silent, "--offset", "63.24")
    assert _label(ws, silent)[0] == "manual"
    assert _file_second_at(ws, silent, 70.0) == pytest.approx(6.76, abs=0.045)
    assert "by its timecode" not in _cli(ws, "list")


def test_what_the_command_line_says(ws: ProjectWorkspace, tmp_path: Path) -> None:
    _in_place(ws, _clip(tmp_path, "Ann", 10.0), "Ann", 10.0)
    _import(ws, _clip(tmp_path, "Wide", 63.24), "Wide")
    said = "May fit by timecode, see list, then set --offset to use it: Wide"
    assert said in _cli(ws, "sync")
    _in_place(ws, _clip(tmp_path, "Bob", 31.0), "Bob", 31.0)
    assert "In place by timecode, to about a frame: Wide" in _cli(ws, "sync")
    late = _clip(tmp_path, "Late", 80.0)
    said = _cli(ws, "import", str(late), "--track", "host", "--label", "Late", "--json")
    assert json.loads(said)["sound"]["by_timecode"] == ["Late"]


def test_an_import_puts_it_in_place_by_itself(ws: ProjectWorkspace, tmp_path: Path) -> None:
    _two_cameras(ws, tmp_path)
    paths = [_clip(tmp_path, "one", 50.0), _clip(tmp_path, "two", 90.0)]
    done = import_camera(
        ws.path, source_paths=paths, follows_track_id="host", label="Wide", storage_mode="reference"
    )
    assert done.sound is not None
    assert done.sound.by_timecode == ("one.mov of Wide", "two.mov of Wide")


def test_clocks_that_disagree_place_nothing(ws: ProjectWorkspace, tmp_path: Path) -> None:
    _in_place(ws, _clip(tmp_path, "Ann", 10.0), "Ann", 10.0)
    _in_place(ws, _clip(tmp_path, "Bob", 31.0, zero=NOON + 0.4), "Bob", 31.0)
    silent = _import(ws, _clip(tmp_path, "Wide", 63.0), "Wide")
    before = ProjectWorkspace.open(ws.path).project.model_dump()
    assert sync_cameras_from_sound(ws.path).not_heard == ("Wide",)
    assert ProjectWorkspace.open(ws.path).project.model_dump() == before
    assert _label(ws, silent)[0] != "timecode"


def test_a_clock_that_counts_only_while_recording_places_nothing(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    _two_cameras(ws, tmp_path)
    for n, code in enumerate(("00:00:00:00", "00:00:20:00")):
        _import(ws, _clip(tmp_path, f"wide{n}", None, timecode=code), f"Wide {n}")
    # Nor does one of a camera that is in place twice, with a pause that its clock doesn't have.
    paths = [
        _clip(tmp_path, f"part{n}", None, timecode=f"00:12:{at}:05")
        for n, at in enumerate(("10", "30", "50"))
    ]
    own = _import(ws, paths, "Own")
    for media, start in (("m1", 20.0), ("m2", 70.0)):
        now = ProjectWorkspace.open(ws.path)
        place_camera(now, camera_id=own, media_id=f"{own}_{media}", offset_sec=start)
    done = sync_cameras_from_sound(ws.path)
    assert done.not_heard == ("Wide 0", "Wide 1", "part2.mov of Own")


def test_a_file_from_outside_the_show_gets_no_place(ws: ProjectWorkspace, tmp_path: Path) -> None:
    _two_cameras(ws, tmp_path)
    _import(ws, _clip(tmp_path, "Morning", -7200.0), "Morning")
    assert sync_cameras_from_sound(ws.path).not_heard == ("Morning",)


def test_a_place_by_hand_or_by_sound_stays(ws: ProjectWorkspace, tmp_path: Path) -> None:
    _two_cameras(ws, tmp_path)
    typed = _in_place(ws, _clip(tmp_path, "Wide", 63.0), "Wide", 70.0)
    done = sync_cameras_from_sound(ws.path, camera_id=typed, remeasure=True)
    assert (done.by_timecode, done.to_check, done.not_heard) == ((), (), ("Wide",))
    assert _label(ws, typed)[0] == "manual"


def test_a_place_by_timecode_proves_no_other(ws: ProjectWorkspace, tmp_path: Path) -> None:
    """Two silent cameras beside one that has a place: neither of them confirms the other."""
    _in_place(ws, _clip(tmp_path, "Ann", 10.0), "Ann", 10.0)
    for name, start in (("Wide", 50.0), ("Close", 70.0)):
        _import(ws, _clip(tmp_path, name, start), name)
    for _ in range(2):
        assert sync_cameras_from_sound(ws.path).to_check == ("Wide", "Close")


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
    _in_place(ws, _clip(tmp_path, "Ann", 10.0), "Ann", 10.0)
    bob = import_camera(
        ws.path,
        source_paths=[_clip(tmp_path, "Bob", 31.0)],
        follows_track_id="guest",
        label="Bob",
        offset_sec=24.0,
    )
    assert bob.camera.lead_source_id == "guest"
    silent = _import(ws, _clip(tmp_path, "Wide", 63.24), "Wide")
    assert sync_cameras_from_sound(ws.path).by_timecode == ("Wide",)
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


def test_using_the_place_keeps_the_speed_of_the_clock(ws: ProjectWorkspace, tmp_path: Path) -> None:
    camera = _import(ws, _clip(tmp_path, "Wide", 30.0), "Wide")
    found = timecode_measurement(f"{camera}_m1", "lead", 0.0, 30.0, 40.0, sure=False)
    evidence = SyncEvidence(timecode=found)
    now = ProjectWorkspace.open(ws.path)
    sync_camera_to_track(now, camera_id=camera, media_id=f"{camera}_m1", evidence=evidence)
    project = ProjectWorkspace.open(ws.path).project
    row = list_cameras(project, ws.path.parent)[0].files[0]
    assert row.to_check and row.starts_at_sec is not None
    place_camera(ProjectWorkspace.open(ws.path), camera_id=camera, offset_sec=row.starts_at_sec)
    saved = ProjectWorkspace.open(ws.path).project.timeline.cameras[0].media[0].sync[0]
    assert (saved.method, saved.usable) == ("manual", True)
    assert saved.drift_ppm == pytest.approx(-40.0, abs=0.01)
