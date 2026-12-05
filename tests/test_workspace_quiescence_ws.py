"""Deterministic live WebSocket + real SQLite barrier tests for quiescence (#5246)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import sqlite3
import struct
import threading
import wave
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from podcast_mcp.gui.routes import handoff, host
from podcast_mcp.gui.routes.ws_quiescence import (
    WS_CLOSE_BUSY,
    WS_CLOSE_RELOCATING,
    WsQuiesceParticipant,
)
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.project.history import HistoryManager
from podcast_mcp.project.store import ProjectStore, WriteGrantKind, write_grant
from podcast_mcp.services.app import (
    ProjectWorkspace,
    QuiesceOutcome,
    QuiesceRefused,
    QuiesceState,
    WorkspaceGeneration,
    get_quiescence_coordinator,
    normalize_workspace_path,
    quiesce_workspace,
)
from podcast_mcp.services.app.move_project import MoveRefused, _refuse_if_busy
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.document import (
    cross_process_bridge,
    queue_room_tone_pools,
    warm_in_background,
)
from podcast_mcp.services.document.cross_process_sync import CrossProcessWatcher
from podcast_mcp.services.document_sync import (
    DocumentSyncService,
    document_db_path,
    document_hub_key,
)
from podcast_mcp.services.record.service import (
    begin_record_session,
    reset_record_runtime_for_tests,
)
from podcast_mcp.services.session_sync import (
    SessionSyncService,
    SyncStore,
    cached_sync_store_if_exists,
    get_hub,
    sync_db_path,
)
from podcast_mcp.util.workspace_admission import exclusive_relocation

_BARRIER_WAIT_SEC = 10.0


@pytest.fixture(autouse=True)
def _reset_quiescence_and_runtime():
    get_quiescence_coordinator().reset_for_tests()
    cross_process_bridge().stop_all()
    reset_record_runtime_for_tests()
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


def _host_ws_url(project_path: Path, *, client_id: str = "owner-1", **extra: str) -> str:
    return "/api/host/ws?" + urlencode(
        {
            "path": str(project_path),
            "client_id": client_id,
            "document_client_id": f"doc-{client_id}",
            **extra,
        }
    )


def _hello(socket: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    first, second = socket.receive_json(), socket.receive_json()
    assert (first["plane"], first["type"]) == ("session", "Snapshot")
    assert (second["plane"], second["type"]) == ("document", "Snapshot")
    return first, second


def _sqlite_pragma_check(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


def _wait_for_drain_request(ws_dir: Path, signaled: threading.Event):
    """Register a tiny observer participant that sets ``signaled`` as soon as drain starts."""

    class _Observer:
        participant_id = "test-drain-observer"

        def request_drain(self, token: WorkspaceGeneration, deadline: float) -> None:
            del token, deadline
            signaled.set()

        def wait_drained(self, token: WorkspaceGeneration, deadline: float) -> bool:
            del token, deadline
            return True

    return get_quiescence_coordinator().register_participant(ws_dir, _Observer())


def _drain_until(socket: Any, predicate: Callable[[dict[str, Any]], bool], *, limit: int = 20):
    for _ in range(limit):
        msg = socket.receive_json()
        if predicate(msg):
            return msg
    raise AssertionError("expected websocket frame not received")


def test_ws_quiesce_participant_rejects_drain_on_own_event_loop() -> None:
    async def _run() -> None:
        loop = asyncio.get_running_loop()
        participant = WsQuiesceParticipant(participant_id="same-loop", loop=loop)
        token = WorkspaceGeneration(Path("/tmp/ws"), 1)
        with pytest.raises(RuntimeError, match="own event loop"):
            participant.request_drain(token, 0.0)
        with pytest.raises(RuntimeError, match="own event loop"):
            participant.wait_drained(token, 0.0)

    asyncio.run(_run())


def test_live_host_ws_barrier_drains_cleanly_without_closing_active_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_path = _make_episode(tmp_path)
    ws_dir = project_path.parent
    coord = get_quiescence_coordinator()
    frame_entered = threading.Event()
    release_frame = threading.Event()
    drain_started = threading.Event()
    frame_errors: list[BaseException] = []

    original_append = SyncStore._append_command_unlocked
    paused_once = False

    def paused_append(self: SyncStore, *args: Any, **kwargs: Any) -> Any:
        nonlocal paused_once
        if not paused_once and kwargs.get("type") == "SetPlayhead":
            paused_once = True
            frame_entered.set()
            assert release_frame.wait(_BARRIER_WAIT_SEC)
        try:
            return original_append(self, *args, **kwargs)
        except BaseException as exc:
            frame_errors.append(exc)
            raise

    monkeypatch.setattr(SyncStore, "_append_command_unlocked", paused_append)
    app = create_app()
    observer_reg = _wait_for_drain_request(ws_dir, drain_started)

    try:
        with TestClient(app) as client, client.websocket_connect(_host_ws_url(project_path)) as ws:
            _hello(ws)
            proj = load_project(project_path)
            sync_store = cached_sync_store_if_exists(sync_db_path(proj), enforce_command_ids=True)
            assert sync_store is not None
            assert sync_store._connection_finalizer.alive

            # Submit a real document edit so document.db is also open in this process.
            doc_resp = client.post(
                "/api/document/command",
                params={"path": str(project_path)},
                json={
                    "type": "AddComment",
                    "payload": {"body": "Before drain", "author": "Host", "timeline_start": 0.5},
                    "client_id": "doc-owner-1",
                    "role": "viewer",
                    "client_seq": 1,
                },
            )
            assert doc_resp.status_code == 200
            doc_store = cached_sync_store_if_exists(
                document_db_path(proj), enforce_command_ids=False
            )
            assert doc_store is not None
            assert doc_store._connection_finalizer.alive

            # Send a session command that blocks inside the worker thread at our barrier.
            ws.send_json(
                {
                    "plane": "session",
                    "type": "Command",
                    "command_type": "SetPlayhead",
                    "payload": {"playhead_sec": 4.25},
                    "client_seq": 10,
                }
            )
            assert frame_entered.wait(_BARRIER_WAIT_SEC)

            with ThreadPoolExecutor(max_workers=1) as pool:
                quiesce_future = pool.submit(coord.prepare_and_drain, ws_dir, timeout_sec=5.0)
                assert drain_started.wait(_BARRIER_WAIT_SEC)
                assert coord.state_of(ws_dir) == QuiesceState.DRAINING
                # Active SQLite handle MUST remain open while the in-flight frame is paused.
                assert sync_store._connection_finalizer.alive
                assert not quiesce_future.done()

                # New host WS reconnect during DRAINING is cleanly refused with 1013 and
                # opens no new store or directory.
                with pytest.raises(WebSocketDisconnect) as rejected:
                    with client.websocket_connect(
                        _host_ws_url(project_path, client_id="owner-reconnect")
                    ):
                        pass
                assert rejected.value.code == WS_CLOSE_BUSY

                # Release the paused frame: SQLite finishes cleanly, then socket closes 1001.
                release_frame.set()
                quiesced = quiesce_future.result(timeout=_BARRIER_WAIT_SEC)

            try:
                assert frame_errors == []
                assert quiesced.state == QuiesceState.DRAINED
                assert not sync_store._connection_finalizer.alive
                assert not doc_store._connection_finalizer.alive
                assert not cross_process_bridge().watching(str(ws_dir))
                assert get_hub().listener_count(str(ws_dir)) == 0
                assert get_hub().listener_count(document_hub_key(proj)) == 0

                with pytest.raises(WebSocketDisconnect) as closed:
                    for _ in range(10):
                        ws.receive_json()
                assert closed.value.code == WS_CLOSE_RELOCATING
            finally:
                quiesced.resume_original()

        # Verify the paused playhead write committed cleanly before drain closed SQLite.
        assert SessionSyncService(load_project(project_path)).snapshot()["playhead_sec"] == 4.25
        _sqlite_pragma_check(sync_db_path(load_project(project_path)))
        _sqlite_pragma_check(document_db_path(load_project(project_path)))
    finally:
        release_frame.set()
        observer_reg.unregister()


def test_watcher_tick_barrier_drains_without_blocking_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_path = _make_episode(tmp_path)
    ws_dir = project_path.parent
    coord = get_quiescence_coordinator()
    tick_entered = threading.Event()
    release_tick = threading.Event()
    drain_started = threading.Event()

    monkeypatch.setattr(
        "podcast_mcp.services.document.cross_process_sync.CROSS_PROCESS_POLL_S", 0.01
    )
    original_tick = CrossProcessWatcher.tick

    def paused_tick(self: CrossProcessWatcher) -> None:
        if not tick_entered.is_set():
            tick_entered.set()
            assert release_tick.wait(_BARRIER_WAIT_SEC)
        original_tick(self)

    monkeypatch.setattr(CrossProcessWatcher, "tick", paused_tick)
    observer_reg = _wait_for_drain_request(ws_dir, drain_started)

    try:
        with (
            TestClient(create_app()) as client,
            client.websocket_connect(_host_ws_url(project_path)) as ws,
        ):
            _hello(ws)
            assert tick_entered.wait(_BARRIER_WAIT_SEC)

            with ThreadPoolExecutor(max_workers=1) as pool:
                quiesce_future = pool.submit(coord.prepare_and_drain, ws_dir, timeout_sec=5.0)
                assert drain_started.wait(_BARRIER_WAIT_SEC)
                # Even while the watcher thread is paused inside tick(), the event loop stays
                # responsive and rejects reconnects cleanly with 1013.
                with pytest.raises(WebSocketDisconnect) as rejected:
                    with client.websocket_connect(
                        _host_ws_url(project_path, client_id="owner-second")
                    ):
                        pass
                assert rejected.value.code == WS_CLOSE_BUSY

                release_tick.set()
                quiesced = quiesce_future.result(timeout=_BARRIER_WAIT_SEC)

            try:
                assert quiesced.state == QuiesceState.DRAINED
                assert not cross_process_bridge().watching(str(ws_dir))
                assert get_hub().listener_count(str(ws_dir)) == 0
            finally:
                quiesced.resume_original()
    finally:
        release_tick.set()
        observer_reg.unregister()


def test_background_writers_and_studio_announcements_drain_and_rebind(tmp_path: Path) -> None:
    project_path = _make_episode(tmp_path, "source_ep")
    source_dir = project_path.parent
    target_dir = tmp_path / "target_ep"
    coord = get_quiescence_coordinator()
    app = create_app(served_project=project_path)
    app.state.studio_host.port = 9999

    ws_open = ProjectWorkspace.open(project_path)
    source_ref = ws_open.project.workspace_ref
    assert source_ref is not None

    # Queue background warmups and write Studio announcement before draining.
    warm_in_background(project_path)
    queue_room_tone_pools(project_path)
    handoff.keep_announced(app)

    with TestClient(app) as client:
        with client.websocket_connect(_host_ws_url(project_path)) as ws:
            _hello(ws)
            with coord.prepare_and_drain(source_dir, timeout_sec=5.0) as quiesced:
                with exclusive_relocation(source_ref, target_dir) as ownership:
                    os.rename(source_dir, target_dir)
                    with ownership.episode_at(target_dir):
                        quiesced.rebind(target_dir)
                    target_file = target_dir / project_path.name
                    handoff.set_served_project(app, target_file)

        # Retired path must never be recreated by stale warmers or announcements.
        handoff.keep_announced(app)
        assert not source_dir.exists()
        assert target_file.is_file()

        with client.websocket_connect(_host_ws_url(target_file)) as fresh:
            session_hello, _ = _hello(fresh)
            assert session_hello["type"] == "Snapshot"


def test_timeout_and_late_retired_generation_cleanup_preserve_replacement_presence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_path = _make_episode(tmp_path)
    ws_dir = project_path.parent
    coord = get_quiescence_coordinator()
    frame_entered = threading.Event()
    release_frame = threading.Event()
    original_apply = host.apply_ws_client_message
    blocked_once = False

    def block_first_apply(*args: Any, **kwargs: Any) -> Any:
        nonlocal blocked_once
        if not blocked_once:
            blocked_once = True
            frame_entered.set()
            assert release_frame.wait(_BARRIER_WAIT_SEC)
        return original_apply(*args, **kwargs)

    monkeypatch.setattr(host, "apply_ws_client_message", block_first_apply)

    try:
        with TestClient(create_app()) as client:
            old_cm = client.websocket_connect(_host_ws_url(project_path, client_id="owner-same"))
            old_ws = old_cm.__enter__()
            old_exited = False
            try:
                _hello(old_ws)
                old_ws.send_json(
                    {
                        "plane": "session",
                        "type": "Command",
                        "command_type": "SetPlayhead",
                        "payload": {"playhead_sec": 2.0},
                        "client_seq": 10,
                    }
                )
                assert frame_entered.wait(_BARRIER_WAIT_SEC)

                # Drain times out deterministically and rolls back to generation G + 1.
                with pytest.raises(QuiesceRefused) as refused:
                    coord.prepare_and_drain(ws_dir, timeout_sec=0.05)
                assert refused.value.outcome == QuiesceOutcome.TIMED_OUT
                assert refused.value.code == "project_busy"
                assert refused.value.retryable is True
                assert coord.state_of(ws_dir) == QuiesceState.ACTIVE
                assert coord.current_generation(ws_dir) == 2

                # Fresh socket connects at generation G + 1 with the SAME client_id and works.
                with client.websocket_connect(
                    _host_ws_url(project_path, client_id="owner-same")
                ) as fresh_ws:
                    _hello(fresh_ws)

                    # Release the retired generation G socket; its teardown MUST NOT remove G+1
                    # presence or touch fresh state.
                    release_frame.set()
                    with pytest.raises(WebSocketDisconnect) as closed:
                        for _ in range(10):
                            old_ws.receive_json()
                    assert closed.value.code == WS_CLOSE_RELOCATING
                    old_cm.__exit__(None, None, None)
                    old_exited = True

                    clients = SessionSyncService(load_project(project_path)).snapshot()["clients"]
                    assert any(row["client_id"] == "owner-same" for row in clients)

                    # Fresh G+1 socket can edit documents and submit session commands cleanly.
                    doc_resp = client.post(
                        "/api/document/command",
                        params={"path": str(project_path)},
                        json={
                            "type": "AddComment",
                            "payload": {
                                "body": "After timeout rollback",
                                "author": "Host",
                                "timeline_start": 1.0,
                            },
                            "client_id": "doc-owner-same",
                            "role": "viewer",
                            "client_seq": 1,
                        },
                    )
                    assert doc_resp.status_code == 200
                    fresh_ws.send_json(
                        {
                            "plane": "session",
                            "type": "Command",
                            "command_type": "SetPlayhead",
                            "payload": {"playhead_sec": 9.5},
                            "client_seq": 20,
                        }
                    )
                    echo = _drain_until(
                        fresh_ws, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
                    )
                    assert echo["snapshot"]["playhead_sec"] == 9.5
            finally:
                release_frame.set()
                if not old_exited:
                    old_cm.__exit__(None, None, None)
    finally:
        release_frame.set()


def test_deterministic_cancellation_before_rename_leaves_workspace_usable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_path = _make_episode(tmp_path)
    ws_dir = project_path.parent
    coord = get_quiescence_coordinator()
    frame_entered = threading.Event()
    release_frame = threading.Event()
    drain_started = threading.Event()
    cancelled = threading.Event()
    original_apply = host.apply_ws_client_message

    def paused_apply(*args: Any, **kwargs: Any) -> Any:
        frame_entered.set()
        assert release_frame.wait(_BARRIER_WAIT_SEC)
        return original_apply(*args, **kwargs)

    monkeypatch.setattr(host, "apply_ws_client_message", paused_apply)
    observer_reg = _wait_for_drain_request(ws_dir, drain_started)

    try:
        with TestClient(create_app()) as client:
            old_cm = client.websocket_connect(_host_ws_url(project_path, client_id="owner-cancel"))
            old_ws = old_cm.__enter__()
            try:
                _hello(old_ws)
                old_ws.send_json(
                    {
                        "plane": "session",
                        "type": "Command",
                        "command_type": "SetPlayhead",
                        "payload": {"playhead_sec": 1.5},
                        "client_seq": 10,
                    }
                )
                assert frame_entered.wait(_BARRIER_WAIT_SEC)

                with ThreadPoolExecutor(max_workers=1) as pool:
                    fut = pool.submit(
                        coord.prepare_and_drain,
                        ws_dir,
                        timeout_sec=5.0,
                        cancel_check=cancelled.is_set,
                    )
                    assert drain_started.wait(_BARRIER_WAIT_SEC)
                    cancelled.set()
                    with pytest.raises(QuiesceRefused) as refused:
                        fut.result(timeout=_BARRIER_WAIT_SEC)
                assert refused.value.outcome == QuiesceOutcome.CANCELLED
                assert refused.value.retryable is True
                assert coord.state_of(ws_dir) == QuiesceState.ACTIVE
                assert project_path.is_file()
            finally:
                release_frame.set()
                old_cm.__exit__(None, None, None)

            with client.websocket_connect(
                _host_ws_url(project_path, client_id="owner-after-cancel")
            ) as fresh:
                _hello(fresh)
                fresh.send_json(
                    {
                        "plane": "session",
                        "type": "Command",
                        "command_type": "SetPlayhead",
                        "payload": {"playhead_sec": 6.0},
                        "client_seq": 11,
                    }
                )
                echo = _drain_until(
                    fresh, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
                )
                assert echo["snapshot"]["playhead_sec"] == 6.0
    finally:
        release_frame.set()
        observer_reg.unregister()


def test_same_path_rollback_with_repoint_fault_preserves_sqlite_history_and_media(
    tmp_path: Path,
) -> None:
    project_path = _make_episode(tmp_path, "rollback_ep")
    source_dir = project_path.parent
    target_dir = tmp_path / "rollback_target"
    media_before = (source_dir / "raw" / "host.wav").read_bytes()

    ws = ProjectWorkspace.open(project_path)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate(
            "rename", "Rename before rollback", lambda p: setattr(p, "name", "Rolled Back Ep")
        )
    history_before = len(HistoryManager(ProjectStore(project_path)).list_entries(ws.project))
    source_ref = ws.project.workspace_ref
    assert source_ref is not None

    app = create_app(served_project=project_path)
    with TestClient(app) as client:
        old_cm = client.websocket_connect(_host_ws_url(project_path))
        old_ws = old_cm.__enter__()
        try:
            _hello(old_ws)
            old_ws.send_json(
                {
                    "plane": "session",
                    "type": "Command",
                    "command_type": "SetPlayhead",
                    "payload": {"playhead_sec": 3.5},
                    "client_seq": 10,
                }
            )
            sess_echo = _drain_until(
                old_ws, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
            )
            doc_resp = client.post(
                "/api/document/command",
                params={"path": str(project_path)},
                json={
                    "type": "AddComment",
                    "payload": {"body": "Keep me", "author": "Host", "timeline_start": 0.2},
                    "client_id": "doc-owner-1",
                    "role": "viewer",
                    "client_seq": 1,
                },
            )
            assert doc_resp.status_code == 200
            doc_applied = doc_resp.json()
            sess_cmd_id = sess_echo["command"]["command_id"]
            sess_seq = sess_echo["server_seq"]
            doc_cmd_id = doc_applied["command"]["command_id"]
            doc_seq = doc_applied["server_seq"]

            # Drain -> rename -> inject repoint failure -> rename back -> resume_original.
            with get_quiescence_coordinator().prepare_and_drain(
                source_dir, timeout_sec=5.0
            ) as quiesced:
                with exclusive_relocation(source_ref, target_dir) as ownership:
                    try:
                        os.rename(source_dir, target_dir)
                        raise RuntimeError("injected repoint fault")
                    except RuntimeError:
                        os.rename(target_dir, source_dir)
                        with ownership.episode_at(source_dir):
                            quiesced.resume_original()

            # Late frame attempt on the drained old socket cannot mutate restored state.
            with contextlib.suppress(Exception):
                old_ws.send_json(
                    {
                        "plane": "session",
                        "type": "Command",
                        "command_type": "SetPlayhead",
                        "payload": {"playhead_sec": 99.0},
                        "client_seq": 11,
                    }
                )
            with pytest.raises(WebSocketDisconnect) as closed:
                for _ in range(10):
                    old_ws.receive_json()
            assert closed.value.code == WS_CLOSE_RELOCATING
        finally:
            old_cm.__exit__(None, None, None)

        # Fresh socket on restored original path sees intact state and integrity checks pass.
        assert source_dir.is_dir() and not target_dir.exists()
        assert (source_dir / "raw" / "host.wav").read_bytes() == media_before
        restored_project = load_project(project_path)
        assert restored_project.name == "Rolled Back Ep"
        assert (
            len(HistoryManager(ProjectStore(project_path)).list_entries(restored_project))
            == history_before + 1
        )
        _sqlite_pragma_check(sync_db_path(restored_project))
        _sqlite_pragma_check(document_db_path(restored_project))

        sess_store = SessionSyncService(restored_project).store
        doc_store = DocumentSyncService.open(project_path).store
        assert sess_store.command_at(sess_seq)["command_id"] == sess_cmd_id
        assert doc_store.command_at(doc_seq)["command_id"] == doc_cmd_id
        assert SessionSyncService(restored_project).snapshot()["playhead_sec"] == 3.5

        with client.websocket_connect(_host_ws_url(project_path)) as fresh:
            session_hello, doc_hello = _hello(fresh)
            assert session_hello["snapshot"]["playhead_sec"] == 3.5
            assert doc_hello["snapshot"]["server_seq"] == doc_seq
            fresh.send_json(
                {
                    "plane": "session",
                    "type": "Command",
                    "command_type": "SetPlayhead",
                    "payload": {"playhead_sec": 5.0},
                    "client_seq": 20,
                }
            )
            echo = _drain_until(
                fresh, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
            )
            assert echo["snapshot"]["playhead_sec"] == 5.0


def test_multi_window_busy_jobs_and_active_record_room_refusals_preserve_live_sockets(
    tmp_path: Path, sample_wav: Path
) -> None:
    project_path = _make_episode(tmp_path, "guards_ep")
    ws_dir = project_path.parent
    proj = load_project(project_path)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())

    app = create_app()
    with TestClient(app) as client:
        # 1. Multi-window exclusion: two connected host tabs refuse with move_others_connected.
        with (
            client.websocket_connect(_host_ws_url(project_path, client_id="caller")) as caller_ws,
            client.websocket_connect(_host_ws_url(project_path, client_id="other")) as other_ws,
        ):
            _hello(caller_ws)
            _hello(other_ws)
            ws_open = ProjectWorkspace.open(project_path)
            with pytest.raises(MoveRefused) as others_exc:
                _refuse_if_busy(project_path, ws_open, jobs=None, caller_client_id="caller")
            assert others_exc.value.code == "move_others_connected"

        # 2. Busy job refusal via busy_check leaves live host socket undisturbed.
        class _BusyJobs:
            def status(self, _project: str) -> dict[str, Any]:
                return {"jobs": [{"status": "running", "kind": "pipeline"}]}

        with client.websocket_connect(_host_ws_url(project_path, client_id="caller")) as live_ws:
            _hello(live_ws)
            ws_open = ProjectWorkspace.open(project_path)
            with pytest.raises(QuiesceRefused) as busy_exc:
                get_quiescence_coordinator().prepare_and_drain(
                    ws_dir,
                    busy_check=lambda: _refuse_if_busy(
                        project_path, ws_open, jobs=_BusyJobs(), caller_client_id="caller"
                    ),
                )
            assert busy_exc.value.code == "move_busy_jobs"
            assert busy_exc.value.outcome == QuiesceOutcome.REFUSED
            # Socket stays open and usable after refusal.
            live_ws.send_json(
                {
                    "plane": "session",
                    "type": "Command",
                    "command_type": "SetPlayhead",
                    "payload": {"playhead_sec": 2.25},
                    "client_seq": 10,
                }
            )
            echo = _drain_until(
                live_ws, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
            )
            assert echo["snapshot"]["playhead_sec"] == 2.25

        # 3. Active recording room + live /api/rec/{token}/ws refuses with move_room_open
        # without interrupting either the guest record socket or the host socket.
        room = ShareService(ProjectWorkspace.open(project_path)).create_record_room()
        guest_token = room["guest"]["token"]
        with (
            client.websocket_connect(_host_ws_url(project_path, client_id="host-rec")) as host_ws,
            client.websocket_connect(f"/api/rec/{guest_token}/ws?name=Ava") as rec_ws,
        ):
            _hello(host_ws)
            rec_ws.send_json(
                {
                    "type": "Record",
                    "command_type": "Join",
                    "payload": {"display_name": "Ava"},
                    "client_seq": 1,
                }
            )
            _drain_until(rec_ws, lambda m: m.get("type") == "Snapshot")

            with pytest.raises(QuiesceRefused) as room_exc:
                get_quiescence_coordinator().prepare_and_drain(ws_dir, timeout_sec=5.0)
            assert room_exc.value.code == "move_room_open"
            assert room_exc.value.outcome == QuiesceOutcome.REFUSED
            assert room_exc.value.retryable is False
            assert get_quiescence_coordinator().state_of(ws_dir) == QuiesceState.ACTIVE

            # Active record guest socket is completely undisturbed and still accepts commands.
            rec_ws.send_json(
                {
                    "type": "Record",
                    "command_type": "Heartbeat",
                    "payload": {},
                    "client_seq": 2,
                }
            )
            hb_echo = _drain_until(rec_ws, lambda m: m.get("type") == "Echo")
            assert hb_echo["plane"] == "record"


def test_guest_review_ws_and_ended_record_ws_drain_and_reject_reconnects(
    tmp_path: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_path = _make_episode(tmp_path, "guest_drain_ep")
    ws_dir = project_path.parent
    proj = load_project(project_path)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())

    from podcast_mcp.services.collaboration import review_versions

    monkeypatch.setattr(
        review_versions.FFmpegEngine,
        "export_mp3",
        lambda self, wav, mp3, *, bitrate_kbps: mp3.write_bytes(b"mp3"),
    )
    monkeypatch.setattr(review_versions, "_SAFE_STALE_CLEANUP_SUPPORTED", True)
    monkeypatch.setattr(review_versions, "_SAFE_FAILED_CLEANUP_SUPPORTED", True)

    ws_open = ProjectWorkspace.open(project_path)
    with write_grant(WriteGrantKind.DISPATCHER):
        published = ReviewService(ws_open).publish(label="v1")
    share = ShareService(ProjectWorkspace.open(project_path)).create(
        capabilities=["view", "play", "comment"],
        review_version_id=str(published["id"]),
    )
    review_token = share["token"]

    app = create_app()
    with TestClient(app) as client:
        with client.websocket_connect(
            f"/api/review/{review_token}/daw/ws?client_id=guest-1&name=Guest"
        ) as guest_ws:
            first, second = guest_ws.receive_json(), guest_ws.receive_json()
            assert (first["plane"], first["type"]) == ("session", "Snapshot")
            assert (second["plane"], second["type"]) == ("document", "Snapshot")

            with quiesce_workspace(ws_dir, timeout_sec=5.0) as quiesced:
                assert quiesced.state == QuiesceState.DRAINED
                assert not cross_process_bridge().watching(str(ws_dir))
                assert get_hub().listener_count(str(ws_dir)) == 0

                with pytest.raises(WebSocketDisconnect) as closed:
                    for _ in range(10):
                        guest_ws.receive_json()
                assert closed.value.code == WS_CLOSE_RELOCATING

                # Reconnect during DRAINED is rejected with 1013.
                with pytest.raises(WebSocketDisconnect) as rejected:
                    with client.websocket_connect(
                        f"/api/review/{review_token}/daw/ws?client_id=guest-2"
                    ) as sock:
                        sock.receive_json()
                assert rejected.value.code == WS_CLOSE_BUSY

                quiesced.resume_original()

        # Ended record room socket drains cleanly and rejects reconnect while drained.
        room = ShareService(ProjectWorkspace.open(project_path)).create_record_room()
        rec_token = room["guest"]["token"]
        with client.websocket_connect(f"/api/rec/{rec_token}/ws?name=Ava") as rec_ws:
            # Revoke the room shares so the room is ended while socket is still open.
            share_svc = ShareService(ProjectWorkspace.open(project_path))
            for key in ("guest", "producer"):
                if key in room and room[key].get("token"):
                    share_svc.revoke(room[key]["token"])
            # Also mark the room ended in the store so is_current_room() is False.
            begin_record_session(load_project(project_path), session_id="ended-other")

            with quiesce_workspace(ws_dir, timeout_sec=5.0) as quiesced:
                assert quiesced.state == QuiesceState.DRAINED
                with pytest.raises(WebSocketDisconnect) as closed:
                    for _ in range(10):
                        rec_ws.receive_json()
                assert closed.value.code == WS_CLOSE_RELOCATING
                quiesced.resume_original()

        # Reconnect attempt on a live record link while workspace is DRAINED is rejected 1013.
        room2 = ShareService(ProjectWorkspace.open(project_path)).create_record_room()
        rec_token2 = room2["guest"]["token"]
        # Drain with no active record participant by draining before opening a record socket,
        # using a direct state check via drain_local_owners=False so we can assert admission 1013.
        with quiesce_workspace(ws_dir, timeout_sec=5.0, drain_local_owners=False) as quiesced:
            with pytest.raises(WebSocketDisconnect) as rejected_rec:
                with client.websocket_connect(f"/api/rec/{rec_token2}/ws?name=Ava") as sock:
                    sock.receive_json()
            assert rejected_rec.value.code == WS_CLOSE_BUSY
            quiesced.resume_original()


def test_normal_disconnect_and_replacement_presence_generation_preserved(tmp_path: Path) -> None:
    project_path = _make_episode(tmp_path, "presence_grace_ep")
    with TestClient(create_app()) as client:
        # Normal disconnect removes presence.
        with client.websocket_connect(_host_ws_url(project_path, client_id="owner-norm")) as sock:
            _hello(sock)
            assert any(
                row["client_id"] == "owner-norm"
                for row in SessionSyncService(load_project(project_path)).snapshot()["clients"]
            )
        assert not any(
            row["client_id"] == "owner-norm"
            for row in SessionSyncService(load_project(project_path)).snapshot()["clients"]
        )

        # #5199: replacement socket with same client_id keeps presence when older socket closes.
        first_cm = client.websocket_connect(_host_ws_url(project_path, client_id="owner-dup"))
        first_ws = first_cm.__enter__()
        first_exited = False
        try:
            _hello(first_ws)
            with client.websocket_connect(
                _host_ws_url(project_path, client_id="owner-dup")
            ) as second_ws:
                _hello(second_ws)
                first_cm.__exit__(None, None, None)
                first_exited = True
                assert any(
                    row["client_id"] == "owner-dup"
                    for row in SessionSyncService(load_project(project_path)).snapshot()["clients"]
                )
        finally:
            if not first_exited:
                first_cm.__exit__(None, None, None)
        assert not any(
            row["client_id"] == "owner-dup"
            for row in SessionSyncService(load_project(project_path)).snapshot()["clients"]
        )


def test_disconnecting_initiating_host_socket_does_not_cancel_authoritative_relocation(
    tmp_path: Path,
) -> None:
    project_path = _make_episode(tmp_path, "init_disconnect_ep")
    source_dir = project_path.parent
    target_dir = tmp_path / "init_disconnect_target"
    ws_open = ProjectWorkspace.open(project_path)
    source_ref = ws_open.project.workspace_ref
    assert source_ref is not None

    app = create_app(served_project=project_path)
    with TestClient(app) as client:
        init_cm = client.websocket_connect(_host_ws_url(project_path, client_id="initiator"))
        init_ws = init_cm.__enter__()
        _hello(init_ws)

        with get_quiescence_coordinator().prepare_and_drain(
            source_dir, timeout_sec=5.0
        ) as quiesced:
            # Initiating socket disconnects immediately after drain; relocation MUST finish.
            init_cm.__exit__(None, None, None)

            with exclusive_relocation(source_ref, target_dir) as ownership:
                os.rename(source_dir, target_dir)
                with ownership.episode_at(target_dir):
                    quiesced.rebind(target_dir)
                target_file = target_dir / project_path.name
                handoff.set_served_project(app, target_file)

        assert not source_dir.exists()
        assert target_file.is_file()
        assert normalize_workspace_path(target_dir) == target_dir.resolve()
        with client.websocket_connect(_host_ws_url(target_file, client_id="initiator")) as fresh:
            _hello(fresh)
            fresh.send_json(
                {
                    "plane": "session",
                    "type": "Command",
                    "command_type": "SetPlayhead",
                    "payload": {"playhead_sec": 8.0},
                    "client_seq": 10,
                }
            )
            echo = _drain_until(
                fresh, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
            )
            assert echo["snapshot"]["playhead_sec"] == 8.0


def test_ws_quiesce_participant_wait_in_flight_waits_for_abandoned_worker_thread() -> None:
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    async def _run() -> None:
        loop = asyncio.get_running_loop()

        async def _abandoning_runner(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
            thread = threading.Thread(target=fn, args=args, kwargs=kwargs, daemon=True)
            thread.start()
            await asyncio.Event().wait()

        participant = WsQuiesceParticipant(
            participant_id="abandoned-thread",
            loop=loop,
            threadpool_runner=_abandoning_runner,
        )

        def _work() -> None:
            entered.set()
            assert release.wait(_BARRIER_WAIT_SEC)
            finished.set()

        task = asyncio.create_task(participant.run_in_threadpool(_work))
        assert await asyncio.to_thread(entered.wait, _BARRIER_WAIT_SEC)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        wait_task = asyncio.create_task(participant.wait_in_flight())
        import anyio

        await anyio.lowlevel.checkpoint()
        assert not wait_task.done()
        release.set()
        await asyncio.wait_for(wait_task, timeout=_BARRIER_WAIT_SEC)
        assert finished.is_set()

    try:
        asyncio.run(_run())
    finally:
        release.set()
