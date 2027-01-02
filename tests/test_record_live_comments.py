"""Live comments during recording: host rewrite, land, discard."""

from __future__ import annotations

import contextlib
import sqlite3
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.edits.comments import COMMENT_BODY_MAX, CommentContext
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.project import store as project_store
from podcast_mcp.project.history import HistoryManager
from podcast_mcp.project.store import ProjectStore
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import share_views
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_access import open_share_workspace
from podcast_mcp.services.collaboration.share_comments import share_add_reply
from podcast_mcp.services.document.session_suggestion import SessionSuggestionService
from podcast_mcp.services.document_sync import SYSTEM_MUTATION, DocumentSyncService
from podcast_mcp.services.record import service as record_service
from podcast_mcp.services.record.commands import COMMAND_TYPES, RecordAuthzError, RecordCommand
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.live_comments import (
    RECORD_LIVE_COMMENT_MAX,
    RecordLiveCommentError,
    RecordLiveCommentStore,
    parse_comment_id,
)
from podcast_mcp.services.record.reducer import RecordStateError
from podcast_mcp.services.record.service import (
    RecordSessionService,
    apply_record_ws_message,
    filter_record_event_for_guest,
    next_record_client_seq,
    reset_record_runtime_for_tests,
)
from podcast_mcp.services.session_sync.log import SyncStore
from podcast_mcp.services.session_sync.service import sync_db_path


def _isolate() -> None:
    reset_record_runtime_for_tests()


def _seed(minimal_project, sample_wav):
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def _cmd(ctype: str, *, pid: str = "p_host", payload: dict | None = None, role: str = "host"):
    return RecordCommand.parse(
        command_type=ctype,
        payload=payload or {},
        client_id=f"c-{pid}",
        role=role,  # type: ignore[arg-type]
        participant_id=pid,
        client_seq=next_record_client_seq(),
    )


def _comment_payload(cid: str, *, body: str = "Marker", ago: int = 0) -> dict:
    nid = cid if cid.startswith("live-") else f"live-{cid}"
    return {
        "id": nid,
        "take_index": 99,
        "recording_ms": 9_999_999,
        "pressed_ago_ms": ago,
        "body": body,
    }


def _consent_room(ws, room, *, name: str = "Ava", connection_id: str = "c1"):
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    echo, _snap = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name=name,
        client_id=f"rec-{connection_id}",
        connection_id=connection_id,
        capabilities=["join", "monitor", "comment"],
        client_seq=1,
    )
    apply_record_ws_message(
        svc,
        {
            "type": "Record",
            "command_type": "Consent",
            "payload": {"accepted": True},
            "client_seq": 2,
        },
        client_id=f"rec-{connection_id}",
        role="guest",
        participant_id=echo["participant_id"],
        seq=2,
        capabilities=["join", "monitor", "comment"],
        connection_id=connection_id,
    )
    svc.submit(_cmd("Join", payload={"display_name": "Host"}), now_wall_ms=0)
    return svc, echo["participant_id"]


