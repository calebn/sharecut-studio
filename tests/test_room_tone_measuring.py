"""A cut's preview and Approve wait for room tone still being measured (#4874)."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.engines import room_tone_pool
from podcast_mcp.engines.room_tone_pool import (
    MEASURING_RETRY_AFTER_SEC,
    RoomToneMeasuringError,
    await_room_tone_pools,
    require_room_tone_pools,
)
from podcast_mcp.gui.routes.deps import ERROR_CODE_HEADER
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.coded_error import guest_message_for_code
from test_room_tone import _host_audio, _noise
from test_room_tone import _project as _room_project


def _two_speakers(tmp_path: Path) -> EpisodeProject:
    return _room_project(tmp_path, host=_host_audio(), guest=_noise(-64.0, seed=2))


def _measured_later(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Scheduling marks the pools pending; setting the returned event lands them all."""
    landed = threading.Event()
    monkeypatch.setattr(room_tone_pool, "_stored_pool", lambda *_a: () if landed.is_set() else None)

    def schedule(project: EpisodeProject, track_ids) -> int:
        keys = [room_tone_pool._pool_key(project, track_id) for track_id in track_ids]
        with room_tone_pool._POOLS_LOCK:
            room_tone_pool._PENDING_POOLS.update(k for k in keys if k is not None)

        def land() -> None:
            landed.wait(30)
            with room_tone_pool._POOLS_DONE:
                room_tone_pool._PENDING_POOLS.difference_update(keys)
                room_tone_pool._POOLS_DONE.notify_all()

        threading.Thread(target=land, name="room-tone-pool-test", daemon=True).start()
        return len(keys)

    monkeypatch.setattr(room_tone_pool, "schedule_room_tone_pools", schedule)
    return landed


def test_with_every_pool_recorded_nothing_is_queued_or_waited_for(tmp_path, monkeypatch):
    project = _two_speakers(tmp_path)
    monkeypatch.setattr(room_tone_pool, "_stored_pool", lambda *_a: ())
    queued: list[list[str]] = []
    monkeypatch.setattr(
        room_tone_pool, "schedule_room_tone_pools", lambda _p, ids: queued.append(ids) or 0
    )

    assert await_room_tone_pools(project, wait_sec=5.0) == []
    require_room_tone_pools(project, wait_sec=0.0)
    assert queued == []


def test_a_missing_pool_is_measured_and_waited_for(tmp_path, monkeypatch):
    project = _two_speakers(tmp_path)
    landed = _measured_later(monkeypatch)

    assert set(await_room_tone_pools(project, wait_sec=0.0)) == {"host", "guest"}
    with pytest.raises(RoomToneMeasuringError) as raised:
        require_room_tone_pools(project, ["host"], wait_sec=0.05)
    assert raised.value.code == "room_tone_measuring"

    threading.Timer(0.2, landed.set).start()
    assert await_room_tone_pools(project, wait_sec=30.0) == []


def test_a_track_whose_pool_cannot_be_measured_is_not_waited_for(tmp_path, monkeypatch):
    project = _two_speakers(tmp_path)
    # The scheduler (stubbed here) queues nothing, as for a recording it cannot read.
    assert await_room_tone_pools(project, wait_sec=30.0) == []


def test_approve_refuses_while_room_tone_is_measured(tmp_path, monkeypatch):
    from pause_policy_public_helpers import workspace
    from podcast_mcp.services.document_sync.handlers.edits import (
        apply_suggested_actions,
        approve_edits,
    )

    project = _two_speakers(tmp_path)
    monkeypatch.setattr(room_tone_pool, "await_room_tone_pools", lambda *_a, **_k: ["host"])
    ws = workspace(project)

    with pytest.raises(RoomToneMeasuringError, match="Approve again"):
        approve_edits(ws, {"ids": ["any"]})
    with pytest.raises(RoomToneMeasuringError):
        apply_suggested_actions(ws, {"_boundary_intent": "programmatic"})


def test_the_preview_route_answers_measuring_with_a_retry(tmp_path, monkeypatch):
    from podcast_mcp.models import save_project

    path = save_project(EpisodeProject.create("measuring", str(tmp_path)))

    def measuring(*_args, **_kwargs):
        raise RoomToneMeasuringError("Measuring room tone…")

    # Raised inside the route's try, where the wait raises it.
    monkeypatch.setattr(
        "podcast_mcp.services.document.PlayService.pending_preview_cached_wav", measuring
    )
    res = TestClient(create_app()).get(
        "/api/pending-preview", params={"path": str(path), "edit_id": "e1"}
    )

    assert res.status_code == 503, res.text
    assert res.headers[ERROR_CODE_HEADER] == "room_tone_measuring"
    assert res.headers["Retry-After"] == str(MEASURING_RETRY_AFTER_SEC)
    assert res.json()["detail"] == "Measuring room tone…"


