"""Deterministic barrier tests for WorkspaceQuiescenceCoordinator and local resource drain (#5246)."""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import struct
import threading
import time
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from actors import HOST_PERSON
from podcast_mcp.edits import verdict_cache
from podcast_mcp.engines import room_tone_pool
from podcast_mcp.gui.routes import handoff
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject, MediaAsset, Track, TrackRole, save_project
from podcast_mcp.services.app import (
    ProjectWorkspace,
    QuiesceOutcome,
    QuiesceRefused,
    QuiesceState,
    WorkspaceGeneration,
    WorkspaceQuiescenceCoordinator,
    WorkspaceQuiescingError,
    get_quiescence_coordinator,
    normalize_workspace_path,
    studio_host_path,
)
from podcast_mcp.services.app.move_project import _refuse_if_busy
from podcast_mcp.services.collaboration.review_shares import (
    RecordShareTarget,
    create_share,
    revoke_share,
)
from podcast_mcp.services.collaboration.share_registry import RECORD_REVIEW_VERSION_SENTINEL
from podcast_mcp.services.document import (
    EditService,
    approval_warm,
    cross_process_bridge,
    queue_room_tone_pools,
    warm_in_background,
)
from podcast_mcp.services.document.cross_process_sync import (
    CrossProcessBridge,
    CrossProcessWatcher,
    _Plane,
)
from podcast_mcp.services.document_sync import (
    DocumentCommand,
    DocumentSyncService,
    document_db_path,
)
from podcast_mcp.services.record.service import (
    RecordSessionService,
    begin_record_session,
    claim_connection,
    connection_holds,
    record_hub_key,
    reset_record_runtime_for_tests,
)
from podcast_mcp.services.session_sync import (
    SessionSyncService,
    cached_sync_store,
    get_hub,
    pin_cached_stores,
    sync_db_path,
)
from podcast_mcp.services.session_sync import store_cache as session_log
from podcast_mcp.util.workspace_admission import capture_workspace, exclusive_relocation

_BARRIER_WAIT_SEC = 10.0


@pytest.fixture(autouse=True)
def _reset_quiescence_state():
    get_quiescence_coordinator().reset_for_tests()
    yield
    get_quiescence_coordinator().reset_for_tests()
    cross_process_bridge().stop_all()
    reset_record_runtime_for_tests()


def _write_tone(path: Path) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(48000)
        out.writeframes(struct.pack("<h", 1200) * 4800)
    return path.read_bytes()


def _make_episode(root: Path, name: str = "ep") -> Path:
    folder = root / name
    wav_path = folder / "raw" / "host.wav"
    _write_tone(wav_path)
    project = EpisodeProject.create(name, str(folder))
    project.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=0.1, sample_rate=48000, channels=1),
        )
    )
    project.ensure_dirs()
    return save_project(project).resolve()


class _BarrierParticipant:
    """Participant that signals when drain begins and waits on an event."""

    def __init__(
        self,
        participant_id: str,
        *,
        on_request: Callable[[WorkspaceGeneration], None] | None = None,
        release_event: threading.Event | None = None,
    ) -> None:
        self._id = participant_id
        self._on_request = on_request
        self._release = release_event
        self.requested = threading.Event()
        self.seen_tokens: list[WorkspaceGeneration] = []

    @property
    def participant_id(self) -> str:
        return self._id

    def request_drain(self, token: WorkspaceGeneration, deadline: float) -> None:
        del deadline
        self.seen_tokens.append(token)
        if self._on_request is not None:
            self._on_request(token)
        self.requested.set()

    def wait_drained(self, token: WorkspaceGeneration, deadline: float) -> bool:
        del token
        if self._release is None:
            return True
        remaining = max(0.0, deadline - time.monotonic())
        return self._release.wait(timeout=remaining)


def _sqlite_integrity_ok(db_path: Path) -> None:
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Test 1: Barrier-paused SQLite store op
# ---------------------------------------------------------------------------


