"""Guest video is received and saved while a take runs, and the project is left alone (#6521)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from tests.fake_s3_server import put_url
from tests.test_record_video_landing_worker import World, _cmd, _consent_at, world
from tests.video_guest_fixtures import MIB, padded_mp4, pieces, sha, video_room

from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.record import (
    GuestVideoPresign,
    VideoLandingWorker,
    presign_guest_video,
    room_clock,
    video_live_pace,
)
from podcast_mcp.services.record import video_landing_cycle as cycle_mod
from podcast_mcp.services.record.video_call_health import CallGovernor
from podcast_mcp.services.record.video_peer_part import open_peer_part
from podcast_mcp.services.record.video_segment_store import VideoSegmentKey, VideoSegmentState
from podcast_mcp.services.record.video_upload_caps import VIDEO_PART_BYTES
from podcast_mcp.util.object_store import part_checksum_b64

__all__ = ["world"]

_S = VideoSegmentState


def held(world: World, key: VideoSegmentKey) -> tuple[_S, str | None]:
    row = world.get(key)
    return row.state, row.reason


def live(world: World, *, take: int = 0) -> None:
    """A take that has run for a minute."""
    world.start_take()
    world.wall += 60_000


def settle(world: World) -> None:
    """Past the margin a row must have before it is taken, and past any backoff."""
    world.clock.advance(3600)


class Counting:
    def __init__(self, client: Any) -> None:
        self.client = client
        self.reads: list[str] = []

    def get_range(self, object_key: str, *args: Any, **kwargs: Any) -> Any:
        self.reads.append(object_key)
        return self.client.get_range(object_key, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.client, name)


def test_a_finished_segment_of_the_running_take_is_saved_and_lands_after_stop(
    world: World,
) -> None:
    live(world)
    world.ack_audio(0, ((0, 0, 4.0),))
    key = world.row(0, 0, world.mp4(2.0))
    object_key = world.get(key).object_key
    settle(world)
    worker = world.worker()
    world.drain(worker)
    row = world.get(key)
    assert (row.state, row.reason) == (_S.STAGED, None)
    assert (Path(world.project().workspace_dir) / row.relpath).is_file()
    assert world.client.head_object(object_key) is None
    assert world.media() == []
    world.stop_take()
    world.land_audio()
    settle(world)
    world.drain(worker)
    assert world.get(key).state is _S.LANDED


def test_receiving_during_a_take_leaves_the_project_and_its_history_as_they_were(
    world: World,
) -> None:
    world.take(0)
    world.land_audio()
    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ProjectWorkspace.open(world.path)).undo()
    live(world)
    key = world.row(1, 0, world.mp4(2.0))
    settle(world)
    workspace = Path(world.project().workspace_dir)

    def files() -> dict[str, bytes]:
        found = [world.path, *workspace.glob("history/**/*")]
        return {str(p): p.read_bytes() for p in found if p.is_file()}

    before = files()
    assert len(before) > 1
    world.drain(world.worker())
    assert world.get(key).state is _S.STAGED
    assert files() == before
    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ProjectWorkspace.open(world.path)).redo()
    assert files() != before


def test_time_not_agreed_to_waits_mid_take_and_is_refused_only_after_stop(world: World) -> None:
    live(world)
    _consent_at(world, False, -30_000)
    agreed = world.row(0, 0, world.mp4(2.0))
    declined = world.row(0, 1, world.mp4(3.0), start=45.0, duration=3.0)
    object_key = world.get(declined).object_key
    settle(world)
    worker = world.worker()
    world.drain(worker)
    assert held(world, agreed)[0] is _S.STAGED
    assert held(world, declined) == (_S.UPLOADED, "take_open")
    assert world.client.head_object(object_key) is not None
    assert not world.get(declined).purge_owed
    world.stop_take()
    world.drain(worker)
    assert held(world, declined) == (_S.REFUSED, "consent_withdrawn")


def test_a_saved_file_lands_though_the_clock_was_set_back_before_a_removal(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.wall = world.clock() // 1_000_000 - 90_000
    live(world)
    world.ack_audio(0, ((0, 0, 4.0),))
    key = world.row(0, 0, world.mp4(2.0))
    settle(world)
    worker = world.worker()
    world.drain(worker)
    assert held(world, key)[0] is _S.STAGED
    monkeypatch.setattr(room_clock, "_wall_ns", lambda: time.time_ns() - 3600 * 10**9)
    _consent_at(world, False, -5_000)
    removal = _cmd("RemoveParticipant", payload={"participant_id": world.guest})
    world.svc.submit(removal, now_wall_ms=world.wall)
    world.stop_take()
    world.land_audio()
    settle(world)
    world.drain(worker)
    assert held(world, key) == (_S.LANDED, None)


def test_a_segment_longer_than_it_said_waits_without_being_fetched_again(world: World) -> None:
    world.start_take()

    # It says it was over after 2 s, and holds 30 s: more than the take has run.
    def at(seconds: float) -> None:
        """The host's clock, that many seconds after Start."""
        world.clock.now = int((world.wall + seconds * 1000) * 10**6)

    at(2)
    key = world.row(0, 0, world.mp4(30.0))
    object_key = world.get(key).object_key
    counting = Counting(world.client)
    world.client = counting

    at(12)
    worker = world.worker()
    world.drain(worker)
    assert held(world, key) == (_S.UPLOADED, "take_open")
    fetched = counting.reads.count(object_key)
    assert fetched > 0
    world.drain(worker)
    assert counting.reads.count(object_key) == fetched
    at(60)
    world.drain(worker)
    assert held(world, key)[0] is _S.STAGED
    assert counting.reads.count(object_key) == fetched


