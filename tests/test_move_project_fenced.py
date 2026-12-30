"""Deterministic fenced Move tests: quiescence, rollback, crash recovery, and concurrency (#5247)."""

from __future__ import annotations

import contextlib
import multiprocessing
import os
import sqlite3
import struct
import threading
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from podcast_mcp.engines import room_tone_pool
from podcast_mcp.gui.routes import handoff
from podcast_mcp.gui.routes.ws_quiescence import WS_CLOSE_RELOCATING
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import (
    MovePartial,
    MoveRefused,
    ProjectWorkspace,
    WorkspaceGeneration,
    get_quiescence_coordinator,
    is_workspace_admitting,
    move_episode_folder,
    recent_projects,
    reconcile_pending_relocations,
    studio_host_path,
)
from podcast_mcp.services.app import move_project as move_mod
from podcast_mcp.services.collaboration.review_shares import (
    RecordShareTarget,
    create_share,
    shares_path,
)
from podcast_mcp.services.collaboration.share_registry import (
    RECORD_REVIEW_VERSION_SENTINEL,
    SqliteShareRegistry,
    get_share_registry,
)
from podcast_mcp.services.collaboration.share_rows import read_rows, save_rows
from podcast_mcp.services.document import cross_process_bridge
from podcast_mcp.services.document_sync import document_db_path
from podcast_mcp.services.jobs import JobManager, JobSlotBusyError
from podcast_mcp.services.jobs import setup_runs as setup_runs_mod
from podcast_mcp.services.jobs.setup_runs import SetupRunQueue
from podcast_mcp.services.record.service import (
    RecordSessionService,
    reset_record_runtime_for_tests,
)
from podcast_mcp.services.session_sync import (
    SessionSyncService,
    cached_sync_store,
    cached_sync_store_if_exists,
    sync_db_path,
)
from podcast_mcp.util import workspace_admission
from podcast_mcp.util.project_state import project_commit_lock, render_lock
from podcast_mcp.util.relocation_intent import (
    clear_relocation_intent,
    find_ambiguous_relocation,
    list_relocation_intents,
    record_relocation_intent,
)
from podcast_mcp.util.workspace_admission import (
    StaleWorkspaceError,
    WorkspaceAuthorityError,
    WorkspaceCrossVolumeError,
    WorkspaceRef,
    exclusive_relocation,
    operation,
    reserve_workspace_directory,
)

_BARRIER_WAIT_SEC = 10.0
_CTX = multiprocessing.get_context("spawn")
LOOPBACK = ("127.0.0.1", 50000)


@pytest.fixture(autouse=True)
def _reset_fenced_move_state():
    get_quiescence_coordinator().reset_for_tests()
    cross_process_bridge().stop_all()
    reset_record_runtime_for_tests()
    for intent in list_relocation_intents():
        clear_relocation_intent(intent.intent_id)
    yield
    get_quiescence_coordinator().reset_for_tests()
    cross_process_bridge().stop_all()
    reset_record_runtime_for_tests()
    for intent in list_relocation_intents():
        clear_relocation_intent(intent.intent_id)


def _write_tone(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(48000)
        out.writeframes(struct.pack("<h", 1200) * 4800)


def _make_episode(root: Path, name: str = "ep") -> Path:
    folder = root / name
    _write_tone(folder / "raw" / "host.wav")
    project = EpisodeProject.create(name, str(folder))
    project.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=0.1, sample_rate=48000, channels=1),
        )
    )
    project.clips.append(
        Clip(id="host-clip", track_id="host", source_start=0, source_end=0.1, timeline_start=0)
    )
    project.ensure_dirs()
    return save_project(project).resolve()


def _host_ws_url(project_path: Path, *, client_id: str = "tab-a") -> str:
    return "/api/host/ws?" + urlencode(
        {
            "path": str(project_path),
            "client_id": client_id,
            "document_client_id": f"doc-{client_id}",
        }
    )