def test_quiesce_waits_for_barrier_paused_sqlite_op_and_rejects_new_opens(tmp_path: Path) -> None:
    ep = _make_episode(tmp_path)
    ws_dir = ep.parent
    project = ProjectWorkspace.open(ep).project
    store = cached_sync_store(sync_db_path(project))
    coord = WorkspaceQuiescenceCoordinator()

    op_entered = threading.Event()
    op_release = threading.Event()
    op_result: dict[str, Any] = {}
    op_errors: list[BaseException] = []

    def run_store_write() -> None:
        def apply_fn(snap: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
            op_entered.set()
            assert op_release.wait(_BARRIER_WAIT_SEC)
            return {**snap, "last_cmd": row["command_id"]}

        try:
            row, snap, _idem = store.append_and_apply(
                command_id="cmd-in-flight",
                client_id="client-1",
                client_seq=1,
                role="host",
                type="SetPlayhead",
                payload={"playhead_sec": 4.25},
                causation_id=None,
                apply_fn=apply_fn,
                empty_snap_fn=lambda: {},
            )
            op_result["row"] = row
            op_result["snap"] = snap
        except BaseException as exc:  # pragma: no cover - asserted empty
            op_errors.append(exc)

    write_thread = threading.Thread(target=run_store_write, name="test-sqlite-op")
    drain_thread = None
    reg = None
    try:
        write_thread.start()
        assert op_entered.wait(_BARRIER_WAIT_SEC)

        drain_started = threading.Event()
        signal_participant = _BarrierParticipant(
            "drain-marker", on_request=lambda _t: drain_started.set()
        )
        reg = coord.register_participant(ws_dir, signal_participant)

        quiesced_box: list[Any] = []
        drain_errors: list[BaseException] = []

        def run_drain() -> None:
            try:
                quiesced_box.append(coord.prepare_and_drain(ws_dir, timeout_sec=_BARRIER_WAIT_SEC))
            except BaseException as exc:  # pragma: no cover - asserted empty
                drain_errors.append(exc)

        drain_thread = threading.Thread(target=run_drain, name="test-quiesce-drain")
        drain_thread.start()
        assert drain_started.wait(_BARRIER_WAIT_SEC)

        # Drain must wait while the SQLite transaction is in flight; connection stays open.
        assert coord.state_of(ws_dir) == QuiesceState.DRAINING
        assert drain_thread.is_alive()
        assert store._connection_finalizer.alive

        # Concurrent store opens and pins must fail with retryable WorkspaceQuiescingError.
        with pytest.raises(WorkspaceQuiescingError) as open_exc:
            cached_sync_store(document_db_path(project))
        assert open_exc.value.code == "project_busy"
        assert open_exc.value.retryable is True

        with pytest.raises(WorkspaceQuiescingError) as pin_exc:
            pin_cached_stores((sync_db_path(project),))
        assert pin_exc.value.code == "project_busy"
        assert pin_exc.value.retryable is True

        # Release the SQLite barrier: op commits without ProgrammingError, then drain closes handles.
        op_release.set()
        write_thread.join(_BARRIER_WAIT_SEC)
        drain_thread.join(_BARRIER_WAIT_SEC)
    finally:
        op_release.set()
        if write_thread.ident is not None:
            write_thread.join(_BARRIER_WAIT_SEC)
        if drain_thread is not None and drain_thread.ident is not None:
            drain_thread.join(_BARRIER_WAIT_SEC)
        if reg is not None:
            reg.unregister()

    assert not write_thread.is_alive()
    assert not drain_thread.is_alive()
    assert op_errors == []
    assert drain_errors == []
    assert op_result["row"]["server_seq"] == 1
    assert op_result["snap"]["last_cmd"] == "cmd-in-flight"

    quiesced = quiesced_box[0]
    assert quiesced.state == QuiesceState.DRAINED
    assert not store._connection_finalizer.alive

    # Reopen on resumed generation and verify the committed row survived cleanly.
    resumed_gen = quiesced.resume_original()
    assert resumed_gen == 2
    reopened = cached_sync_store(sync_db_path(project))
    assert reopened is not store
    snap = reopened.get_snapshot()
    assert snap is not None and snap["last_cmd"] == "cmd-in-flight"


# ---------------------------------------------------------------------------
# Test 2: Barrier-paused CrossProcessWatcher tick
# ---------------------------------------------------------------------------


def test_quiesce_waits_for_barrier_paused_cross_process_watcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ep = _make_episode(tmp_path)
    ws_dir = ep.parent
    ws = ProjectWorkspace.open(ep)
    bridge = cross_process_bridge()
    monkeypatch.setattr(bridge, "_interval", 0.001)
    coord = WorkspaceQuiescenceCoordinator()

    hub = get_hub()
    loop = asyncio.new_event_loop()
    q = hub.subscribe(str(ws.project.workspace_path()), loop)
    in_tick = threading.Event()
    release_tick = threading.Event()
    lease = bridge.acquire(ws)
    try:
        watcher = lease._watcher
        assert watcher is not None
        real_read = watcher.planes[0].read_seq

        def paused_read() -> int | None:
            if not in_tick.is_set():
                in_tick.set()
                assert release_tick.wait(_BARRIER_WAIT_SEC)
            return real_read()

        watcher.planes[0].read_seq = paused_read
        assert in_tick.wait(_BARRIER_WAIT_SEC)
        # Drop hub subscriber so only the watcher's own pin remains.
        hub.unsubscribe(str(ws.project.workspace_path()), q)

        drain_started = threading.Event()
        reg = coord.register_participant(
            ws_dir, _BarrierParticipant("watcher-marker", on_request=lambda _t: drain_started.set())
        )
        quiesced_box: list[Any] = []
        drain_errors: list[BaseException] = []

        def run_drain() -> None:
            try:
                quiesced_box.append(coord.prepare_and_drain(ws_dir, timeout_sec=_BARRIER_WAIT_SEC))
            except BaseException as exc:  # pragma: no cover
                drain_errors.append(exc)

        drain_thread = threading.Thread(target=run_drain, name="test-watcher-drain")
        try:
            drain_thread.start()
            assert drain_started.wait(_BARRIER_WAIT_SEC)

            # Watcher is still mid-tick: thread alive, drain waiting, new acquire refused cleanly.
            assert watcher.is_alive()
            assert drain_thread.is_alive()
            refused_lease = bridge.acquire(ws)
            assert refused_lease._watcher is None

            # Release tick barrier: watcher exits cleanly, pin released, no leaked pins.
            release_tick.set()
            drain_thread.join(_BARRIER_WAIT_SEC)
        finally:
            release_tick.set()
            if drain_thread.ident is not None:
                drain_thread.join(_BARRIER_WAIT_SEC)
            reg.unregister()

        assert not drain_thread.is_alive()
        assert drain_errors == []
        quiesced = quiesced_box[0]
        assert quiesced.state == QuiesceState.DRAINED
        assert not watcher.is_alive()
        assert not bridge.watching(str(ws_dir))
        assert watcher._document is None

        norm_ws = normalize_workspace_path(ws_dir)
        with session_log._STORE_CACHE_LOCK:
            leaked_pins = [
                p
                for p in session_log._PINNED_STORES
                if normalize_workspace_path(p).is_relative_to(norm_ws)
            ]
        assert leaked_pins == []

        # Retiring or draining must never trigger a late old-path mkdir via acquire.
        session_dir = ws_dir / "artifacts" / "session"
        if session_dir.exists():
            for child in list(session_dir.glob("*")):
                child.unlink()
            session_dir.rmdir()
        assert bridge.acquire(ws)._watcher is None
        assert not session_dir.exists()
        quiesced.abort()
    finally:
        release_tick.set()
        hub.unsubscribe(str(ws.project.workspace_path()), q)
        lease.release()
        loop.close()


def test_quiesce_watcher_timeout_does_not_leak_pin_when_tick_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ep = _make_episode(tmp_path)
    ws_dir = ep.parent
    ws = ProjectWorkspace.open(ep)
    bridge = cross_process_bridge()
    monkeypatch.setattr(bridge, "_interval", 0.001)
    coord = WorkspaceQuiescenceCoordinator()

    hub = get_hub()
    loop = asyncio.new_event_loop()
    q = hub.subscribe(str(ws.project.workspace_path()), loop)
    in_tick = threading.Event()
    release_tick = threading.Event()
    lease = bridge.acquire(ws)
    try:
        watcher = lease._watcher
        assert watcher is not None
        real_read = watcher.planes[0].read_seq

        def paused_read() -> int | None:
            if not in_tick.is_set():
                in_tick.set()
                assert release_tick.wait(_BARRIER_WAIT_SEC)
            return real_read()

        watcher.planes[0].read_seq = paused_read
        assert in_tick.wait(_BARRIER_WAIT_SEC)
        hub.unsubscribe(str(ws.project.workspace_path()), q)

        with pytest.raises(QuiesceRefused) as exc_info:
            coord.prepare_and_drain(ws_dir, timeout_sec=0.02)
        assert exc_info.value.outcome == QuiesceOutcome.TIMED_OUT
        assert watcher.is_alive()

        release_tick.set()
        watcher.join(_BARRIER_WAIT_SEC)
        assert not watcher.is_alive()

        norm_ws = normalize_workspace_path(ws_dir)
        with session_log._STORE_CACHE_LOCK:
            leaked_pins = [
                p
                for p in session_log._PINNED_STORES
                if normalize_workspace_path(p).is_relative_to(norm_ws)
            ]
        assert leaked_pins == []
    finally:
        release_tick.set()
        hub.unsubscribe(str(ws.project.workspace_path()), q)
        lease.release()
        loop.close()


# ---------------------------------------------------------------------------
# Test 3: Barrier-paused background writers (room_tone, approval_warm, keep_announced)
# ---------------------------------------------------------------------------


def test_a_coordinator_collected_while_the_pools_lock_is_held_drops_its_pauses(
    tmp_path: Path,
) -> None:
    coordinator = WorkspaceQuiescenceCoordinator()
    room_tone_pool.pause_workspace_room_tone(tmp_path, owner=id(coordinator))
    room_tone_pool.pause_workspace_room_tone(tmp_path / "kept", owner=-1)
    finalizer = coordinator._finalizer
    with room_tone_pool._POOLS_LOCK:
        # As a collection inside the lock does; it used to wait on this very thread.
        finalizer()
    try:
        assert not room_tone_pool.is_workspace_room_tone_paused(tmp_path)
        assert room_tone_pool.is_workspace_room_tone_paused(tmp_path / "kept")
    finally:
        room_tone_pool.clear_room_tone_pause_owner(-1)
    assert not room_tone_pool.is_workspace_room_tone_paused(tmp_path / "kept")


def test_quiesce_drains_and_times_out_room_tone_background_worker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    real_room_tone_scheduling: None,
) -> None:
    del real_room_tone_scheduling
    ep = _make_episode(tmp_path)
    ws_dir = ep.parent
    project = ProjectWorkspace.open(ep).project
    coord = WorkspaceQuiescenceCoordinator()

    entered = threading.Event()
    release = threading.Event()
    calls = 0

    def blocked_record(_proj: EpisodeProject, _track_id: str) -> tuple[Any, ...]:
        nonlocal calls
        calls += 1
        entered.set()
        assert release.wait(_BARRIER_WAIT_SEC)
        return ()

    monkeypatch.setattr(room_tone_pool, "_record_room_tone_pool", blocked_record)
    assert room_tone_pool.schedule_room_tone_pools(project) == 1
    assert entered.wait(_BARRIER_WAIT_SEC)

    try:
        # Timeout while room_tone worker is blocked -> TIMED_OUT, rolls back to G+1.
        with pytest.raises(QuiesceRefused) as exc_info:
            coord.prepare_and_drain(ws_dir, timeout_sec=0.02)
        assert exc_info.value.code == "project_busy"
        assert exc_info.value.outcome == QuiesceOutcome.TIMED_OUT
        assert exc_info.value.retryable is True
        assert coord.state_of(ws_dir) == QuiesceState.ACTIVE
        assert coord.current_generation(ws_dir) == 2
        assert not coord.is_admitting(ws_dir, generation=1)
        assert coord.is_admitting(ws_dir, generation=2)

        # Now start a real drain and wait until it enters DRAINING before releasing the worker.
        drain_started = threading.Event()
        reg = coord.register_participant(
            ws_dir, _BarrierParticipant("rt-marker", on_request=lambda _t: drain_started.set())
        )
        result_box: list[Any] = []
        error_box: list[BaseException] = []

        def run_drain() -> None:
            try:
                result_box.append(coord.prepare_and_drain(ws_dir, timeout_sec=_BARRIER_WAIT_SEC))
            except BaseException as exc:  # pragma: no cover
                error_box.append(exc)

        t = threading.Thread(target=run_drain, name="test-rt-drain")
        try:
            t.start()
            assert drain_started.wait(_BARRIER_WAIT_SEC)
            assert room_tone_pool.schedule_room_tone_pools(project) == 0

            release.set()
            t.join(_BARRIER_WAIT_SEC)
        finally:
            release.set()
            if t.ident is not None:
                t.join(_BARRIER_WAIT_SEC)
            reg.unregister()
        assert error_box == []
        quiesced = result_box[0]
        assert quiesced.state == QuiesceState.DRAINED
        assert calls == 1
        quiesced.abort()
    finally:
        release.set()


