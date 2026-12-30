"""What the live recording keeps of the disk while a take runs (#6521)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from tests.test_record_video_peer_upload import PAYLOAD, put, tickets
from tests.video_guest_fixtures import VideoRoom, video_room

from podcast_mcp.gui.routes import record_video_upload as route
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import DISK_RESERVE_BYTES
from podcast_mcp.services.record import video_live_floor as floor
from podcast_mcp.services.record import video_peer_part
from podcast_mcp.services.remote_mcp.limits import reset_host_limiters_for_tests


@contextmanager
def room_of(
    project: Path, wav: Path, monkeypatch: pytest.MonkeyPatch, *, stop: bool
) -> Iterator[VideoRoom]:
    with video_room(project, wav, monkeypatch, guests=2, stop=stop) as built:
        yield built


def reserve(room: VideoRoom) -> int:
    return floor.disk_reserve_bytes(ProjectWorkspace.open(room.ws.path).project)


def test_a_stopped_room_keeps_the_usual_reserve(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with room_of(minimal_project, sample_wav, monkeypatch, stop=True) as room:
        assert reserve(room) == DISK_RESERVE_BYTES


def test_a_take_keeps_an_hour_of_everyones_audio_and_the_hosts_camera(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with room_of(minimal_project, sample_wav, monkeypatch, stop=False) as room:
        workspace = ProjectWorkspace.open(room.ws.path).project.workspace_path()
        # Host and two guests, 96 kB/s each, three times over, for an hour.
        audio = 3 * 96_000 * 3 * 3600
        assert reserve(room) == DISK_RESERVE_BYTES + audio
        monkeypatch.setattr(floor.time, "monotonic", lambda: 1000.0)
        for second in range(30):
            floor.note_camera_bytes(workspace, 500_000, now=971.0 + second)
        camera = floor.camera_bytes_per_sec(workspace)
        assert camera == pytest.approx(500_000 * 30 / 29)
        assert reserve(room) == DISK_RESERVE_BYTES + int(3600 * (3 * 96_000 * 3 + camera))


def test_a_part_that_would_eat_into_a_takes_room_is_disk_full(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_host_limiters_for_tests()
    with room_of(minimal_project, sample_wav, monkeypatch, stop=False) as room:
        monkeypatch.setattr(route, "_store_client", lambda: None)
        ticket = tickets(room.presign(PAYLOAD, parts=True))[1]
        # The part, the segment's copy as it lands, and what a take keeps free.
        enough = 2 * len(PAYLOAD) + reserve(room)
        assert reserve(room) > DISK_RESERVE_BYTES
        monkeypatch.setattr(video_peer_part, "free_disk_bytes", lambda _path: enough - 1)
        refused = put(room, ticket, PAYLOAD)
        assert (refused.status_code, refused.headers["x-sharecut-error-code"]) == (507, "disk_full")
        monkeypatch.setattr(video_peer_part, "free_disk_bytes", lambda _path: enough)
        assert put(room, ticket, PAYLOAD).status_code == 200


def test_the_camera_rate_forgets_what_is_old(tmp_path: Path) -> None:
    floor.note_camera_bytes(tmp_path, 1_000_000, now=10.0)
    assert floor.camera_bytes_per_sec(tmp_path, now=11.0) == 200_000.0
    assert floor.camera_bytes_per_sec(tmp_path, now=10.0 + floor.CAMERA_WINDOW_SEC + 1) == 0.0