def test_guests_get_their_own_measuring_copy():
    assert "Try again in a moment" in guest_message_for_code("room_tone_measuring")


def test_approve_inside_the_lock_queues_nothing_and_refuses_only_a_pool_being_recorded(
    tmp_path, monkeypatch
):
    project = _two_speakers(tmp_path)
    queued: list[list[str]] = []
    monkeypatch.setattr(
        room_tone_pool, "schedule_room_tone_pools", lambda _p, ids: queued.append(ids) or 0
    )
    require_room_tone_pools(project, wait_sec=0.0, schedule=False)
    assert queued == []

    key = room_tone_pool._pool_key(project, "host")
    with room_tone_pool._POOLS_LOCK:
        room_tone_pool._PENDING_POOLS.add(key)
    with pytest.raises(RoomToneMeasuringError):
        require_room_tone_pools(project, wait_sec=0.0, schedule=False)
    assert queued == []


def test_a_host_approve_refused_while_measuring_carries_the_code(tmp_path, monkeypatch):
    from podcast_mcp.models import save_project
    from podcast_mcp.services.document import EditService

    def measuring(*_args, **_kwargs):
        raise RoomToneMeasuringError(
            "Measuring room tone for this episode. Approve again in a moment."
        )

    monkeypatch.setattr(EditService, "approve", measuring)
    path = save_project(EpisodeProject.create("measuring", str(tmp_path)))
    res = TestClient(create_app(), raise_server_exceptions=False).post(
        "/api/document/command",
        params={"path": str(path)},
        json={
            "type": "ApproveEdits",
            "payload": {"ids": ["x"]},
            "client_id": "c1",
            "client_seq": 1,
            "role": "viewer",
        },
    )

    assert res.status_code == 503, res.text
    assert res.headers[ERROR_CODE_HEADER] == "room_tone_measuring"
    assert "Approve again in a moment" in res.json()["detail"]


@pytest.mark.parametrize(("query", "short"), [({}, False), ({"client_retries": "true"}, True)])
def test_only_a_client_that_retries_is_refused_quickly(tmp_path, monkeypatch, query, short):
    from podcast_mcp.models import save_project

    waits: list[float] = []

    def measuring(_project, *_args, wait_sec: float, **_kwargs):
        waits.append(wait_sec)
        return ["host"]

    monkeypatch.setattr(room_tone_pool, "await_room_tone_pools", measuring)
    path = save_project(EpisodeProject.create("measuring", str(tmp_path)))
    res = TestClient(create_app()).post(
        "/api/document/command",
        params={"path": str(path), **query},
        json={
            "type": "ApproveEdits",
            "payload": {"ids": ["x"]},
            "client_id": "c1",
            "client_seq": 1,
            "role": "viewer",
        },
    )

    assert res.status_code == 503, res.text
    expected = (
        room_tone_pool.APPROVE_POOL_RETRYING_WAIT_SEC
        if short
        else room_tone_pool.APPROVE_POOL_WAIT_SEC
    )
    assert waits[0] == expected


def test_the_guest_command_route_hands_on_that_its_client_retries(monkeypatch):
    from podcast_mcp.gui.routes import review_share

    seen: list[bool] = []
    monkeypatch.setattr(review_share, "_check_token", lambda _t: None)
    monkeypatch.setattr(review_share, "_rate_limit", lambda *_a: None)
    monkeypatch.setattr(review_share, "require_share_cap", lambda *_a: ({}, None))

    def submit(_row, _ws, _body, *, deps, client_retries):
        seen.append(client_retries)
        return {}

    monkeypatch.setattr(review_share, "submit_guest_document_command", submit)
    client = TestClient(create_app(), raise_server_exceptions=False)
    body = {"type": "ApproveEdits", "payload": {"ids": ["x"]}, "client_id": "c", "client_seq": 1}
    for query in ({}, {"client_retries": "true"}):
        client.post("/api/review/tok/daw/document/command", params=query, json=body)

    assert seen == [False, True]