def test_quiesce_drains_and_times_out_approval_warm_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ep = _make_episode(tmp_path)
    ws_dir = ep.parent
    coord = WorkspaceQuiescenceCoordinator()

    entered = threading.Event()
    release = threading.Event()

    def blocked_warm(_self: EditService) -> int:
        entered.set()
        assert release.wait(_BARRIER_WAIT_SEC)
        return 0

    monkeypatch.setattr(verdict_cache, "enabled", lambda: True)
    monkeypatch.setattr(EditService, "warm_approval_checks", blocked_warm)

    warm_in_background(ep)
    assert entered.wait(_BARRIER_WAIT_SEC)

    try:
        with pytest.raises(QuiesceRefused) as exc_info:
            coord.prepare_and_drain(ws_dir, timeout_sec=0.02)
        assert exc_info.value.code == "project_busy"
        assert exc_info.value.outcome == QuiesceOutcome.TIMED_OUT
        assert exc_info.value.retryable is True
        assert coord.state_of(ws_dir) == QuiesceState.ACTIVE
        assert coord.current_generation(ws_dir) == 2

        drain_started = threading.Event()
        reg = coord.register_participant(
            ws_dir, _BarrierParticipant("warm-marker", on_request=lambda _t: drain_started.set())
        )
        result_box: list[Any] = []
        error_box: list[BaseException] = []

        def run_drain() -> None:
            try:
                result_box.append(coord.prepare_and_drain(ws_dir, timeout_sec=_BARRIER_WAIT_SEC))
            except BaseException as exc:  # pragma: no cover
                error_box.append(exc)

        t = threading.Thread(target=run_drain, name="test-warm-drain")
        try:
            t.start()
            assert drain_started.wait(_BARRIER_WAIT_SEC)
            assert queue_room_tone_pools(ep) == 0

            release.set()
            t.join(_BARRIER_WAIT_SEC)
        finally:
            release.set()
            if t.ident is not None:
                t.join(_BARRIER_WAIT_SEC)
            reg.unregister()
        assert error_box == []
        quiesced = result_box[0]
        assert quiesced.state == QuiesceState.DRAINED
        quiesced.abort()
    finally:
        release.set()