def _hello(socket: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    first, second = socket.receive_json(), socket.receive_json()
    assert (first["plane"], first["type"]) == ("session", "Snapshot")
    assert (second["plane"], second["type"]) == ("document", "Snapshot")
    return first, second


def _drain_until(socket: Any, predicate: Any, *, limit: int = 30) -> dict[str, Any]:
    for _ in range(limit):
        msg = socket.receive_json()
        if predicate(msg):
            return msg
    raise AssertionError("expected websocket frame not received")


def _sqlite_integrity_ok(db_path: Path) -> None:
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


def _seed_share(project: EpisodeProject, token: str) -> dict[str, Any]:
    row = {
        "id": f"id-{token}",
        "token": token,
        "project_workspace": str(Path(project.workspace_dir).resolve()),
        "review_version_id": "v1",
        "created_at": "2026-01-01T00:00:00+00:00",
        "last_used_at": "2026-01-01T00:00:00+00:00",
        "capabilities": ["play"],
    }
    get_share_registry().claim_active(row)
    path = shares_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    save_rows(path, [*read_rows(path), row])
    return row


def _post_doc_cmd(
    client: TestClient,
    project_path: Path,
    *,
    cmd_type: str,
    payload: dict[str, Any],
    client_id: str,
    client_seq: int,
) -> dict[str, Any]:
    resp = client.post(
        "/api/document/command",
        params={"path": str(project_path)},
        json={
            "type": cmd_type,
            "payload": payload,
            "client_id": client_id,
            "role": "viewer",
            "client_seq": client_seq,
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _child_mutate_after_signal(
    project_path_str: str,
    source_gen: str,
    child_ready: Any,
    try_mutate: Any,
    result_queue: Any,
) -> None:
    """Separate process that holds a pre-move WorkspaceRef and tries to mutate after Move."""
    project_path = Path(project_path_str)
    source_dir = project_path.parent
    ws = ProjectWorkspace.open(project_path)
    assert ws.project.workspace_ref is not None
    assert ws.project.workspace_ref.generation == source_gen
    child_ready.set()
    try_mutate.wait(20)
    try:
        with write_grant(WriteGrantKind.DISPATCHER):
            ws.mutate("child", "Child edit", lambda p: setattr(p, "name", "Child Overwrite"))
        result_queue.put(("mutated", source_dir.exists()))
    except StaleWorkspaceError as exc:
        result_queue.put(("stale", exc.code, source_dir.exists()))
    except BaseException as exc:
        result_queue.put(("error", type(exc).__name__, str(exc), source_dir.exists()))


def _child_open_source_while_fenced(
    source_dir_str: str,
    started: Any,
    result_queue: Any,
) -> None:
    """Separate process that tries to enter ``operation(source)`` while Move holds the fence."""
    source_dir = Path(source_dir_str)
    started.set()
    try:
        with operation(source_dir, timeout=5.0):
            result_queue.put(("admitted", source_dir.exists()))
    except StaleWorkspaceError as exc:
        result_queue.put(("stale", exc.code, source_dir.exists()))
    except BaseException as exc:
        result_queue.put(("error", type(exc).__name__, str(exc), source_dir.exists()))


# ---------------------------------------------------------------------------
# 1. Live host_ws -> Move -> fresh host_ws (heartbeat + edit + undo/redo) -> 2nd Move
# ---------------------------------------------------------------------------


def test_live_host_ws_move_rebind_edit_undo_redo_and_second_consecutive_move(
    tmp_path: Path,
) -> None:
    ep = _make_episode(tmp_path, "live_ep")
    dir1 = tmp_path / "dest_one"
    dir2 = tmp_path / "dest_two"
    dir1.mkdir()
    dir2.mkdir()
    app = create_app(served_project=ep)

    with TestClient(app, client=LOOPBACK) as client:
        with client.websocket_connect(_host_ws_url(ep, client_id="tab-a")) as ws1:
            _hello(ws1)
            res1 = client.post(
                "/api/project/move",
                json={"path": str(ep), "dest_parent": str(dir1), "client_id": "tab-a"},
            )
            assert res1.status_code == 200, res1.text
            moved1 = Path(res1.json()["project_path"])
            assert moved1.is_file()
            assert not ep.parent.exists()
            with pytest.raises(WebSocketDisconnect) as closed:
                for _ in range(10):
                    ws1.receive_json()
            assert closed.value.code == WS_CLOSE_RELOCATING

        # Zero ghost presence left behind for drained tab-a.
        snap_after_first = SessionSyncService(load_project(moved1)).snapshot()
        assert snap_after_first["clients"] == []

        # Fresh host_ws with a DIFFERENT client_id works for heartbeat, edit, undo, redo.
        with client.websocket_connect(_host_ws_url(moved1, client_id="tab-b")) as ws2:
            _hello(ws2)
            ws2.send_json({"plane": "session", "type": "Presence", "playhead_sec": 1.25})
            ws2.send_json(
                {
                    "plane": "session",
                    "type": "Command",
                    "command_type": "SetPlayhead",
                    "payload": {"playhead_sec": 3.5},
                    "client_seq": 1,
                }
            )
            echo = _drain_until(
                ws2, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
            )
            assert echo["snapshot"]["playhead_sec"] == 3.5

            _post_doc_cmd(
                client,
                moved1,
                cmd_type="AddComment",
                payload={"body": "Moved comment", "author": "Host", "timeline_start": 0.1},
                client_id="doc-tab-b",
                client_seq=1,
            )
            after_add = load_project(moved1)
            assert len(after_add.review.comments) == 1
            head_after_add = after_add.history.entries[after_add.history.cursor].id

            _post_doc_cmd(
                client,
                moved1,
                cmd_type="UndoHistory",
                payload={"expected_head_id": head_after_add},
                client_id="doc-tab-b",
                client_seq=2,
            )
            after_undo = load_project(moved1)
            assert len(after_undo.review.comments) == 0
            head_after_undo = after_undo.history.entries[after_undo.history.cursor].id

            _post_doc_cmd(
                client,
                moved1,
                cmd_type="RedoHistory",
                payload={"expected_head_id": head_after_undo},
                client_id="doc-tab-b",
                client_seq=3,
            )
            assert len(load_project(moved1).review.comments) == 1

            # Second consecutive Move succeeds with zero ghost presence or leaked handles.
            res2 = client.post(
                "/api/project/move",
                json={"path": str(moved1), "dest_parent": str(dir2), "client_id": "tab-b"},
            )
            assert res2.status_code == 200, res2.text
            moved2 = Path(res2.json()["project_path"])
            assert moved2.is_file()
            assert not moved1.parent.exists()
            with pytest.raises(WebSocketDisconnect) as closed2:
                for _ in range(10):
                    ws2.receive_json()
            assert closed2.value.code == WS_CLOSE_RELOCATING

    assert app.state.served_project == moved2
    assert SessionSyncService(load_project(moved2)).snapshot()["clients"] == []
    assert len(load_project(moved2).review.comments) == 1
    _sqlite_integrity_ok(sync_db_path(load_project(moved2)))
    _sqlite_integrity_ok(document_db_path(load_project(moved2)))


# ---------------------------------------------------------------------------
# 2. Rollback after post-rename fault with live host_ws -> heartbeat/edit -> retry succeeds
# ---------------------------------------------------------------------------


def test_rollback_with_live_host_ws_reopens_cleanly_and_retry_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ep = _make_episode(tmp_path, "rollback_ws")
    dest = tmp_path / "dest"
    dest.mkdir()
    app = create_app(served_project=ep)

    real_rebase = SqliteShareRegistry.rebase_workspace
    fail_once = {"armed": True}

    def flaky_rebase(self: SqliteShareRegistry, old: str, new: str) -> None:
        if fail_once["armed"]:
            fail_once["armed"] = False
            raise RuntimeError("injected post-rename registry fault")
        real_rebase(self, old, new)

    monkeypatch.setattr(SqliteShareRegistry, "rebase_workspace", flaky_rebase)

    with TestClient(app, client=LOOPBACK) as client:
        with client.websocket_connect(_host_ws_url(ep, client_id="tab-a")) as ws1:
            _hello(ws1)
            res_fail = client.post(
                "/api/project/move",
                json={"path": str(ep), "dest_parent": str(dest), "client_id": "tab-a"},
            )
            assert res_fail.status_code == 500
            assert res_fail.headers.get("x-sharecut-error-code") == "move_failed"
            assert ep.is_file()
            assert list(dest.iterdir()) == []
            assert app.state.served_project == ep
            with pytest.raises(WebSocketDisconnect) as closed:
                for _ in range(10):
                    ws1.receive_json()
            assert closed.value.code == WS_CLOSE_RELOCATING

        # Fresh host_ws on restored source works cleanly (no #5237 closed-SQLite heartbeat error).
        with client.websocket_connect(_host_ws_url(ep, client_id="tab-a")) as ws2:
            _hello(ws2)
            ws2.send_json({"plane": "session", "type": "Presence", "playhead_sec": 2.0})
            ws2.send_json(
                {
                    "plane": "session",
                    "type": "Command",
                    "command_type": "SetPlayhead",
                    "payload": {"playhead_sec": 4.75},
                    "client_seq": 5,
                }
            )
            echo = _drain_until(
                ws2, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
            )
            assert echo["snapshot"]["playhead_sec"] == 4.75

            _post_doc_cmd(
                client,
                ep,
                cmd_type="AddComment",
                payload={"body": "After rollback", "author": "Host", "timeline_start": 0.2},
                client_id="doc-tab-a",
                client_seq=1,
            )

            # Retry Move now succeeds cleanly.
            res_ok = client.post(
                "/api/project/move",
                json={"path": str(ep), "dest_parent": str(dest), "client_id": "tab-a"},
            )
            assert res_ok.status_code == 200, res_ok.text
            moved = Path(res_ok.json()["project_path"])
            assert moved.is_file()
            assert not ep.parent.exists()
            assert len(load_project(moved).review.comments) == 1


# ---------------------------------------------------------------------------
# 3. Rollback with destination SQLite stores opened before reverse rename
# ---------------------------------------------------------------------------


def test_rollback_drains_destination_sqlite_stores_before_reverse_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ep = _make_episode(tmp_path, "dest_drain")
    dest = tmp_path / "dest"
    dest.mkdir()
    opened_stores: list[Any] = []
    reverse_rename_saw_closed: list[bool] = []

    real_rename = os.rename

    def checked_rename(src: os.PathLike[str] | str, dst: os.PathLike[str] | str) -> None:
        if Path(dst) == ep.parent and opened_stores:
            reverse_rename_saw_closed.append(
                all(not store._connection_finalizer.alive for store in opened_stores)
            )
        real_rename(src, dst)

    monkeypatch.setattr(move_mod.os, "rename", checked_rename)

    def faulty_on_moved(_old: Path, target_file: Path, _source_ref: WorkspaceRef | None) -> None:
        # Runs inside ownership.episode_at(target): opens a cached SQLite store under
        # destination before failing, so rollback MUST drain it before reverse rename.
        db_path = target_file.parent / "artifacts" / "session" / "sync.db"
        store = cached_sync_store(db_path, enforce_command_ids=True, workspace_ref=None)
        opened_stores.append(store)
        assert store._connection_finalizer.alive
        raise RuntimeError("on_moved failed after opening destination store")

    with pytest.raises(MoveRefused) as exc_info:
        move_episode_folder(
            ep,
            str(dest),
            jobs=None,
            caller_client_id=None,
            serve=lambda _p: None,
            on_moved=faulty_on_moved,
        )

    assert exc_info.value.code == "move_failed"
    assert ep.is_file()
    assert list(dest.iterdir()) == []
    assert len(opened_stores) == 1
    assert reverse_rename_saw_closed == [True]
    assert not opened_stores[0]._connection_finalizer.alive
    assert list_relocation_intents() == []


# ---------------------------------------------------------------------------
# 4. Fault injection at EACH repoint step + blocked reverse rename + recreated source
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fail_step", ["rebase", "serve", "recent", "on_moved"])
def test_fault_injection_at_each_external_repoint_step_rolls_back_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_step: str
) -> None:
    ep = _make_episode(tmp_path, f"fault_{fail_step}")
    dest = tmp_path / "dest"
    dest.mkdir()
    project = ProjectWorkspace.open(ep).project
    share = _seed_share(project, f"tok-{fail_step}")
    recent_projects.record_recent(ep)

    served_history: list[Path] = [ep]
    on_moved_calls: list[tuple[Path, Path]] = []
    real_rebase = SqliteShareRegistry.rebase_workspace
    real_record_recent = move_mod.record_recent

    if fail_step == "rebase":

        def fail_rebase(self: SqliteShareRegistry, old: str, new: str) -> None:
            raise RuntimeError("rebase fault")

        monkeypatch.setattr(SqliteShareRegistry, "rebase_workspace", fail_rebase)

    if fail_step == "recent":
        armed = {"fail": True}

        def fail_recent(path: Path | str, *, now: Any = None) -> None:
            if armed["fail"]:
                armed["fail"] = False
                raise RuntimeError("recent fault")
            real_record_recent(path, now=now)

        monkeypatch.setattr(move_mod, "record_recent", fail_recent)

    def serve(path: Path) -> None:
        served_history.append(path)
        if fail_step == "serve" and path != ep:
            raise RuntimeError("serve fault")

    def on_moved(old: Path, new: Path, _ref: WorkspaceRef | None) -> None:
        on_moved_calls.append((old, new))
        if fail_step == "on_moved":
            raise RuntimeError("on_moved fault")

    with pytest.raises(MoveRefused) as exc_info:
        move_episode_folder(
            ep,
            str(dest),
            jobs=None,
            caller_client_id=None,
            serve=serve,
            on_moved=on_moved,
        )

    assert exc_info.value.code == "move_failed"
    assert ep.is_file()
    assert list(dest.iterdir()) == []
    assert list_relocation_intents() == []
    assert [e.path for e in recent_projects.read_recent()] == [str(ep)]
    row = get_share_registry().get_active(share["token"])
    assert row is not None and row["project_workspace"] == str(ep.parent)
    if fail_step in ("recent", "on_moved"):
        assert served_history[-1] == ep
    elif fail_step == "rebase":
        assert served_history == [ep]
    if fail_step != "on_moved":
        assert on_moved_calls == []
    monkeypatch.setattr(SqliteShareRegistry, "rebase_workspace", real_rebase)


def test_recreated_source_before_reverse_rename_never_overwrites_and_marks_ambiguous(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ep = _make_episode(tmp_path, "recreated_src")
    dest = tmp_path / "dest"
    dest.mkdir()
    served: list[Path] = []
    recreated_sentinel = ep.parent / "brand_new_file.txt"

    def sabotage_rebase(self: SqliteShareRegistry, old: str, new: str) -> None:
        if not ep.parent.exists():
            ep.parent.mkdir()
            recreated_sentinel.write_text("do-not-overwrite", encoding="utf-8")
        raise RuntimeError("registry fault after source recreated")

    monkeypatch.setattr(SqliteShareRegistry, "rebase_workspace", sabotage_rebase)

    with pytest.raises(MovePartial) as exc_info:
        move_episode_folder(
            ep,
            str(dest),
            jobs=None,
            caller_client_id=None,
            serve=served.append,
        )

    target_file = dest / ep.parent.name / "episode.sharecut"
    assert exc_info.value.project_path == target_file
    assert target_file.is_file()
    assert recreated_sentinel.read_text(encoding="utf-8") == "do-not-overwrite"
    assert served[-1] == target_file
    ambiguous = find_ambiguous_relocation(ep.parent, target_file.parent)
    assert ambiguous is not None
    assert ambiguous.phase == "ambiguous"


# ---------------------------------------------------------------------------
# 5. Reservation squatter & Windows cross-volume / non-NTFS distinction
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["populate", "replace_dir", "replace_file"])
def test_reservation_squatter_is_refused_and_never_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    ep = _make_episode(tmp_path, f"squat_{mode}")
    dest = tmp_path / "dest"
    dest.mkdir()
    squat_marker = "keep-squatter-intact"
    real_reserve = move_mod._reserve_owned

    def reserve_then_squat(
        parent: Path, name: str, *, deadline: float
    ) -> tuple[Path, WorkspaceRef]:
        target, ref = real_reserve(parent, name, deadline=deadline)
        if mode == "populate":
            (target / "squatter.txt").write_text(squat_marker, encoding="utf-8")
        elif mode == "replace_dir":
            os.rmdir(target)
            target.mkdir()
            (target / "other.txt").write_text(squat_marker, encoding="utf-8")
        else:
            os.rmdir(target)
            target.write_text(squat_marker, encoding="utf-8")
        return target, ref

    monkeypatch.setattr(move_mod, "_reserve_owned", reserve_then_squat)

    with pytest.raises(MoveRefused) as exc_info:
        move_episode_folder(ep, str(dest), jobs=None, caller_client_id=None, serve=lambda _p: None)

    assert exc_info.value.code == "move_dest_exists"
    assert ep.is_file()
    squatted = dest / ep.parent.name
    if mode == "populate":
        assert (squatted / "squatter.txt").read_text(encoding="utf-8") == squat_marker
    elif mode == "replace_dir":
        assert (squatted / "other.txt").read_text(encoding="utf-8") == squat_marker
    else:
        assert squatted.read_text(encoding="utf-8") == squat_marker


def test_windows_cross_volume_maps_to_move_cross_volume_and_non_ntfs_stays_authority_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ep = _make_episode(tmp_path, "win_vol")
    dest = tmp_path / "dest"
    dest.mkdir()
    ws = ProjectWorkspace.open(ep)
    assert ws.project.workspace_ref is not None

    monkeypatch.setattr(workspace_admission, "_filesystem_kernel", lambda: "nt")
    monkeypatch.setattr(
        workspace_admission,
        "_windows_local_ntfs",
        lambda path: (
            "vol-a" if ep.parent.name in str(path) and "dest" not in str(path) else "vol-b"
        ),
    )

    with pytest.raises(WorkspaceCrossVolumeError) as direct_exc:
        with exclusive_relocation(ws.project.workspace_ref, dest / ep.parent.name):
            pass
    assert direct_exc.value.code == "move_cross_volume"

    with pytest.raises(MoveRefused) as move_exc:
        move_episode_folder(ep, str(dest), jobs=None, caller_client_id=None, serve=lambda _p: None)
    assert move_exc.value.code == "move_cross_volume"
    assert ep.is_file()
    assert list(dest.iterdir()) == []

    # Non-NTFS / missing volume info still raises WorkspaceAuthorityError(project_unreadable).
    def fail_ntfs(_path: Path) -> str:
        raise workspace_admission._unavailable()

    monkeypatch.setattr(workspace_admission, "_windows_local_ntfs", fail_ntfs)
    with pytest.raises(WorkspaceAuthorityError) as auth_exc:
        with exclusive_relocation(ws.project.workspace_ref, dest / ep.parent.name):
            pass
    assert not isinstance(auth_exc.value, WorkspaceCrossVolumeError)
    assert auth_exc.value.code == "project_unreadable"


# ---------------------------------------------------------------------------
# 6. Vacated source path reuse + stale ProjectWorkspace rejection
# ---------------------------------------------------------------------------


def test_vacated_source_path_reuse_succeeds_while_stale_workspace_fails_closed(
    tmp_path: Path,
) -> None:
    ep = _make_episode(tmp_path, "vacated_ep")
    source_dir = ep.parent
    dest = tmp_path / "dest"
    dest.mkdir()

    stale_ws = ProjectWorkspace.open(ep)
    result = move_episode_folder(
        ep, str(dest), jobs=None, caller_client_id=None, serve=lambda _p: None
    )
    assert result.project_path.is_file()
    assert not source_dir.exists()

    # Stale handle from before Move cannot mutate or reload and does not recreate old path.
    with pytest.raises(StaleWorkspaceError):
        with write_grant(WriteGrantKind.DISPATCHER):
            stale_ws.mutate("stale", "Stale write", lambda p: setattr(p, "name", "Stale"))
    with pytest.raises(StaleWorkspaceError):
        stale_ws.reload()
    assert not source_dir.exists()

    # Creating a brand-new episode at the vacated source path reactivates at G + 1.
    with write_grant(WriteGrantKind.DISPATCHER):
        fresh_ws = ProjectWorkspace.create(source_dir, name="Fresh Episode")
    assert is_workspace_admitting(source_dir)
    assert not room_tone_pool.is_workspace_room_tone_paused(source_dir)
    reopened = ProjectWorkspace.open(fresh_ws.path)
    assert reopened.project.name == "Fresh Episode"

    # Fresh host_ws connects cleanly on the reused path.
    app = create_app(served_project=fresh_ws.path)
    with TestClient(app, client=LOOPBACK) as client:
        with client.websocket_connect(_host_ws_url(fresh_ws.path, client_id="reused-tab")) as ws:
            _hello(ws)
            ws.send_json(
                {
                    "plane": "session",
                    "type": "Command",
                    "command_type": "SetPlayhead",
                    "payload": {"playhead_sec": 7.5},
                    "client_seq": 1,
                }
            )
            echo = _drain_until(
                ws, lambda m: m.get("plane") == "session" and m.get("type") == "Echo"
            )
            assert echo["snapshot"]["playhead_sec"] == 7.5

    # The pre-move stale handle is STILL rejected even though a new episode occupies source_dir.
    with pytest.raises(StaleWorkspaceError):
        with write_grant(WriteGrantKind.DISPATCHER):
            stale_ws.mutate("stale2", "Stale write 2", lambda p: setattr(p, "name", "Hijack"))
    assert load_project(fresh_ws.path).name == "Fresh Episode"


# ---------------------------------------------------------------------------
# 7. Concurrency, barriers, job/room races, unrelated moves, and real subprocess
# ---------------------------------------------------------------------------


def test_render_lock_and_commit_lock_bounded_wait_and_release_before_fence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ep = _make_episode(tmp_path, "lock_ep")
    dest = tmp_path / "dest"
    dest.mkdir()
    project = ProjectWorkspace.open(ep).project
    monkeypatch.setattr(move_mod, "LOCK_WAIT_SEC", 0.2)

    # 1. Held render_lock past budget -> bounded project_busy, no deadlock, dest clean.
    entered, release = threading.Event(), threading.Event()

    def hold_render() -> None:
        with render_lock(project):
            entered.set()
            release.wait(_BARRIER_WAIT_SEC)

    t = threading.Thread(target=hold_render)
    t.start()
    try:
        assert entered.wait(_BARRIER_WAIT_SEC)
        with pytest.raises(MoveRefused) as busy:
            move_episode_folder(
                ep, str(dest), jobs=None, caller_client_id=None, serve=lambda _p: None
            )
        assert busy.value.code == "project_busy"
        assert list(dest.iterdir()) == []
    finally:
        release.set()
        t.join(timeout=_BARRIER_WAIT_SEC)

    # 2. Held commit lock released once Move enters drain -> Move waits and succeeds!
    monkeypatch.setattr(move_mod, "LOCK_WAIT_SEC", 5.0)
    entered2, drain_seen = threading.Event(), threading.Event()

    class _Observer:
        participant_id = "commit-release-observer"

        def request_drain(self, token: WorkspaceGeneration, deadline: float) -> None:
            del token, deadline
            drain_seen.set()

        def wait_drained(self, token: WorkspaceGeneration, deadline: float) -> bool:
            del token, deadline
            return True

    reg = get_quiescence_coordinator().register_participant(ep.parent, _Observer())

    def hold_commit_until_drain() -> None:
        with project_commit_lock(project):
            entered2.set()
            drain_seen.wait(_BARRIER_WAIT_SEC)

    t2 = threading.Thread(target=hold_commit_until_drain)
    t2.start()
    try:
        assert entered2.wait(_BARRIER_WAIT_SEC)
        moved = move_episode_folder(
            ep, str(dest), jobs=None, caller_client_id=None, serve=lambda _p: None
        )
        assert moved.project_path.is_file()
        assert not ep.parent.exists()
    finally:
        drain_seen.set()
        reg.unregister()
        t2.join(timeout=_BARRIER_WAIT_SEC)


def test_job_spawn_and_adopt_refused_while_draining_and_record_room_bypasses_sid_cache(
    tmp_path: Path,
) -> None:
    ep = _make_episode(tmp_path, "race_ep")
    dest = tmp_path / "dest"
    dest.mkdir()
    ws = ProjectWorkspace.open(ep)
    jobs = JobManager()

    # Prime the 0.5s _SID_CACHE with None, then immediately open a record room.
    assert RecordSessionService.active_session_id(ws.project) is None
    create_share(
        ws.project,
        review_version_id=RECORD_REVIEW_VERSION_SENTINEL,
        kind="record",
        record=RecordShareTarget(role="guest", session_id="fresh-room-1"),
    )
    # Without bypass_cache it would still read cached None; Move MUST bypass and refuse.
    with pytest.raises(MoveRefused) as room_exc:
        move_episode_folder(ep, str(dest), jobs=jobs, caller_client_id=None, serve=lambda _p: None)
    assert room_exc.value.code == "move_room_open"

    # While workspace is draining, both JobManager._spawn and adopt_agent_job refuse immediately.
    ep2 = _make_episode(tmp_path, "job_fence_ep")
    dest2 = tmp_path / "dest2"
    dest2.mkdir()
    in_drain, allow_finish = threading.Event(), threading.Event()

    class _BarrierParticipant:
        participant_id = "job-race-barrier"

        def request_drain(self, token: WorkspaceGeneration, deadline: float) -> None:
            del token, deadline
            in_drain.set()

        def wait_drained(self, token: WorkspaceGeneration, deadline: float) -> bool:
            del token
            return allow_finish.wait(max(0.0, deadline - __import__("time").monotonic()))

    reg = get_quiescence_coordinator().register_participant(ep2.parent, _BarrierParticipant())
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(
                move_episode_folder,
                ep2,
                str(dest2),
                jobs=jobs,
                caller_client_id=None,
                serve=lambda _p: None,
            )
            assert in_drain.wait(_BARRIER_WAIT_SEC)

            with pytest.raises(JobSlotBusyError) as spawn_exc:
                jobs.start(ep2)
            assert spawn_exc.value.code == "project_busy"

            with pytest.raises(JobSlotBusyError) as adopt_exc:
                jobs.adopt_agent_job(tool_id="t", label="Agent", claim="c1", project_path=str(ep2))
            assert adopt_exc.value.code == "project_busy"

            allow_finish.set()
            moved = fut.result(timeout=_BARRIER_WAIT_SEC)
        assert moved.project_path.is_file()
    finally:
        allow_finish.set()
        reg.unregister()


def test_simultaneous_same_episode_moves_and_concurrent_unrelated_move(tmp_path: Path) -> None:
    ep = _make_episode(tmp_path, "shared_ep")
    unrelated = _make_episode(tmp_path, "unrelated_ep")
    dest_a = tmp_path / "dest_a"
    dest_b = tmp_path / "dest_b"
    dest_u = tmp_path / "dest_u"
    for d in (dest_a, dest_b, dest_u):
        d.mkdir()

    # Unrelated workspace moves concurrently while shared_ep is paused in drain.
    in_drain, release_drain = threading.Event(), threading.Event()

    class _PauseShared:
        participant_id = "pause-shared"

        def request_drain(self, token: WorkspaceGeneration, deadline: float) -> None:
            del token, deadline
            in_drain.set()

        def wait_drained(self, token: WorkspaceGeneration, deadline: float) -> bool:
            del token
            return release_drain.wait(max(0.0, deadline - __import__("time").monotonic()))

    reg = get_quiescence_coordinator().register_participant(ep.parent, _PauseShared())
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_shared = pool.submit(
                move_episode_folder,
                ep,
                str(dest_a),
                jobs=None,
                caller_client_id=None,
                serve=lambda _p: None,
            )
            assert in_drain.wait(_BARRIER_WAIT_SEC)

            # Unrelated workspace moves right through without blocking on shared_ep.
            moved_u = move_episode_folder(
                unrelated, str(dest_u), jobs=None, caller_client_id=None, serve=lambda _p: None
            )
            assert moved_u.project_path.is_file()

            # Second simultaneous move of shared_ep fails cleanly with project_busy.
            with pytest.raises(MoveRefused) as second_exc:
                move_episode_folder(
                    ep, str(dest_b), jobs=None, caller_client_id=None, serve=lambda _p: None
                )
            assert second_exc.value.code == "project_busy"

            release_drain.set()
            moved_shared = fut_shared.result(timeout=_BARRIER_WAIT_SEC)
        assert moved_shared.project_path.is_file()
        assert list(dest_b.iterdir()) == []
    finally:
        release_drain.set()
        reg.unregister()


def test_real_subprocess_cannot_mutate_or_recreate_source_across_fenced_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ep = _make_episode(tmp_path, "subproc_ep")
    dest = tmp_path / "dest"
    dest.mkdir()
    ws = ProjectWorkspace.open(ep)
    assert ws.project.workspace_ref is not None

    child_ready = _CTX.Event()
    try_mutate = _CTX.Event()
    mutate_results: Any = _CTX.Queue()
    p1 = _CTX.Process(
        target=_child_mutate_after_signal,
        args=(
            str(ep),
            ws.project.workspace_ref.generation,
            child_ready,
            try_mutate,
            mutate_results,
        ),
    )

    open_started = _CTX.Event()
    open_results: Any = _CTX.Queue()
    p2 = _CTX.Process(
        target=_child_open_source_while_fenced,
        args=(str(ep.parent), open_started, open_results),
    )

    real_rename = move_mod._rename
    in_fence_started = False

    def rename_and_launch_peer(
        source: Path,
        target: Path,
        *,
        ownership: Any,
        reservation: WorkspaceRef,
    ) -> None:
        nonlocal in_fence_started
        real_rename(source, target, ownership=ownership, reservation=reservation)
        if not in_fence_started:
            in_fence_started = True
            p2.start()
            assert open_started.wait(20)
            try_mutate.set()

    monkeypatch.setattr(move_mod, "_rename", rename_and_launch_peer)

    p1.start()
    try:
        assert child_ready.wait(20)
        moved = move_episode_folder(
            ep, str(dest), jobs=None, caller_client_id=None, serve=lambda _p: None
        )
        p1.join(timeout=20)
        p2.join(timeout=20)
        assert p1.exitcode == 0
        assert p2.exitcode == 0
        assert mutate_results.get(timeout=5) == ("stale", "project_not_found", False)
        assert open_results.get(timeout=5) == ("stale", "project_not_found", False)
        assert moved.project_path.is_file()
        assert not ep.parent.exists()
        assert load_project(moved.project_path).name == "subproc_ep"
    finally:
        try_mutate.set()
        for proc in (p1, p2):
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=5)


# ---------------------------------------------------------------------------
# 8. Durable crash recovery (prepared, renamed/repointing, ambiguous + lifespan)
# ---------------------------------------------------------------------------


def test_crash_recovery_prepared_phase_cleans_empty_reservation_and_restores_source(
    tmp_path: Path,
) -> None:
    ep = _make_episode(tmp_path, "crash_prepared")
    dest = tmp_path / "dest"
    dest.mkdir()
    ws = ProjectWorkspace.open(ep)
    assert ws.project.workspace_ref is not None
    source_id = workspace_admission._directory_identity(ep.parent, require_birth=True)
    assert source_id is not None

    target_dir = dest / ep.parent.name
    reservation = reserve_workspace_directory(target_dir)
    res_id = workspace_admission._directory_identity(target_dir, require_birth=True)
    assert res_id is not None

    record_relocation_intent(
        source_path=ep.parent,
        target_path=target_dir,
        directory_identity=source_id,
        source_generation=ws.project.workspace_ref.generation,
        target_generation="target-gen-unused",
        reservation_identity=res_id,
        phase="prepared",
    )

    assert reconcile_pending_relocations() == []
    assert list_relocation_intents() == []
    assert ep.is_file()
    assert not target_dir.exists()
    assert ProjectWorkspace.open(ep).project.workspace_ref == ws.project.workspace_ref
    # Idempotent second run.
    assert reconcile_pending_relocations() == []
    assert reservation.path == workspace_admission._location(target_dir)


def test_crash_recovery_renamed_repointing_updates_shares_recents_and_setup_runs_idempotently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ep = _make_episode(tmp_path, "crash_renamed")
    dest = tmp_path / "dest"
    dest.mkdir()
    ws = ProjectWorkspace.open(ep)
    assert ws.project.workspace_ref is not None
    source_gen = ws.project.workspace_ref.generation
    source_id = workspace_admission._directory_identity(ep.parent, require_birth=True)
    assert source_id is not None

    share = _seed_share(ws.project, "crash-share-slug")
    recent_projects.record_recent(ep)
    monkeypatch.setattr(setup_runs_mod, "_models_ready", lambda _entry: False)
    queue = SetupRunQueue(JobManager(), tmp_path / "setup-runs.json")
    assert queue.enqueue(ep)

    target_dir = dest / ep.parent.name
    target_file = target_dir / "episode.sharecut"
    os.rename(ep.parent, target_dir)

    record_relocation_intent(
        source_path=ep.parent,
        target_path=target_dir,
        directory_identity=source_id,
        source_generation=source_gen,
        target_generation="recovered-target-gen",
        reservation_identity=None,
        phase="repointing",
    )

    assert reconcile_pending_relocations(setup_runs=queue) == []
    assert list_relocation_intents() == []

    # Authority committed at target with recovered-target-gen; shares/recents/setup_runs follow.
    reopened = ProjectWorkspace.open(target_file)
    assert reopened.project.workspace_ref is not None
    assert reopened.project.workspace_ref.generation == "recovered-target-gen"
    row = get_share_registry().get_active(share["token"])
    assert row is not None and row["project_workspace"] == str(target_dir)
    assert [e.path for e in recent_projects.read_recent()] == [str(target_file)]
    [queued] = queue._read()
    assert queued.path == target_file
    assert queued.generation == "recovered-target-gen"

    # Running reconciliation a second time is a clean no-op.
    assert reconcile_pending_relocations(setup_runs=queue) == []
    assert [e.path for e in recent_projects.read_recent()] == [str(target_file)]


def test_crash_recovery_runs_on_gui_lifespan_startup(tmp_path: Path) -> None:
    ep = _make_episode(tmp_path, "lifespan_crash")
    dest = tmp_path / "dest"
    dest.mkdir()
    ws = ProjectWorkspace.open(ep)
    assert ws.project.workspace_ref is not None
    source_id = workspace_admission._directory_identity(ep.parent, require_birth=True)
    assert source_id is not None
    recent_projects.record_recent(ep)

    target_dir = dest / ep.parent.name
    target_file = target_dir / "episode.sharecut"
    os.rename(ep.parent, target_dir)
    record_relocation_intent(
        source_path=ep.parent,
        target_path=target_dir,
        directory_identity=source_id,
        source_generation=ws.project.workspace_ref.generation,
        target_generation="lifespan-target-gen",
        phase="renamed",
    )

    with TestClient(create_app(), client=LOOPBACK):
        pass

    assert list_relocation_intents() == []
    assert [e.path for e in recent_projects.read_recent()] == [str(target_file)]


def test_crash_recovery_ambiguous_fails_closed_deletes_nothing_and_blocks_subsequent_move(
    tmp_path: Path,
) -> None:
    ep = _make_episode(tmp_path, "ambig_ep")
    dest = tmp_path / "dest"
    dest.mkdir()
    ws = ProjectWorkspace.open(ep)
    assert ws.project.workspace_ref is not None
    source_id = workspace_admission._directory_identity(ep.parent, require_birth=True)
    assert source_id is not None

    # Create conflicting populated directory at target while source still exists.
    conflict_target = dest / ep.parent.name
    conflict_target.mkdir()
    conflict_file = conflict_target / "conflicting.txt"
    conflict_file.write_text("keep-me", encoding="utf-8")

    record_relocation_intent(
        source_path=ep.parent,
        target_path=conflict_target,
        directory_identity=source_id,
        source_generation=ws.project.workspace_ref.generation,
        target_generation="unused-gen",
        reservation_identity=None,
        phase="renamed",
    )

    ambiguous = reconcile_pending_relocations()
    assert len(ambiguous) == 1
    assert ambiguous[0].phase == "ambiguous"
    assert ep.is_file()
    assert conflict_file.read_text(encoding="utf-8") == "keep-me"

    # Subsequent Move touching this episode refuses fail-closed with move_failed.
    with pytest.raises(MoveRefused) as exc_info:
        move_episode_folder(ep, str(dest), jobs=None, caller_client_id=None, serve=lambda _p: None)
    assert exc_info.value.code == "move_failed"
    assert ep.is_file()
    assert conflict_file.read_text(encoding="utf-8") == "keep-me"


# ---------------------------------------------------------------------------
# 9. set_served_project warmup & announcement suppression until authoritative commit
# ---------------------------------------------------------------------------


def test_served_project_defers_room_tone_warmup_and_announcement_until_commit_or_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ep = _make_episode(tmp_path, "warmup_ep")
    dest = tmp_path / "dest"
    dest.mkdir()
    app = create_app(served_project=ep)
    app.state.studio_host.port = 9999
    handoff.keep_announced(app)
    assert studio_host_path(ep).is_file()

    warmup_calls: list[tuple[Path, bool]] = []
    announce_calls: list[tuple[Path, bool]] = []
    real_announce = handoff.announce_studio_host

    def spy_queue_pools(project_path: Path) -> None:
        # Record whether exclusive_relocation is still active (target still has warmup_suspended).
        warmup_calls.append((Path(project_path), is_workspace_admitting(Path(project_path).parent)))

    def spy_announce(project_path: Path, host: Any) -> Path:
        announce_calls.append(
            (Path(project_path), is_workspace_admitting(Path(project_path).parent))
        )
        return real_announce(project_path, host)

    monkeypatch.setattr(handoff, "queue_room_tone_pools", spy_queue_pools)
    monkeypatch.setattr(handoff, "announce_studio_host", spy_announce)

    # 1. Rollback case: queue_room_tone_pools and announce_studio_host MUST NOT fire on target,
    # only on restored source after resume_original.
    real_rebase = SqliteShareRegistry.rebase_workspace
    fail_once = {"armed": True}

    def fail_first_rebase(self: SqliteShareRegistry, old: str, new: str) -> None:
        if fail_once["armed"]:
            fail_once["armed"] = False
            raise RuntimeError("trigger rollback")
        real_rebase(self, old, new)

    monkeypatch.setattr(SqliteShareRegistry, "rebase_workspace", fail_first_rebase)

    with TestClient(app, client=LOOPBACK) as client:
        res_fail = client.post(
            "/api/project/move",
            json={"path": str(ep), "dest_parent": str(dest)},
        )
        assert res_fail.status_code == 500
        assert all(p == ep for p, _ in warmup_calls)
        assert warmup_calls == [(ep, True)]
        assert announce_calls == [(ep, True)]
        assert studio_host_path(ep).is_file()
        assert list(dest.iterdir()) == []

        # 2. Commit case: neither warmup nor announcement fires during serve(target) while
        # suspended; both fire ONCE on authoritative target after rebind.
        warmup_calls.clear()
        announce_calls.clear()
        served_saw_announcement_written: list[bool] = []
        real_set_served = handoff.set_served_project

        def observe_set_served(a: Any, p: Path | None) -> None:
            real_set_served(a, p)
            if p is not None and p != ep:
                # Immediately after set_served_project during _repoint, neither warmup nor
                # announcement should have been triggered on target yet.
                assert warmup_calls == []
                assert announce_calls == []
                served_saw_announcement_written.append(bool(announce_calls))

        monkeypatch.setattr("podcast_mcp.gui.routes.project.set_served_project", observe_set_served)

        res_ok = client.post(
            "/api/project/move",
            json={"path": str(ep), "dest_parent": str(dest)},
        )
        assert res_ok.status_code == 200, res_ok.text
        moved = Path(res_ok.json()["project_path"])
        assert served_saw_announcement_written == [False]
        assert warmup_calls == [(moved, True)]
        assert announce_calls == [(moved, True)]
        assert studio_host_path(moved).is_file()
        assert not ep.parent.exists()
        # No stale cached store left behind at source.
        assert cached_sync_store_if_exists(ep.parent / "artifacts" / "session" / "sync.db") is None


def test_rollback_compensation_failure_reports_partial_with_source_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When reverse rename succeeds but restoring external links fails, report MovePartial truthfully."""
    ep = _make_episode(tmp_path, "comp_fail_ep")
    dest = tmp_path / "dest"
    dest.mkdir()
    real_rebase = SqliteShareRegistry.rebase_workspace
    rebase_calls = {"n": 0}

    def rebase_fails_on_reverse(self: SqliteShareRegistry, old: str, new: str) -> int:
        rebase_calls["n"] += 1
        if rebase_calls["n"] == 2:
            raise RuntimeError("reverse rebase failed")
        return real_rebase(self, old, new)

    monkeypatch.setattr(SqliteShareRegistry, "rebase_workspace", rebase_fails_on_reverse)

    def serve_fails(_target: Path) -> None:
        raise RuntimeError("serve failed")

    with pytest.raises(MovePartial) as exc_info:
        move_episode_folder(
            ep,
            str(dest),
            jobs=None,
            caller_client_id=None,
            serve=serve_fails,
        )

    assert exc_info.value.code == "project_moved_partial"
    assert exc_info.value.project_path == ep
    assert ep.is_file()
    assert list(dest.iterdir()) == []
    assert is_workspace_admitting(ep.parent)
