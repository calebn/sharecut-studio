"""Guest video is received and saved while a take runs, and the project is left alone (#6521)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tests.test_record_video_landing_worker import World, _consent_at, world

from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.record import video_landing_cycle as cycle_mod
from podcast_mcp.services.record import video_live_pace
from podcast_mcp.services.record.video_call_health import CallGovernor
from podcast_mcp.services.record.video_segment_store import VideoSegmentKey, VideoSegmentState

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