def test_quiesce_fences_handoff_keep_announced_and_rejects_stale_generation_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ep = _make_episode(tmp_path)
    ws_dir = ep.parent
    coord = WorkspaceQuiescenceCoordinator()
    app = create_app(served_project=ep)
    handoff.listening(app, port=43210, host="127.0.0.1")
    ann_path = studio_host_path(ep)
    assert ann_path.is_file()
    ann_path.unlink()

    reg = coord.register_participant(ws_dir, app.state.studio_host.quiesce_participant())

    entered = threading.Event()
    release = threading.Event()
    real_read = handoff.read_studio_host

    def paused_read(project_path: Path | str) -> Any:
        entered.set()
        assert release.wait(_BARRIER_WAIT_SEC)
        return real_read(project_path)

    monkeypatch.setattr(handoff, "read_studio_host", paused_read)
    keep_thread = threading.Thread(target=handoff.keep_announced, args=(app,), name="test-keep-ann")
    try:
        keep_thread.start()
        assert entered.wait(_BARRIER_WAIT_SEC)
        # Drain times out cleanly while keep_announced is paused -> rolls back to G+1.
        with pytest.raises(QuiesceRefused) as exc_info:
            coord.prepare_and_drain(ws_dir, timeout_sec=0.02)
        assert exc_info.value.outcome == QuiesceOutcome.TIMED_OUT
        assert exc_info.value.retryable is True
        assert coord.current_generation(ws_dir) == 2

        # Release the stale G=1 keep_announced: its write MUST be rejected because gen bumped to 2.
        release.set()
        keep_thread.join(_BARRIER_WAIT_SEC)
        assert not keep_thread.is_alive()
        assert not ann_path.exists()

        # Now drain cleanly under G=2; while drained, set_served_project and keep_announced do NOT write.
        monkeypatch.setattr(handoff, "read_studio_host", real_read)
        quiesced = coord.prepare_and_drain(ws_dir, timeout_sec=_BARRIER_WAIT_SEC)
        assert quiesced.state == QuiesceState.DRAINED
        handoff.set_served_project(app, ep)
        handoff.keep_announced(app)
        assert not ann_path.exists()

        # After resume_original (G=3), announcements resume normally.
        assert quiesced.resume_original() == 3
        handoff.keep_announced(app)
        assert ann_path.is_file()
    finally:
        release.set()
        if keep_thread.ident is not None:
            keep_thread.join(_BARRIER_WAIT_SEC)
        reg.unregister()


# ---------------------------------------------------------------------------
# Test 4: Drain timeout & cancellation before rename
# ---------------------------------------------------------------------------


def test_participant_timeout_restores_usable_generation_and_rejects_stale_token(
    tmp_path: Path,
) -> None:
    ep = _make_episode(tmp_path)
    ws_dir = ep.parent
    coord = WorkspaceQuiescenceCoordinator()
    media_before = (ws_dir / "raw" / "host.wav").read_bytes()

    stuck_event = threading.Event()
    reg = coord.register_participant(
        ws_dir, _BarrierParticipant("stuck-socket", release_event=stuck_event)
    )
    try:
        with pytest.raises(QuiesceRefused) as exc_info:
            coord.prepare_and_drain(ws_dir, timeout_sec=0.02)
        assert exc_info.value.code == "project_busy"
        assert exc_info.value.outcome == QuiesceOutcome.TIMED_OUT
        assert exc_info.value.retryable is True

        # Original generation G=1 is now stale; fresh G=2 is active and editable.
        assert coord.state_of(ws_dir) == QuiesceState.ACTIVE
        assert coord.current_generation(ws_dir) == 2
        with pytest.raises(WorkspaceQuiescingError):
            coord.assert_admitted(ws_dir, generation=1)
        assert coord.assert_admitted(ws_dir, generation=2).generation == 2

        doc = DocumentSyncService.open(ep)
        res = doc.submit(
            DocumentCommand(
                type="AddComment",
                payload={"body": "after timeout", "author": "host", "timeline_start": 0.05},
                client_id="c-timeout",
                role="host",
                client_seq=1,
            ),
            actor=HOST_PERSON,
        )
        assert res["ok"] is True
        assert (ws_dir / "raw" / "host.wav").read_bytes() == media_before
    finally:
        reg.unregister()


def test_cancel_check_aborts_drain_cleanly_and_preserves_workspace(tmp_path: Path) -> None:
    ep = _make_episode(tmp_path)
    ws_dir = ep.parent
    coord = WorkspaceQuiescenceCoordinator()

    cancelled = threading.Event()
    stuck_event = threading.Event()
    participant = _BarrierParticipant(
        "cancellable-participant",
        on_request=lambda _t: cancelled.set(),
        release_event=stuck_event,
    )
    reg = coord.register_participant(ws_dir, participant)
    try:
        with pytest.raises(QuiesceRefused) as exc_info:
            coord.prepare_and_drain(
                ws_dir,
                timeout_sec=_BARRIER_WAIT_SEC,
                cancel_check=cancelled.is_set,
            )
        assert exc_info.value.code == "project_busy"
        assert exc_info.value.outcome == QuiesceOutcome.CANCELLED
        assert exc_info.value.retryable is True
        assert coord.state_of(ws_dir) == QuiesceState.ACTIVE
        assert coord.current_generation(ws_dir) == 2
        with pytest.raises(WorkspaceQuiescingError):
            coord.assert_admitted(ws_dir, generation=1)
        assert ProjectWorkspace.open(ep).project.meta.name == "ep"
    finally:
        reg.unregister()


# ---------------------------------------------------------------------------
# Test 5: Drain -> controlled rename -> rebind AND rollback -> resume_original
# ---------------------------------------------------------------------------