def test_host_rewrites_recording_ms_and_lands_comment(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(
        _cmd(
            "Comment",
            pid=guest,
            role="guest",
            payload=_comment_payload("marker-1", ago=76_600),
        ),
        now_wall_ms=200_000,
        capabilities=["join", "monitor", "comment"],
    )
    live = svc.snapshot()["comments"]
    assert len(live) == 1
    assert live[0]["id"] == "live-marker-1"
    assert live[0]["recording_ms"] == 123_400
    assert live[0]["take_index"] == 0
    assert live[0]["author"] == guest
    assert live[0]["body"] == "Marker"
    svc.submit(_cmd("Stop"), now_wall_ms=200_000)
    before = project_store.write_counts().get("dispatcher", 0)
    with monkeypatch.context() as strict:
        strict.setattr(project_store, "_guard_mode", "strict")
        result = RecordLandingService(ws).land(align=lambda _p: None)
    assert project_store.write_counts()["dispatcher"] == before + 1
    rows = DocumentSyncService.open(minimal_project).store.commands_after(0)
    assert len(rows) == 1
    assert rows[0]["type"] == SYSTEM_MUTATION
    assert rows[0]["client_id"] == "system:record"
    assert rows[0]["audit"]["actor_kind"] == "system"
    assert result["clips"] == []
    assert len(result["comments"]) == 1
    assert result["comments"][0]["timeline_start"] == pytest.approx(123.4)
    assert len(ws.project.comments) == 1
    comment = ws.project.comments[0]
    assert comment.id == "live-marker-1"
    assert comment.body == "Marker"
    assert comment.author == guest
    assert comment.timeline_start == pytest.approx(123.4, abs=0.25)
    assert getattr(comment, "title", None) is None
    HistoryManager(ProjectStore(minimal_project)).apply_undo(ws.project)
    assert ws.project.comments == []


def test_paused_comment_lands_at_pause_point(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Pause"), now_wall_ms=60_000)
    svc.submit(
        _cmd(
            "Comment",
            pid=guest,
            role="guest",
            payload=_comment_payload("pause-note", body="hold", ago=10_000),
        ),
        now_wall_ms=80_000,
        capabilities=["join", "monitor", "comment"],
    )
    assert svc.snapshot()["comments"][0]["recording_ms"] == 60_000
    svc.submit(_cmd("Stop"), now_wall_ms=80_000)
    result = RecordLandingService(ws).land(align=lambda _p: None)
    assert result["comments"][0]["timeline_start"] == pytest.approx(60.0)


HOST_NOTE = "Jon is quiet"


def _guest_reads(token: str) -> list[list[str]]:
    _row, ws = open_share_workspace(token)
    state = DocumentSyncService.open(ws.path).guest_document_state(projection="comments")
    return [
        [c["body"] for c in rows]
        for rows in (
            share_views.share_project_view(token)["comments"],
            share_views.share_daw_project_view(token)["comments"],
            state["snapshot"]["comments"],
        )
    ]


@pytest.mark.parametrize("target", ["end", "insert"])
def test_everyone_with_access_sees_a_host_note(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, target
):
    from test_record_landing_pause_trim import _Room

    _isolate()
    where = {"kind": "end"} if target == "end" else {"kind": "insert", "at_sec": 0.0}
    room = _Room(minimal_project, sample_wav, target=where)
    room.cmd("Start", 0)
    room.svc.submit(
        _cmd("Comment", payload=_comment_payload("host-note", body=HOST_NOTE, ago=500)),
        now_wall_ms=1_500,
    )
    live = filter_record_event_for_guest(
        {"plane": "record", "type": "Applied", "snapshot": room.svc.snapshot()},
        participant_id="p_other_guest",
        role="guest",
    )
    assert live is not None
    assert [c["body"] for c in live["snapshot"]["comments"]] == [HOST_NOTE]
    room.cmd("Stop", 2_000)
    room.ack(0, 0, 2.0)
    room.land()
    if target == "insert":
        monkeypatch.setattr(project_store, "_guard_mode", "warn")
        (suggestion,) = room.ws.project.editorial.session_suggestions
        SessionSuggestionService(room.ws).accept(suggestion.id)

    token = ShareService(room.ws).create_for_host(role="viewer")["token"]
    assert _guest_reads(token) == [[HOST_NOTE]] * 3
    editor = ShareService(room.ws).create_for_host(role="editor")["token"]
    share_add_reply(editor, "live-host-note", body="on it", author="Sam")
    ShareService(room.ws).set_paused(token, paused=True)
    assert _guest_reads(token) == [[HOST_NOTE]] * 3


def test_reconnect_upserts_once(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    # The page works the age out again for each send; the same frame can also arrive twice.
    for now, ago in ((6_000, 1_000), (26_000, 21_040), (30_000, 1_000)):
        svc.submit(
            _cmd(
                "Comment",
                pid=guest,
                role="guest",
                payload=_comment_payload("queued-1", body="once", ago=ago),
            ),
            now_wall_ms=now,
            capabilities=["join", "monitor", "comment"],
        )
    svc.submit(_cmd("Stop"), now_wall_ms=31_000)
    svc.submit(
        _cmd(
            "Comment",
            pid=guest,
            role="guest",
            payload=_comment_payload("queued-1", body="once", ago=1_000),
        ),
        now_wall_ms=60_000,
        capabilities=["join", "monitor", "comment"],
    )
    comments = svc.snapshot()["comments"]
    assert (comments[0]["recording_ms"], comments[0]["pressed_wall_ms"]) == (5_000, 5_000)
    assert [row["id"] for row in comments] == ["live-queued-1"]
    assert comments[0]["body"] == "once"


def test_discard_take_deletes_live_and_landed_comments(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(
        _cmd(
            "Comment",
            pid=guest,
            role="guest",
            payload=_comment_payload("gone", body="drop me", ago=1_000),
        ),
        now_wall_ms=2_000,
        capabilities=["join", "monitor", "comment"],
    )
    svc.submit(_cmd("Stop"), now_wall_ms=3_000)
    RecordLandingService(ws).land(align=lambda _p: None)
    assert len(ws.project.comments) == 1
    before = project_store.write_counts().get("dispatcher", 0)
    with monkeypatch.context() as strict:
        strict.setattr(project_store, "_guard_mode", "strict")
        RecordLandingService(ws).delete_take(0)
    assert project_store.write_counts()["dispatcher"] == before + 1
    rows = DocumentSyncService.open(minimal_project).store.commands_after(0)
    assert len(rows) == 2
    assert rows[-1]["type"] == SYSTEM_MUTATION
    assert rows[-1]["client_id"] == "system:record"
    assert rows[-1]["payload"]["label"] == "discard take 0"
    assert rows[-1]["audit"]["actor_kind"] == "system"
    ws.reload()
    assert ws.project.comments == []
    assert (
        RecordSessionService(ws.project, session_id=room["session_id"]).snapshot()["comments"] == []
    )


def test_saved_take_keeps_its_comments_in_the_room(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    """#5637: after a take lands, the room still lists what was said in it."""
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(
        _cmd(
            "Comment",
            pid=guest,
            role="guest",
            payload=_comment_payload("kept", body="keep me", ago=1_000),
        ),
        now_wall_ms=2_000,
        capabilities=["join", "monitor", "comment"],
    )
    svc.submit(_cmd("Stop"), now_wall_ms=3_000)
    RecordLandingService(ws).land(align=lambda _p: None)
    ws.reload()
    assert [c.id for c in ws.project.comments] == ["live-kept"]
    snap = RecordSessionService(ws.project, session_id=room["session_id"]).snapshot()
    assert [(c["id"], c["body"], c["landed"]) for c in snap["comments"]] == [
        ("live-kept", "keep me", True)
    ]
    own = filter_record_event_for_guest(
        {"plane": "record", "type": "Snapshot", "snapshot": snap},
        participant_id=guest,
        role="guest",
    )
    assert own is not None and [c["id"] for c in own["snapshot"]["comments"]] == ["live-kept"]
    # Landing again lands nothing new from the room.
    assert RecordLandingService(ws).land(align=lambda _p: None)["comments"] == []


def test_comment_forbidden_without_cap_and_outside_take(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    with pytest.raises(RecordStateError, match="cannot comment"):
        svc.submit(
            _cmd(
                "Comment",
                pid=guest,
                role="guest",
                payload=_comment_payload("early"),
            ),
            now_wall_ms=10,
            capabilities=["join", "monitor", "comment"],
        )
    svc.submit(_cmd("Start"), now_wall_ms=0)
    with pytest.raises(RecordAuthzError, match="comment capability"):
        svc.submit(
            _cmd(
                "Comment",
                pid=guest,
                role="guest",
                payload=_comment_payload("no-cap"),
            ),
            now_wall_ms=10,
            capabilities=["join", "monitor"],
        )
    host_snap = svc.submit(
        _cmd("Comment", payload=_comment_payload("host-m", ago=10)),
        now_wall_ms=20,
    )
    assert any(row["author"] == "p_host" for row in host_snap["comments"])


def test_guest_ws_snapshot_shows_other_guest_comments(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest_a = _consent_room(ws, room)
    echo_b, _ = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Bea",
        client_id="rec-b",
        connection_id="c-b",
        capabilities=["join", "monitor", "comment"],
        client_seq=1,
    )
    guest_b = echo_b["participant_id"]
    apply_record_ws_message(
        svc,
        {
            "type": "Record",
            "command_type": "Consent",
            "payload": {"accepted": True},
            "client_seq": 2,
        },
        client_id="rec-b",
        role="guest",
        participant_id=guest_b,
        seq=2,
        capabilities=["join", "monitor", "comment"],
        connection_id="c-b",
    )
    prod_echo, _ = svc.join(
        share_id=room["producer"]["id"],
        role="producer",
        display_name="Pat",
        client_id="rec-p",
        connection_id="c-p",
        capabilities=["monitor", "comment"],
        client_seq=1,
    )
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(
        _cmd(
            "Comment",
            pid=guest_a,
            role="guest",
            payload=_comment_payload("ws-a", body="A only", ago=1_000),
        ),
        now_wall_ms=2_000,
        capabilities=["join", "monitor", "comment"],
    )
    svc.disconnect(guest_b, connection_id="c-b")
    svc.disconnect(prod_echo["participant_id"], connection_id="c-p")
    client = TestClient(create_app())

    def drain(sock, pred, n=30):
        for _ in range(n):
            msg = sock.receive_json()
            if pred(msg):
                return msg
        raise AssertionError("expected message not received")

    with client.websocket_connect(f"/api/rec/{room['guest']['token']}/ws?name=Bea") as sock:
        sock.send_json(
            {
                "type": "Record",
                "command_type": "Join",
                "payload": {
                    "display_name": "Bea",
                    "participant_id": guest_b,
                    "lease": echo_b["lease"],
                },
                "client_seq": 3,
            }
        )
        snap = drain(sock, lambda m: m.get("type") == "Snapshot")
        assert [c["id"] for c in snap["snapshot"]["comments"]] == ["live-ws-a"]

    with client.websocket_connect(f"/api/rec/{room['producer']['token']}/ws?name=Pat") as sock:
        sock.send_json(
            {
                "type": "Record",
                "command_type": "Join",
                "payload": {
                    "display_name": "Pat",
                    "participant_id": prod_echo["participant_id"],
                    "lease": prod_echo["lease"],
                },
                "client_seq": 2,
            }
        )
        snap = drain(sock, lambda m: m.get("type") == "Snapshot")
        assert any(row["id"] == "live-ws-a" for row in snap["snapshot"]["comments"])


def test_live_comment_store_guards_and_ignores_landed(tmp_path):
    store = RecordLiveCommentStore(tmp_path / "sync.db")
    with pytest.raises(RecordLiveCommentError, match="invalid comment id"):
        parse_comment_id("not valid!")
    with pytest.raises(RecordLiveCommentError, match="invalid comment id"):
        parse_comment_id("marker-1")
    with pytest.raises(RecordLiveCommentError, match="body is required"):
        store.upsert(
            session_id="s",
            comment_id="live-c1",
            take_index=0,
            recording_ms=0,
            pressed_wall_ms=0,
            author="a",
            body="  ",
        )
    with pytest.raises(RecordLiveCommentError, match="exceeds"):
        store.upsert(
            session_id="s",
            comment_id="live-c1",
            take_index=0,
            recording_ms=0,
            pressed_wall_ms=0,
            author="a",
            body="x" * (COMMENT_BODY_MAX + 1),
        )
    with pytest.raises(RecordLiveCommentError, match="author is required"):
        store.upsert(
            session_id="s",
            comment_id="live-c1",
            take_index=0,
            recording_ms=0,
            pressed_wall_ms=0,
            author=" ",
            body="hi",
        )
    store.upsert(
        session_id="s",
        comment_id="live-keep",
        take_index=0,
        recording_ms=1,
        pressed_wall_ms=1,
        author="a",
        body="first",
    )
    store.upsert(
        session_id="s",
        comment_id="live-keep",
        take_index=1,
        recording_ms=2,
        pressed_wall_ms=2,
        author="a",
        body="second",
    )
    assert store.get("s", "live-keep")["body"] == "second"
    with pytest.raises(RecordLiveCommentError, match="another participant"):
        store.upsert(
            session_id="s",
            comment_id="live-keep",
            take_index=1,
            recording_ms=3,
            pressed_wall_ms=3,
            author="b",
            body="stolen",
        )
    assert store.get("s", "live-keep")["author"] == "a"
    store.mark_landed("s", ["live-keep"])
    store.upsert(
        session_id="s",
        comment_id="live-keep",
        take_index=0,
        recording_ms=9,
        pressed_wall_ms=9,
        author="a",
        body="ignored",
    )
    assert store.get("s", "live-keep")["body"] == "second"
    for i in range(RECORD_LIVE_COMMENT_MAX):
        store.upsert(
            session_id="full",
            comment_id=f"live-n{i}",
            take_index=0,
            recording_ms=i,
            pressed_wall_ms=i,
            author="a",
            body="x",
        )
    with pytest.raises(RecordLiveCommentError, match="too many"):
        store.upsert(
            session_id="full",
            comment_id="live-overflow",
            take_index=0,
            recording_ms=0,
            pressed_wall_ms=0,
            author="a",
            body="x",
        )
    store.mark_landed("full", ["live-n0"])
    store.upsert(
        session_id="full",
        comment_id="live-after-land",
        take_index=0,
        recording_ms=0,
        pressed_wall_ms=0,
        author="a",
        body="x",
    )
    store.mark_landed("s", [])
    assert store.get("s", "missing") is None
    assert store.delete_take("empty", 0) == []
    store.close()


def test_a_note_from_the_future_clamps_to_now(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(
        _cmd(
            "Comment",
            pid=guest,
            role="guest",
            payload=_comment_payload("clamped", ago=0),
        ),
        now_wall_ms=10_000,
        capabilities=["join", "monitor", "comment"],
    )
    assert svc.snapshot()["comments"][0]["recording_ms"] == 10_000
    assert svc.snapshot()["comments"][0]["pressed_wall_ms"] == 10_000


def test_comment_keeps_original_take_after_stop_start(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    payload = _comment_payload("take0", body="first take", ago=1_000)
    svc.submit(
        _cmd("Comment", pid=guest, role="guest", payload=payload),
        now_wall_ms=2_000,
        capabilities=["join", "monitor", "comment"],
    )
    svc.submit(_cmd("Stop"), now_wall_ms=2_000)
    svc.submit(_cmd("Start"), now_wall_ms=5_000)
    svc.submit(
        _cmd("Comment", pid=guest, role="guest", payload=payload),
        now_wall_ms=6_000,
        capabilities=["join", "monitor", "comment"],
    )
    live = svc.snapshot()["comments"]
    assert len(live) == 1
    assert live[0]["take_index"] == 0
    assert live[0]["recording_ms"] == 1_000


def test_producer_cannot_overwrite_guest_comment(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    prod, _ = svc.join(
        share_id=room["producer"]["id"],
        role="producer",
        display_name="Pat",
        client_id="rec-p",
        connection_id="c-p",
        capabilities=["monitor", "comment"],
        client_seq=1,
    )
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(
        _cmd(
            "Comment",
            pid=guest,
            role="guest",
            payload=_comment_payload("owned", body="guest note", ago=1_000),
        ),
        now_wall_ms=2_000,
        capabilities=["join", "monitor", "comment"],
    )
    with pytest.raises(RecordStateError, match="another participant"):
        svc.submit(
            _cmd(
                "Comment",
                pid=prod["participant_id"],
                role="producer",
                payload=_comment_payload("owned", body="stolen", ago=500),
            ),
            now_wall_ms=2_000,
            capabilities=["monitor", "comment"],
        )
    assert svc.snapshot()["comments"][0]["body"] == "guest note"
    assert svc.snapshot()["comments"][0]["author"] == guest


def test_discard_take_drops_unlanded_comments(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(
        _cmd(
            "Comment",
            pid=guest,
            role="guest",
            payload=_comment_payload("unlanded", body="only sqlite", ago=1_000),
        ),
        now_wall_ms=2_000,
        capabilities=["join", "monitor", "comment"],
    )
    svc.submit(_cmd("Stop"), now_wall_ms=3_000)
    assert svc.snapshot()["comments"]
    RecordLandingService(ws).delete_take(0)
    ws.reload()
    assert ws.project.comments == []
    assert (
        RecordSessionService(ws.project, session_id=room["session_id"]).snapshot()["comments"] == []
    )


def test_land_skips_foreign_comment_id(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    from podcast_mcp.edits.comments import add_comment

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    add_comment(
        ws.project,
        body="host note",
        author="host",
        timeline_start=1.0,
        context=CommentContext(comment_id="live-collide"),
    )
    save_project(ws.project, minimal_project)
    ws.reload()
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(
        _cmd(
            "Comment",
            pid=guest,
            role="guest",
            payload=_comment_payload("collide", body="guest", ago=1_000),
        ),
        now_wall_ms=2_000,
        capabilities=["join", "monitor", "comment"],
    )
    svc.submit(_cmd("Stop"), now_wall_ms=3_000)
    result = RecordLandingService(ws).land(align=lambda _p: None)
    assert result["comments"] == []
    assert [c.author for c in ws.project.comments] == ["host"]
    assert ws.project.comments[0].body == "host note"


def _guest_comment(guest: str, cid: str, ago: int):
    return _cmd(
        "Comment",
        pid=guest,
        role="guest",
        payload=_comment_payload(cid, ago=ago),
    )


def test_comments_from_independent_connections_do_not_deadlock(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    """Two connections (as two processes) journal Comments without a second-connection deadlock."""
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc_b = RecordSessionService(ws.project, session_id=room["session_id"])
    svc_b._store = SyncStore(sync_db_path(ws.project), table_prefix="record_")
    svc_b._comments = RecordLiveCommentStore(sync_db_path(ws.project))
    svc_b._authority_lock = threading.RLock()
    first_entered, second_started = threading.Event(), threading.Event()
    real_apply = record_service.apply_record_command
    calls = {"n": 0}

    def slow_first(current, applied, *, now_wall_ms):
        calls["n"] += 1
        if calls["n"] == 1:
            first_entered.set()
            second_started.wait(timeout=1.0)
        return real_apply(current, applied, now_wall_ms=now_wall_ms)

    monkeypatch.setattr(record_service, "apply_record_command", slow_first)
    caps = ["join", "monitor", "comment"]
    errors: list[BaseException] = []

    def submit(service, cid, ago):
        try:
            service.submit(_guest_comment(guest, cid, ago), now_wall_ms=200_000, capabilities=caps)
        except BaseException as exc:
            errors.append(exc)

    first = threading.Thread(target=submit, args=(svc, "a", 100_000))
    first.start()
    assert first_entered.wait(timeout=5)

    def second_run():
        second_started.set()
        submit(svc_b, "b", 90_000)

    second = threading.Thread(target=second_run)
    second.start()
    first.join(timeout=20)
    second.join(timeout=20)
    try:
        assert errors == []
        assert {c["id"] for c in svc.snapshot()["comments"]} == {"live-a", "live-b"}
        last = svc._store.commands_after(0)[-1]
        assert svc._store.get_snapshot()["server_seq"] == last["server_seq"]
    finally:
        svc_b._store.close()
        svc_b._comments.close()


def test_failed_comment_write_leaves_no_command_and_retry_applies(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    real = record_service.upsert_live_comment
    calls = {"n": 0}

    def fail_once(conn, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RecordLiveCommentError("boom")
        return real(conn, **kwargs)

    monkeypatch.setattr(record_service, "upsert_live_comment", fail_once)
    cmd = _guest_comment(guest, "retry", 100_000)
    caps = ["join", "monitor", "comment"]
    with pytest.raises(RecordStateError):
        svc.submit(cmd, now_wall_ms=200_000, capabilities=caps)
    assert [r for r in svc._store.commands_after(0) if r["type"] == "Comment"] == []
    svc.submit(cmd, now_wall_ms=200_000, capabilities=caps)
    assert [c["id"] for c in svc.snapshot()["comments"]] == ["live-retry"]


_REPORT = {"take_index": 0, "segments": 1}


def test_every_record_command_type_journals_inside_one_write_transaction(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    """apply_fn / side_effect_fn run inside BEGIN IMMEDIATE: a write through another
    connection would fail with 'database is locked', so every type must journal cleanly."""
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)  # Join (guest + host) and Consent
    caps = ["join", "monitor", "comment"]
    svc.submit(_cmd("SetMuted", payload={"muted": True}), now_wall_ms=0)
    svc.submit(_cmd("HeadphonesAck", payload={"ok": True}), now_wall_ms=0)
    svc.submit(_cmd("StorageBlocked", payload={"blocked": False}), now_wall_ms=0)
    svc.submit(
        _cmd("RecoveryPending", pid=guest, role="guest", payload={"pending": False}),
        now_wall_ms=0,
        capabilities=caps,
    )
    svc.submit(_cmd("Heartbeat"), now_wall_ms=0)
    svc.submit(_cmd("UpdateName", payload={"display_name": "Host 2"}), now_wall_ms=0)
    svc.submit(_cmd("SetPreRoll", payload={"enabled": True}), now_wall_ms=0)
    svc.submit(_cmd("PreRoll"), now_wall_ms=0)
    svc.submit(_cmd("RoomToneCountdown"), now_wall_ms=5_000)
    svc.submit(_cmd("SetTarget", payload={"target": {"kind": "end"}}), now_wall_ms=0)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_guest_comment(guest, "all-types", 10_000), now_wall_ms=20_000, capabilities=caps)
    svc.submit(_cmd("Pause"), now_wall_ms=30_000)
    svc.submit(_cmd("Resume"), now_wall_ms=40_000)
    svc.submit(_cmd("Stop"), now_wall_ms=50_000)
    svc.submit(
        _cmd("SegmentReport", pid=guest, role="guest", payload=_REPORT),
        now_wall_ms=55_000,
        capabilities=caps,
    )
    svc.submit(
        _cmd(
            "VideoReport",
            pid=guest,
            role="guest",
            payload={"take_index": 0, "left_bytes": 1},
        ),
        now_wall_ms=56_000,
        capabilities=[*caps, "video"],
    )
    svc.submit(_cmd("RemoveParticipant", payload={"participant_id": guest}), now_wall_ms=60_000)
    svc.submit(_cmd("Leave"), now_wall_ms=70_000)
    assert {row["type"] for row in svc._store.commands_after(0)} == set(COMMAND_TYPES)


def test_room_comment_rows_keep_unlanded_and_cap_landed(monkeypatch: pytest.MonkeyPatch) -> None:
    from podcast_mcp.services.record import live_comments

    monkeypatch.setattr(live_comments, "_ROOM_LANDED_COMMENTS_MAX", 2)
    rows = [
        {"comment_id": "a", "landed_ns": 1},
        {"comment_id": "b", "landed_ns": None},
        {"comment_id": "c", "landed_ns": 2},
        {"comment_id": "d", "landed_ns": 3},
        {"comment_id": "e", "landed_ns": None},
    ]
    kept = live_comments._room_comment_rows(rows)
    assert [r["comment_id"] for r in kept] == ["b", "c", "d", "e"]


def test_snapshot_comments_carry_monotonic_created_ns(minimal_project, sample_wav) -> None:
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    # Two comments at the exact same recording_ms; created_ns breaks the tie in creation order.
    for cid, body in (("first", "First"), ("second", "Second")):
        svc.submit(
            _cmd(
                "Comment",
                pid=guest,
                role="guest",
                payload=_comment_payload(cid, body=body, ago=5_000),
            ),
            now_wall_ms=10_000,
            capabilities=["join", "monitor", "comment"],
        )
    comments = svc.snapshot()["comments"]
    assert [c["id"] for c in comments] == ["live-first", "live-second"]
    assert all(isinstance(c["created_ns"], int) and c["created_ns"] > 0 for c in comments)
    assert comments[0]["created_ns"] < comments[1]["created_ns"]


def test_a_sync_db_with_the_retired_visibility_column_still_takes_notes(tmp_path):
    path = tmp_path / "sync.db"
    RecordLiveCommentStore(path).close()
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute("ALTER TABLE record_live_comments ADD COLUMN visibility TEXT")
    store = RecordLiveCommentStore(path)
    try:
        store.upsert(
            session_id="s",
            comment_id="live-a",
            take_index=0,
            recording_ms=1,
            pressed_wall_ms=1,
            author="p_host",
            body="note",
        )
        assert [row["body"] for row in store.list_for_session("s")] == ["note"]
    finally:
        store.close()