def test_mid_take_a_whole_upload_is_completed_and_nothing_is_expired(world: World) -> None:
    live(world)
    whole = world.row(0, 0, world.mp4(2.0), state=_S.OPEN)
    old = world.row(0, 1, world.mp4(3.0), state=_S.OPEN, upload=False, age_s=4 * 86_400)
    settle(world)
    worker = world.worker()
    world.drain(worker)
    assert held(world, whole)[0] is _S.STAGED
    assert held(world, old)[0] is _S.OPEN
    world.stop_take()
    settle(world)
    world.drain(worker)
    assert held(world, old)[0] is _S.EXPIRED


def test_the_oldest_is_fetched_first_but_people_take_turns(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    live(world)
    first = world.guest
    for n in (0, 1):
        world.row(0, n, world.mp4(2.0), start=2.0 * n)
    world.guest = "p_second"
    world.row(0, 0, world.mp4(2.0))
    order: list[tuple[str, int]] = []

    def fetching(cycle: Any, row: Any) -> bool:
        order.append((row.participant_id, row.segment_index))
        cycle._mem.last_person = row.participant_id
        cycle.store().transition(row.key, row.sha256, _S.UPLOADED, _S.FAILED, reason="not_video")
        return True

    monkeypatch.setattr(cycle_mod.VideoLandingCycle, "_stage_row", fetching)
    settle(world)
    world.drain(world.worker())
    assert order == [(first, 0), ("p_second", 0), (first, 1)]


def test_while_a_take_runs_a_download_takes_its_rate_from_the_call(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    live(world)
    key = world.row(0, 0, world.mp4(2.0))
    governor = CallGovernor()
    taken: list[int] = []
    monkeypatch.setattr(governor, "took", taken.append)
    monkeypatch.setattr(cycle_mod, "call_governor", lambda _root: governor)
    settle(world)
    world.drain(world.worker())
    assert held(world, key)[0] is _S.STAGED
    assert sum(taken) == world.get(key).declared_bytes


def test_a_download_that_would_eat_the_takes_room_is_dropped_and_waits(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    live(world)
    key = world.row(0, 0, world.mp4(2.0))
    looked: list[Path] = []

    def filling(path: Path) -> int:
        looked.append(path)
        return 0

    monkeypatch.setattr(video_live_pace, "CHECK_BYTES", 1)
    monkeypatch.setattr(cycle_mod, "free_disk_bytes", filling)
    settle(world)
    world.drain(world.worker())
    assert looked
    assert held(world, key) == (_S.UPLOADED, "disk_full")
    staging = Path(world.project().workspace_dir) / "artifacts/record/video_direct_staging"
    assert [p.name for p in staging.iterdir()] == []


@pytest.mark.parametrize("mode", ["direct", "peer"])
def test_mid_take_an_upload_of_an_open_segment_is_left_to_grow(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    full = padded_mp4(tmp_workspace, 20 * MIB)
    first, _last = pieces(full)
    with video_room(minimal_project, sample_wav, monkeypatch, stop=False) as room:
        bucket = Counting(room.client) if mode == "direct" else None

        def presign(declared: int, sha256: str | None, parts: list[bytes]) -> Any:
            digests = tuple((n, part_checksum_b64("sha256", p)) for n, p in enumerate(parts, 1))
            request = GuestVideoPresign(0, 0, sha256, declared, 0.0, 2.0, "720p30", digests)
            return presign_guest_video(
                ProjectWorkspace.open(room.ws.path),
                room.client if bucket else None,
                session_id=room.sid,
                participant_id=room.guests[0].pid,
                request=request,
                put_allowed=lambda _url, _header: "ok",
                host_takes_it=bucket is None,
            )

        def send(target: Any) -> None:
            for part in target.parts:
                start = (part.n - 1) * VIDEO_PART_BYTES
                piece = full[start : start + part.content_length]
                if bucket:
                    assert put_url(part.url, piece, part.headers) == 200
                    continue
                ws = ProjectWorkspace.open(room.ws.path)
                with open_peer_part(ws, part.ticket, body_bytes=len(piece)) as writer:
                    writer.write(piece)
                    writer.finish()

        def drain() -> None:
            # A new worker each time: its first pass also sweeps what no row names.
            days = 4 * 86_400 * 10**9
            worker = VideoLandingWorker(
                lambda: room.ws.path,
                client_factory=lambda: bucket,
                clock=lambda: time.time_ns() + days,
            )
            while worker.process_once():
                pass

        send(presign(VIDEO_PART_BYTES, None, [first]))
        drain()
        row = room.row()
        assert (row.state, row.sha256, row.purge_owed) == (_S.OPEN, "", False)
        assert bucket is None or bucket.reads == []
        staging = Path(room.ws.project.workspace_dir) / "artifacts/record/video_direct_staging"
        assert not staging.exists() or not list(staging.iterdir())
        sealed = presign(len(full), sha(full), pieces(full))
        assert sealed.uploaded == (1,)
        send(sealed)
        drain()
        row = room.row()
        assert (row.state, row.reason) == (_S.STAGED, None)
        assert row.object_key.endswith("-open.mp4")
        assert (Path(room.ws.project.workspace_dir) / row.relpath).read_bytes() == full