def _seed_rich_episode_state(ep: Path) -> dict[str, Any]:
    ws = ProjectWorkspace.open(ep)
    project = ws.project

    # 1. Real SyncStore command
    session = SessionSyncService(project)
    sync_res = session.submit_control("SetPlayhead", {"playhead_sec": 1.75})
    sync_cmd_id = sync_res["command"]["command_id"]
    sync_seq = sync_res["server_seq"]

    # 2. Real DocumentSyncService command (creates journal + snapshot + history)
    doc = DocumentSyncService.open(ep)
    doc_res = doc.submit(
        DocumentCommand(
            type="AddComment",
            payload={"body": "keep this note", "author": "host", "timeline_start": 0.05},
            client_id="c-relocate",
            role="host",
            client_seq=1,
        ),
        actor=HOST_PERSON,
    )
    doc_cmd_id = doc_res["command"]["command_id"]
    doc_seq = doc_res["server_seq"]

    # 3. Real idle/closed RecordSessionService + participant lease in sync.db
    sid = "sess-closed-01"
    share = create_share(
        project,
        review_version_id=RECORD_REVIEW_VERSION_SENTINEL,
        kind="record",
        record=RecordShareTarget(role="guest", session_id=sid),
    )
    begin_record_session(project, sid)
    rec_svc = RecordSessionService(project, session_id=sid)
    pid, lease = rec_svc._participants.mint(session_id=sid, share_id=str(share["id"]))
    assert rec_svc._participants.verify(pid, lease, share_id=str(share["id"]), session_id=sid)
    assert revoke_share(project, str(share["token"]))

    media_bytes = (ep.parent / "raw" / "host.wav").read_bytes()
    history_files = sorted(
        str(p.relative_to(ep.parent)) for p in (ep.parent / "history").rglob("*") if p.is_file()
    )
    return {
        "sync_cmd_id": sync_cmd_id,
        "sync_seq": sync_seq,
        "doc_cmd_id": doc_cmd_id,
        "doc_seq": doc_seq,
        "rec_svc": rec_svc,
        "media_bytes": media_bytes,
        "history_files": history_files,
    }


def _assert_rich_episode_preserved(ep: Path, expected: dict[str, Any]) -> None:
    folder = ep.parent
    sync_db = folder / "artifacts" / "session" / "sync.db"
    doc_db = folder / "artifacts" / "session" / "document.db"
    _sqlite_integrity_ok(sync_db)
    _sqlite_integrity_ok(doc_db)

    reopened_ws = ProjectWorkspace.open(ep)
    assert len(reopened_ws.project.review.comments) == 1
    assert reopened_ws.project.review.comments[0].body == "keep this note"
    assert (folder / "raw" / "host.wav").read_bytes() == expected["media_bytes"]
    history_after = sorted(
        str(p.relative_to(folder)) for p in (folder / "history").rglob("*") if p.is_file()
    )
    assert history_after == expected["history_files"]

    sync_store = cached_sync_store(sync_db_path(reopened_ws.project), enforce_command_ids=True)
    assert sync_store.find_by_command_id(expected["sync_cmd_id"]) is not None
    sync_snap = sync_store.get_snapshot()
    assert sync_snap is not None and sync_snap["server_seq"] == expected["sync_seq"]

    doc_store = cached_sync_store(document_db_path(reopened_ws.project))
    assert doc_store.find_by_command_id(expected["doc_cmd_id"]) is not None
    doc_snap = doc_store.get_snapshot()
    assert doc_snap is not None and doc_snap["server_seq"] == expected["doc_seq"]


def test_drain_controlled_rename_and_rebind_preserves_state_and_sqlite_integrity(
    tmp_path: Path,
) -> None:
    ep = _make_episode(tmp_path, "source_ep")
    source = ep.parent
    dest = (tmp_path / "dest_ep").resolve()
    expected = _seed_rich_episode_state(ep)
    ws_ref = capture_workspace(source)
    coord = WorkspaceQuiescenceCoordinator()

    quiesced = coord.prepare_and_drain(source, timeout_sec=_BARRIER_WAIT_SEC)
    assert quiesced.state == QuiesceState.DRAINED
    assert not expected["rec_svc"]._participants._connection_finalizer.alive

    with exclusive_relocation(ws_ref, dest, timeout=_BARRIER_WAIT_SEC):
        os.rename(source, dest)

    new_gen = quiesced.rebind(dest)
    assert new_gen > quiesced.generation
    assert not coord.is_admitting(source)
    assert coord.is_admitting(dest, generation=new_gen)
    with pytest.raises(WorkspaceQuiescingError):
        coord.assert_admitted(source)
    with pytest.raises(WorkspaceQuiescingError):
        coord.assert_admitted(dest, generation=quiesced.generation)

    dest_ep = dest / ep.name
    _assert_rich_episode_preserved(dest_ep, expected)


def test_drain_controlled_rename_rollback_and_resume_original_preserves_state(
    tmp_path: Path,
) -> None:
    ep = _make_episode(tmp_path, "rollback_ep")
    source = ep.parent
    dest = (tmp_path / "rollback_dest").resolve()
    expected = _seed_rich_episode_state(ep)
    ws_ref = capture_workspace(source)
    coord = WorkspaceQuiescenceCoordinator()

    quiesced = coord.prepare_and_drain(source, timeout_sec=_BARRIER_WAIT_SEC)
    assert quiesced.state == QuiesceState.DRAINED

    with exclusive_relocation(ws_ref, dest, timeout=_BARRIER_WAIT_SEC):
        os.rename(source, dest)
        # Simulate post-rename failure and atomic rollback to source.
        os.rename(dest, source)

    resumed_gen = quiesced.resume_original()
    assert resumed_gen == quiesced.generation + 1
    assert coord.is_admitting(source, generation=resumed_gen)
    with pytest.raises(WorkspaceQuiescingError):
        coord.assert_admitted(source, generation=quiesced.generation)

    _assert_rich_episode_preserved(ep, expected)


# ---------------------------------------------------------------------------
# Test 6: Busy refusals & cross-workspace isolation
# ---------------------------------------------------------------------------


def test_busy_refusals_preserve_codes_and_never_evict_active_owners(tmp_path: Path) -> None:
    ep = _make_episode(tmp_path)
    ws_dir = ep.parent
    ws = ProjectWorkspace.open(ep)
    coord = WorkspaceQuiescenceCoordinator()

    # 1. Live job -> move_busy_jobs
    app = create_app(served_project=ep)
    app.state.jobs.adopt_agent_job(
        tool_id="t", label="Working", claim="claim-1", project_path=str(ep)
    )
    with pytest.raises(QuiesceRefused) as job_exc:
        coord.prepare_and_drain(
            ws_dir,
            busy_check=lambda: _refuse_if_busy(
                ep, ws, jobs=app.state.jobs, caller_client_id="caller-1"
            ),
        )
    assert job_exc.value.code == "move_busy_jobs"
    assert job_exc.value.outcome == QuiesceOutcome.REFUSED
    assert coord.state_of(ws_dir) == QuiesceState.ACTIVE
    assert len(app.state.jobs.status(str(ep))["jobs"]) == 1

    # 2. Other connected window -> move_others_connected
    store = cached_sync_store(sync_db_path(ws.project), enforce_command_ids=True)
    store.touch_client("other-tab", role="host", label="Other Window")
    with pytest.raises(QuiesceRefused) as other_exc:
        coord.prepare_and_drain(
            ws_dir,
            busy_check=lambda: _refuse_if_busy(ep, ws, jobs=None, caller_client_id="caller-1"),
        )
    assert other_exc.value.code == "move_others_connected"
    assert other_exc.value.outcome == QuiesceOutcome.REFUSED
    assert any(row["client_id"] == "other-tab" for row in store.list_clients())

    # 3. Active recording room -> move_room_open (enforced by drain_workspace_runtime too)
    sid = "sess-live-01"
    share = create_share(
        ws.project,
        review_version_id=RECORD_REVIEW_VERSION_SENTINEL,
        kind="record",
        record=RecordShareTarget(role="guest", session_id=sid),
    )
    hub_key = record_hub_key(ws.project)
    claim_connection("host", "conn-live-host", hub_key=hub_key)
    try:
        with pytest.raises(QuiesceRefused) as room_exc:
            coord.prepare_and_drain(ws_dir, timeout_sec=_BARRIER_WAIT_SEC)
        assert room_exc.value.code == "move_room_open"
        assert room_exc.value.outcome == QuiesceOutcome.REFUSED
        assert coord.state_of(ws_dir) == QuiesceState.ACTIVE
        assert connection_holds(hub_key, "host", "conn-live-host")
    finally:
        revoke_share(ws.project, str(share["token"]))


