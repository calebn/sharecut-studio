"""A camera file that a tool changed where it is goes on with its sync and shots (#6034)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from tests.test_camera_cli import _cli, _in, _tool
from tests.test_camera_sound_sync import FFMPEG, _camera, _file_second_at, ws
from tests.test_video_ingest_routes import _make_client
from tests.test_video_render_service import _HW_PROBE, _fake_runner
from tests.test_video_sound_sync import heard, lead_part

from podcast_mcp.models.video import VideoStreamInfo
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.media.camera_use_changed import _other_recording
from podcast_mcp.services.media.video_render import render_project_video

__all__ = ["ws"]


def _retag(path: Path, *args: str) -> None:
    """Write *path* again as a tool does that gives it a title."""
    out = path.with_name("out.mov")
    argv = [FFMPEG, "-v", "error", "-y", "-i", str(path), "-map", "0", "-c", "copy"]
    subprocess.run([*argv, "-metadata", "title=Episode 12", *args, str(out)], check=True)
    out.replace(path)


def _state(ws: ProjectWorkspace) -> str:
    return _tool(ws)["cameras"][0]["files"][0]["state"]


@pytest.mark.parametrize("clock", [0.0, 5.0])
def test_a_retitled_file_keeps_its_sync(ws: ProjectWorkspace, tmp_path: Path, clock: float) -> None:
    clip = _camera(tmp_path / "ann.mov", heard(lead_part(10.0, 60.0)), clock=clock)
    done = _in(ws, clip)
    camera, media = done["camera_id"], done["media"][0]["media_id"]
    before = _file_second_at(ws, camera, 30.0)
    ask = ("relink", "--camera", camera, "--file", media, "--use-changed")
    assert "nothing to change" in _cli(ws, *ask, exit_code=1)

    _retag(clip)  # sets the clock of a file back to 0 too
    assert _state(ws) == "changed"
    _cli(ws, *ask)

    assert _state(ws) == "present"
    assert _file_second_at(ws, camera, 30.0) == pytest.approx(before, abs=0.05)
    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ProjectWorkspace.open(ws.path)).undo()
    assert _state(ws) == "changed"
    _cli(ws, *ask[:-1], exit_code=2)


def test_an_export_after_use_changed_draws_the_new_file_again(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    clip = _camera(tmp_path / "ann.mov", heard(lead_part(10.0, 60.0)))
    done = _in(ws, clip)

    def export() -> tuple[int, int]:
        out = render_project_video(
            ProjectWorkspace.open(ws.path), probe=_HW_PROBE, runner=_fake_runner([])
        )
        return out.chunks_rendered, out.total_chunks

    made, total = export()
    assert made == total
    assert export() == (0, total)

    _retag(clip)
    file = done["media"][0]["media_id"]
    _cli(ws, "relink", "--camera", done["camera_id"], "--file", file, "--use-changed")

    assert export() == (total, total)


def test_another_recording_is_refused(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip = _camera(tmp_path / "ann.mov", heard(lead_part(10.0, 60.0)))
    done = _in(ws, clip)
    _retag(clip, "-t", "40")
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    client, _app = _make_client(served_project=ws.path)
    answer = client.post(
        f"/api/video/cameras/{done['camera_id']}/relink/run",
        json={"media_id": done["media"][0]["media_id"]},
    )
    assert answer.status_code == 400
    assert "another recording" in answer.json()["detail"]
    assert str(tmp_path) not in answer.text
    assert _state(ws) == "changed"


def test_a_file_that_can_not_keep_its_place_is_refused(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    clip = _camera(tmp_path / "ann.mov", heard(lead_part(10.0, 60.0)))
    other = _camera(tmp_path / "bob.mov", heard(lead_part(30.0, 80.0)))
    done = _in(ws, clip)
    _in(ws, other)
    file = done["media"][0]["media_id"]
    ask = ("relink", "--camera", done["camera_id"], "--file", file, "--use-changed")

    whole = clip.read_bytes()
    _retag(clip, "-an")
    assert "lost its sound" in _cli(ws, *ask, exit_code=1)
    clip.write_bytes(other.read_bytes())
    assert "is already in" in _cli(ws, *ask, exit_code=1)
    clip.write_bytes(whole)
    assert _state(ws) == "present"


def _info(**now: object) -> VideoStreamInfo:
    shown = {"codec": "h264", "width": 1920, "height": 1080, "fps_num": 2, "duration_sec": 50.0}
    return VideoStreamInfo.model_validate({**shown, **now})


@pytest.mark.parametrize(
    ("now", "other"),
    [
        ({"duration_sec": 50.05}, False),
        ({"duration_sec": 49.5}, True),  # one frame at 2 a second, and half a second off
        ({"width": 960, "height": 540}, False),
        ({"rotation": 90}, True),
        ({"timecode": "10:00:30:00"}, True),
        ({"timecode": None}, False),
    ],
)
def test_what_tells_another_recording(now: dict[str, object], other: bool) -> None:
    assert _other_recording(_info(timecode="10:00:00:00"), _info(**now)) is other


def test_two_cameras_that_share_a_file_both_go_on(ws: ProjectWorkspace, tmp_path: Path) -> None:
    clip = _camera(tmp_path / "both.mov", heard(lead_part(10.0, 60.0)))
    cameras = [_in(ws, clip), _in(ws, clip, "--label", "Bob")]
    _retag(clip)
    for done in cameras:
        file = done["media"][0]["media_id"]
        _cli(ws, "relink", "--camera", done["camera_id"], "--file", file, "--use-changed")
    states = [row["files"][0]["state"] for row in _tool(ws)["cameras"]]
    assert states == ["present", "present"]


def test_a_recording_from_the_room_may_be_a_little_off_the_length_its_device_gave() -> None:
    assert not _other_recording(_info(), _info(duration_sec=49.7), room=True)
    assert _other_recording(_info(), _info(duration_sec=49.0), room=True)