def test_draining_workspace_a_never_blocks_workspace_b(tmp_path: Path) -> None:
    ep_a = _make_episode(tmp_path, "ws_a")
    ep_b = _make_episode(tmp_path, "ws_b")
    coord = WorkspaceQuiescenceCoordinator()

    quiesced_a = coord.prepare_and_drain(ep_a.parent, timeout_sec=_BARRIER_WAIT_SEC)
    try:
        assert quiesced_a.state == QuiesceState.DRAINED
        assert not coord.is_admitting(ep_a.parent)
        assert coord.is_admitting(ep_b.parent)

        ws_b = ProjectWorkspace.open(ep_b)
        store_b = cached_sync_store(sync_db_path(ws_b.project), enforce_command_ids=True)
        store_b.touch_client("client-b", role="host")
        assert any(row["client_id"] == "client-b" for row in store_b.list_clients())

        doc_b = DocumentSyncService.open(ep_b)
        reply = doc_b.submit(
            DocumentCommand(
                type="AddComment",
                payload={"body": "b stays live", "author": "host", "timeline_start": 0.02},
                client_id="c-b",
                role="host",
                client_seq=1,
            ),
            actor=HOST_PERSON,
        )
        assert reply["ok"] is True

        lease_b = cross_process_bridge().acquire(ws_b)
        try:
            assert lease_b._watcher is not None
            assert cross_process_bridge().watching(str(ws_b.project.workspace_path()))
        finally:
            lease_b.release()
    finally:
        quiesced_a.abort()


# ---------------------------------------------------------------------------
# Test 7: Idempotent abort / resume_original / rebind
# ---------------------------------------------------------------------------


def test_quiesced_workspace_lifecycle_methods_are_idempotent(tmp_path: Path) -> None:
    ep = _make_episode(tmp_path, "idem_ep")
    ws_dir = ep.parent
    dest = (tmp_path / "idem_dest").resolve()
    coord = WorkspaceQuiescenceCoordinator()

    q1 = coord.prepare_and_drain(ws_dir, timeout_sec=_BARRIER_WAIT_SEC)
    assert q1.generation == 1
    g1 = q1.resume_original()
    g2 = q1.resume_original()
    g3 = q1.abort()
    assert g1 == g2 == g3 == 2
    assert coord.current_generation(ws_dir) == 2

    q2 = coord.prepare_and_drain(ws_dir, timeout_sec=_BARRIER_WAIT_SEC)
    assert q2.generation == 2
    a1 = q2.abort()
    a2 = q2.abort()
    a3 = q2.resume_original()
    assert a1 == a2 == a3 == 3
    assert coord.current_generation(ws_dir) == 3

    q3 = coord.prepare_and_drain(ws_dir, timeout_sec=_BARRIER_WAIT_SEC)
    assert q3.generation == 3
    r1 = q3.rebind(dest)
    r2 = q3.rebind(dest)
    r3 = q3.abort()
    assert r1 == r2 == r3 == 4
    assert not coord.is_admitting(ws_dir)
    assert coord.is_admitting(dest, generation=4)
    with pytest.raises(RuntimeError):
        q3.resume_original()


# ---------------------------------------------------------------------------
# Test 8: Concurrent watcher start, mid-baseline quiesce, and warmer start-under-lock
# ---------------------------------------------------------------------------


def test_concurrent_bridge_acquire_serializes_watcher_start_without_double_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    ep = _make_episode(tmp_path, "concurrent_acquire")
    ws_dir = ep.parent
    ws = ProjectWorkspace.open(ep)
    key = str(ws.project.workspace_path())
    bridge = CrossProcessBridge(interval=0.05)

    real_baseline = _Plane.baseline
    in_baseline = threading.Event()
    release_baseline = threading.Event()
    baseline_calls = 0
    baseline_lock = threading.Lock()

    def paused_baseline(self: _Plane) -> None:
        nonlocal baseline_calls
        with baseline_lock:
            baseline_calls += 1
        if self.name == "session":
            in_baseline.set()
            assert release_baseline.wait(_BARRIER_WAIT_SEC)
        real_baseline(self)

    monkeypatch.setattr(_Plane, "baseline", paused_baseline)

    leases: list[Any] = [None, None]
    errors: list[BaseException] = []

    def acquire_slot(slot: int) -> None:
        try:
            leases[slot] = bridge.acquire(ws)
        except BaseException as exc:  # pragma: no cover - asserted empty
            errors.append(exc)

    t1 = threading.Thread(target=acquire_slot, args=(0,), name="test-acquire-1")
    t2 = threading.Thread(target=acquire_slot, args=(1,), name="test-acquire-2")

    with caplog.at_level(logging.WARNING):
        try:
            t1.start()
            assert in_baseline.wait(_BARRIER_WAIT_SEC)

            with bridge._lock:
                watcher = bridge._entries[key].watcher
            real_wait = watcher._start_cond.wait
            second_waiting = threading.Event()

            def spy_wait(timeout: float | None = None) -> bool:
                second_waiting.set()
                return real_wait(timeout=timeout)

            monkeypatch.setattr(watcher._start_cond, "wait", spy_wait)

            t2.start()
            assert second_waiting.wait(_BARRIER_WAIT_SEC)
            assert t1.is_alive()
            assert t2.is_alive()

            release_baseline.set()
            t1.join(_BARRIER_WAIT_SEC)
            t2.join(_BARRIER_WAIT_SEC)

            assert not t1.is_alive()
            assert not t2.is_alive()
            assert errors == []
            assert not any("Could not watch" in rec.message for rec in caplog.records)
            assert baseline_calls == 2
            assert leases[0] is not None and leases[0]._watcher is watcher
            assert leases[1] is not None and leases[1]._watcher is watcher
            assert watcher.is_alive()
            assert bridge.watching(key)

            leases[0].release()
            assert bridge.watching(key)
            assert watcher.is_alive()

            leases[1].release()
            assert not bridge.watching(key)
            assert not watcher.is_alive()

            norm_ws = normalize_workspace_path(ws_dir)
            with session_log._STORE_CACHE_LOCK:
                leaked_pins = [
                    p
                    for p in session_log._PINNED_STORES
                    if normalize_workspace_path(p).is_relative_to(norm_ws)
                ]
            assert leaked_pins == []
        finally:
            release_baseline.set()
            if t1.ident is not None:
                t1.join(_BARRIER_WAIT_SEC)
            if t2.ident is not None:
                t2.join(_BARRIER_WAIT_SEC)
            for lease in leases:
                if lease is not None:
                    lease.release()
            bridge.stop_all()


def test_watcher_start_quiescing_mid_baseline_cleans_up_entry_and_store_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ep = _make_episode(tmp_path, "mid_baseline_quiesce")
    ws_dir = ep.parent
    ws = ProjectWorkspace.open(ep)
    key = str(ws.project.workspace_path())
    bridge = CrossProcessBridge(interval=0.05)
    coord = WorkspaceQuiescenceCoordinator()

    real_baseline = _Plane.baseline
    in_baseline = threading.Event()
    release_baseline = threading.Event()

    def paused_baseline(self: _Plane) -> None:
        if self.name == "session" and not in_baseline.is_set():
            in_baseline.set()
            assert release_baseline.wait(_BARRIER_WAIT_SEC)
        real_baseline(self)

    monkeypatch.setattr(_Plane, "baseline", paused_baseline)

    lease_box: list[Any] = []
    acquire_errors: list[BaseException] = []

    def run_acquire() -> None:
        try:
            lease_box.append(bridge.acquire(ws))
        except BaseException as exc:  # pragma: no cover - asserted empty
            acquire_errors.append(exc)

    drain_entered = threading.Event()
    release_participant = threading.Event()
    cancelled = threading.Event()
    reg = coord.register_participant(
        ws_dir,
        _BarrierParticipant(
            "hold-before-bridge-drain",
            on_request=lambda _t: drain_entered.set(),
            release_event=release_participant,
        ),
    )

    drain_outcome: list[Any] = []

    def run_drain() -> None:
        try:
            coord.prepare_and_drain(
                ws_dir,
                timeout_sec=_BARRIER_WAIT_SEC,
                cancel_check=cancelled.is_set,
            )
        except QuiesceRefused as exc:
            drain_outcome.append(exc)

    acquire_thread = threading.Thread(target=run_acquire, name="test-quiesce-acquire")
    drain_thread = threading.Thread(target=run_drain, name="test-quiesce-cancel")
    try:
        acquire_thread.start()
        assert in_baseline.wait(_BARRIER_WAIT_SEC)

        with bridge._lock:
            watcher = bridge._entries[key].watcher

        # Transition workspace to DRAINING and pause in participant BEFORE drain_workspace runs.
        drain_thread.start()
        assert drain_entered.wait(_BARRIER_WAIT_SEC)
        assert coord.state_of(ws_dir) == QuiesceState.DRAINING

        # Release baseline while DRAINING: watcher.start() raises WorkspaceQuiescingError and
        # acquire() cleans up entry + StoreCachePin without running drain_workspace.
        release_baseline.set()
        acquire_thread.join(_BARRIER_WAIT_SEC)
        assert not acquire_thread.is_alive()

        # Cancel the drain so cross_process_bridge().drain_workspace never executes.
        cancelled.set()
        release_participant.set()
        drain_thread.join(_BARRIER_WAIT_SEC)
        assert not drain_thread.is_alive()
        assert len(drain_outcome) == 1
        assert drain_outcome[0].outcome == QuiesceOutcome.CANCELLED

        assert acquire_errors == []
        assert len(lease_box) == 1
        assert lease_box[0]._watcher is None
        assert not bridge.watching(key)
        assert not watcher._started
        assert not watcher.is_alive()

        norm_ws = normalize_workspace_path(ws_dir)
        with session_log._STORE_CACHE_LOCK:
            leaked_pins = [
                p
                for p in session_log._PINNED_STORES
                if normalize_workspace_path(p).is_relative_to(norm_ws)
            ]
        assert leaked_pins == []

        # Direct CrossProcessWatcher.start() raises WorkspaceQuiescingError while drained,
        # and join() on an unstarted watcher is a safe no-op.
        quiesced = coord.prepare_and_drain(ws_dir, timeout_sec=_BARRIER_WAIT_SEC)
        try:
            direct_watcher = CrossProcessWatcher(ws, interval=0.05)
            direct_watcher.join()
            with pytest.raises(WorkspaceQuiescingError):
                direct_watcher.start()
            direct_watcher.join()
            assert not direct_watcher._started
        finally:
            quiesced.abort()
    finally:
        release_baseline.set()
        cancelled.set()
        release_participant.set()
        if acquire_thread.ident is not None:
            acquire_thread.join(_BARRIER_WAIT_SEC)
        if drain_thread.ident is not None:
            drain_thread.join(_BARRIER_WAIT_SEC)
        reg.unregister()
        bridge.stop_all()


def test_background_warmer_registration_serializes_thread_start_with_drain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    real_room_tone_scheduling: None,
) -> None:
    del real_room_tone_scheduling
    ep = _make_episode(tmp_path, "warmer_race")
    ws_dir = ep.parent
    ws_key = normalize_workspace_path(ws_dir)
    real_thread_start = threading.Thread.start

    # --- 1. approval_warm: thread.start() runs under _warming_lock ---
    monkeypatch.setattr(verdict_cache, "enabled", lambda: True)
    monkeypatch.setattr(EditService, "warm_approval_checks", lambda _self: 0)

    warm_start_entered = threading.Event()
    warm_release_start = threading.Event()
    warm_lock_held_at_start: list[bool] = []

    def spy_warm_start(self: threading.Thread) -> None:
        if self.name == "approval-check-warm":
            warm_lock_held_at_start.append(approval_warm._warming_lock.locked())
            warm_start_entered.set()
            assert warm_release_start.wait(_BARRIER_WAIT_SEC)
        real_thread_start(self)

    monkeypatch.setattr(threading.Thread, "start", spy_warm_start)

    warm_errors: list[BaseException] = []
    warm_drain_results: list[bool] = []
    warm_drain_entered = threading.Event()

    def run_warm_spawn() -> None:
        try:
            warm_in_background(ep)
        except BaseException as exc:  # pragma: no cover - asserted empty
            warm_errors.append(exc)

    def run_warm_drain() -> None:
        def mark_entered() -> bool:
            warm_drain_entered.set()
            return False

        try:
            warm_drain_results.append(
                approval_warm.drain_approval_warm(
                    ws_dir,
                    deadline=time.monotonic() + _BARRIER_WAIT_SEC,
                    cancel_check=mark_entered,
                )
            )
        except BaseException as exc:  # pragma: no cover - asserted empty
            warm_errors.append(exc)

    t_warm_spawn = threading.Thread(target=run_warm_spawn, name="test-warm-spawn")
    t_warm_drain = threading.Thread(target=run_warm_drain, name="test-warm-drain-race")
    try:
        t_warm_spawn.start()
        assert warm_start_entered.wait(_BARRIER_WAIT_SEC)
        t_warm_drain.start()
        assert warm_drain_entered.wait(_BARRIER_WAIT_SEC)
        warm_release_start.set()
        t_warm_spawn.join(_BARRIER_WAIT_SEC)
        t_warm_drain.join(_BARRIER_WAIT_SEC)
    finally:
        warm_release_start.set()
        monkeypatch.setattr(threading.Thread, "start", real_thread_start)
        if t_warm_spawn.ident is not None:
            t_warm_spawn.join(_BARRIER_WAIT_SEC)
        if t_warm_drain.ident is not None:
            t_warm_drain.join(_BARRIER_WAIT_SEC)

    assert warm_lock_held_at_start == [True]
    assert warm_errors == []
    assert warm_drain_results == [True]
    with approval_warm._warming_lock:
        assert ws_key not in approval_warm._warming_threads

    # Failure during thread.start() cleans up _warming_threads before releasing lock.
    def fail_warm_start(self: threading.Thread) -> None:
        if self.name == "approval-check-warm":
            raise RuntimeError("simulated thread start failure")
        real_thread_start(self)

    monkeypatch.setattr(threading.Thread, "start", fail_warm_start)
    try:
        warm_in_background(ep)
    finally:
        monkeypatch.setattr(threading.Thread, "start", real_thread_start)
    with approval_warm._warming_lock:
        assert ws_key not in approval_warm._warming_threads
        assert str(ep) not in approval_warm._warming
    assert approval_warm.drain_approval_warm(ws_dir, deadline=time.monotonic() + _BARRIER_WAIT_SEC)

    # --- 2. room_tone: thread.start() runs under _POOLS_LOCK ---
    project = ProjectWorkspace.open(ep).project
    monkeypatch.setattr(room_tone_pool, "_record_room_tone_pool", lambda _p, _t: ())

    rt_start_entered = threading.Event()
    rt_release_start = threading.Event()
    rt_lock_held_at_start: list[bool] = []

    def spy_rt_start(self: threading.Thread) -> None:
        if self.name.startswith("room-tone-pool-"):
            rt_lock_held_at_start.append(room_tone_pool._POOLS_LOCK.locked())
            rt_start_entered.set()
            assert rt_release_start.wait(_BARRIER_WAIT_SEC)
        real_thread_start(self)

    monkeypatch.setattr(threading.Thread, "start", spy_rt_start)

    rt_errors: list[BaseException] = []
    rt_spawn_results: list[int] = []
    rt_drain_results: list[bool] = []
    rt_drain_entered = threading.Event()

    def run_rt_spawn() -> None:
        try:
            rt_spawn_results.append(room_tone_pool.schedule_room_tone_pools(project))
        except BaseException as exc:  # pragma: no cover - asserted empty
            rt_errors.append(exc)

    def run_rt_drain() -> None:
        def mark_entered() -> bool:
            rt_drain_entered.set()
            return False

        try:
            rt_drain_results.append(
                room_tone_pool.drain_workspace_room_tone(
                    ws_dir,
                    deadline=time.monotonic() + _BARRIER_WAIT_SEC,
                    cancel_check=mark_entered,
                )
            )
        except BaseException as exc:  # pragma: no cover - asserted empty
            rt_errors.append(exc)

    t_rt_spawn = threading.Thread(target=run_rt_spawn, name="test-rt-spawn")
    t_rt_drain = threading.Thread(target=run_rt_drain, name="test-rt-drain-race")
    try:
        t_rt_spawn.start()
        assert rt_start_entered.wait(_BARRIER_WAIT_SEC)
        t_rt_drain.start()
        assert rt_drain_entered.wait(_BARRIER_WAIT_SEC)
        rt_release_start.set()
        t_rt_spawn.join(_BARRIER_WAIT_SEC)
        t_rt_drain.join(_BARRIER_WAIT_SEC)
    finally:
        rt_release_start.set()
        monkeypatch.setattr(threading.Thread, "start", real_thread_start)
        if t_rt_spawn.ident is not None:
            t_rt_spawn.join(_BARRIER_WAIT_SEC)
        if t_rt_drain.ident is not None:
            t_rt_drain.join(_BARRIER_WAIT_SEC)

    assert rt_lock_held_at_start == [True]
    assert rt_errors == []
    assert rt_spawn_results == [1]
    assert rt_drain_results == [True]
    with room_tone_pool._POOLS_LOCK:
        assert ws_key not in room_tone_pool._WORKSPACE_WORKERS

    # Failure during thread.start() cleans up _WORKSPACE_WORKERS before releasing lock.
    ep_fail = _make_episode(tmp_path, "warmer_race_fail")
    project_fail = ProjectWorkspace.open(ep_fail).project
    ws_fail_key = normalize_workspace_path(ep_fail.parent)

    def fail_rt_start(self: threading.Thread) -> None:
        if self.name.startswith("room-tone-pool-"):
            raise RuntimeError("simulated room tone thread start failure")
        real_thread_start(self)

    monkeypatch.setattr(threading.Thread, "start", fail_rt_start)
    try:
        assert room_tone_pool.schedule_room_tone_pools(project_fail) == 0
    finally:
        monkeypatch.setattr(threading.Thread, "start", real_thread_start)
    with room_tone_pool._POOLS_LOCK:
        assert ws_fail_key not in room_tone_pool._WORKSPACE_WORKERS
    assert room_tone_pool.drain_workspace_room_tone(
        ep_fail.parent, deadline=time.monotonic() + _BARRIER_WAIT_SEC
    )
