from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.project import store as project_store
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    private_comment_ids,
    share_preview,
    share_views,
)
from podcast_mcp.services.collaboration.frozen_view import ShareFrozenState
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_access import open_share_workspace
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.collaboration.share_comments import (
    share_add_comment,
    share_add_reply,
    share_set_action_done,
)
from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_document_event
from podcast_mcp.services.document.session_suggestion import SessionSuggestionService
from podcast_mcp.services.document_sync import (
    DocumentSyncService,
    submit_host_command_result,
    submit_host_document_command,
)
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.live_comments import RecordLiveCommentStore
from podcast_mcp.services.session_sync.hub import get_hub
from test_record_landing_pause_trim import _Room
from test_record_live_comments import _cmd, _comment_payload, _consent_room, _isolate, _seed

PRIVATE = "Jon is quiet"
OPEN = "Good intro"


def _recorded_room(minimal_project, sample_wav):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, _guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    for cid, body, visibility, pressed in (
        ("private", PRIVATE, "hosts", 1_000),
        ("open", OPEN, "everyone", 2_000),
    ):
        payload = _comment_payload(cid, body=body, ago=3_000 - pressed)
        payload["visibility"] = visibility
        svc.submit(_cmd("Comment", payload=payload), now_wall_ms=3_000)
    svc.submit(_cmd("Stop"), now_wall_ms=4_000)
    return ws


def _bodies(rows) -> list[str]:
    return [row["body"] for row in rows]


def _link(ws) -> str:
    return ShareService(ws).create_for_host(role="editor")["token"]


def test_review_link_keeps_comment_visibility_after_the_take_lands(
    minimal_project, sample_wav, tmp_workspace
):
    ws = _recorded_room(minimal_project, sample_wav)
    RecordLandingService(ws).land(align=lambda _p: None)
    assert [c.body for c in ws.project.comments] == [PRIVATE, OPEN]
    token = _link(ws)

    assert _bodies(share_views.share_project_view(token)["comments"]) == [OPEN]
    assert _bodies(share_views.share_daw_project_view(token)["comments"]) == [OPEN]
    assert _bodies(share_views.share_daw_project_view(token, phase="comments")["comments"]) == [
        OPEN
    ]
    assert PRIVATE not in str(share_preview.share_audition_context_info(token, start=0, end=4))


def _guest_reads(token) -> str:
    _row, ws = open_share_workspace(token)
    state = DocumentSyncService.open(ws.path).guest_document_state(projection="comments")
    return str(
        [
            share_views.share_project_view(token)["comments"],
            share_views.share_daw_project_view(token)["comments"],
            state["snapshot"]["comments"],
        ]
    )


def test_review_link_cannot_act_on_a_comment_it_is_not_shown(
    minimal_project, sample_wav, tmp_workspace
):
    ws = _recorded_room(minimal_project, sample_wav)
    RecordLandingService(ws).land(align=lambda _p: None)
    token = _link(ws)
    with pytest.raises(KeyError):
        share_add_reply(token, "live-private", body="hello", author="Sam")
    with pytest.raises(KeyError):
        share_set_action_done(token, "live-private", "a1", by="Sam")
    share_add_reply(token, "live-open", body="hello", author="Sam")
    assert PRIVATE not in _guest_reads(token)


def test_comment_saved_without_visibility_takes_it_from_the_room_record(
    minimal_project, sample_wav, tmp_workspace
):
    ws = _recorded_room(minimal_project, sample_wav)
    RecordLandingService(ws).land(align=lambda _p: None)
    saved = load_project(ws.path)
    for comment in saved.comments:
        comment.visibility = None
    save_project(saved, ws.path)
    token = _link(ws)
    assert PRIVATE not in _guest_reads(token)
    assert OPEN in _guest_reads(token)

    ShareService(ws).create_record_room()

    assert PRIVATE not in _guest_reads(token)
    assert OPEN in _guest_reads(token)


def test_comment_held_for_an_insert_keeps_its_visibility_when_placed(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    room = _Room(minimal_project, sample_wav, target={"kind": "insert", "at_sec": 0.0})
    room.cmd("Start", 0)
    payload = _comment_payload("private", body=PRIVATE, ago=500)
    payload["visibility"] = "hosts"
    room.svc.submit(_cmd("Comment", payload=payload), now_wall_ms=1_500)
    room.cmd("Stop", 2_000)
    room.ack(0, 0, 2.0)
    room.land()
    (suggestion,) = room.ws.project.editorial.session_suggestions

    monkeypatch.setattr(project_store, "_guard_mode", "warn")
    SessionSuggestionService(room.ws).accept(suggestion.id)

    assert [(c.body, c.visibility) for c in room.ws.project.comments] == [(PRIVATE, "hosts")]
    assert PRIVATE not in _guest_reads(_link(room.ws))


def test_pushed_updates_and_pinned_links_keep_comment_visibility(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _recorded_room(minimal_project, sample_wav)
    RecordLandingService(ws).land(align=lambda _p: None)
    token = _link(ws)
    pinned = ShareService(ws).create_for_host(role="viewer", freeze=True)["token"]
    published: list[dict] = []

    class Hub:
        def publish(self, _key, event) -> None:
            published.append(event)

        def has_guest_listeners(self, _key) -> bool:
            return True

        def mark_published(self, *_args) -> None:
            return None

        def listener_count(self, _key) -> int:
            return 1

    monkeypatch.setattr("podcast_mcp.services.document_sync.service.get_hub", lambda: Hub())

    share_add_comment(token, body="from the link", author="Sam", timeline_start=1.0)

    [event] = published
    seen = str(sanitize_guest_document_event(event, private_comments=private_comment_ids(ws.path)))
    assert "from the link" in seen
    assert PRIVATE not in seen
    for view in (share_views.share_project_view, share_views.share_daw_project_view):
        assert PRIVATE not in str(view(pinned)["comments"])
    assert OPEN in str(share_views.share_project_view(pinned)["comments"])


def _room_with_unpinned_notes(minimal_project, sample_wav, *, toggles=()):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, _guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    for cid, body, visibility, pressed in (
        ("private", PRIVATE, None, 1_000),
        ("marker", "Marker", None, 1_500),
        ("open", OPEN, "everyone", 2_000),
    ):
        payload = _comment_payload(cid, body=body, ago=3_000 - pressed)
        payload["visibility"] = visibility
        svc.submit(_cmd("Comment", payload=payload), now_wall_ms=3_000)
    svc.submit(_cmd("Stop"), now_wall_ms=4_000)
    for enabled in toggles:
        svc.submit(_cmd("SetGuestsSeeNotes", payload={"enabled": enabled}), now_wall_ms=5_000)
    return ws


def _landed_visibility(ws) -> dict[str, str | None]:
    RecordLandingService(ws).land(align=lambda _p: None)
    return {c.body: c.visibility for c in ws.project.comments}


def test_note_without_visibility_lands_as_the_room_showed_it(
    minimal_project, sample_wav, tmp_workspace
):
    ws = _room_with_unpinned_notes(minimal_project, sample_wav)
    assert _landed_visibility(ws) == {PRIVATE: "hosts", "Marker": None, OPEN: None}
    token = _link(ws)
    assert PRIVATE not in _guest_reads(token)
    assert OPEN in _guest_reads(token)
    assert "Marker" in _guest_reads(token)


@pytest.mark.parametrize(("toggles", "expected"), [((True,), None), ((True, False), "hosts")])
def test_note_without_visibility_follows_the_last_room_setting(
    minimal_project, sample_wav, tmp_workspace, toggles, expected
):
    ws = _room_with_unpinned_notes(minimal_project, sample_wav, toggles=toggles)
    assert _landed_visibility(ws)[PRIVATE] == expected


@pytest.mark.parametrize(("toggles", "hidden"), [((), True), ((True,), False)])
def test_note_landed_without_visibility_reads_as_the_room_showed_it(
    minimal_project, sample_wav, tmp_workspace, toggles, hidden
):
    ws = _room_with_unpinned_notes(minimal_project, sample_wav, toggles=toggles)
    _landed_visibility(ws)
    saved = load_project(ws.path)
    for comment in saved.comments:
        comment.visibility = None
    save_project(saved, ws.path)
    token = _link(ws)

    for _ in range(2):
        seen = _guest_reads(token)
        assert (PRIVATE not in seen) is hidden
        assert OPEN in seen
        assert "Marker" in seen
        ShareService(ws).create_record_room()


@pytest.mark.parametrize("saved_without", [False, True])
def test_note_held_for_an_insert_lands_as_the_room_showed_it(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, saved_without
):
    room = _Room(minimal_project, sample_wav, target={"kind": "insert", "at_sec": 0.0})
    room.cmd("Start", 0)
    payload = _comment_payload("private", body=PRIVATE, ago=500)
    room.svc.submit(_cmd("Comment", payload=payload), now_wall_ms=1_500)
    room.cmd("Stop", 2_000)
    room.ack(0, 0, 2.0)
    room.land()
    (suggestion,) = room.ws.project.editorial.session_suggestions

    monkeypatch.setattr(project_store, "_guard_mode", "warn")
    SessionSuggestionService(room.ws).accept(suggestion.id)
    assert [c.visibility for c in room.ws.project.comments] == ["hosts"]

    if saved_without:
        saved = load_project(room.ws.path)
        saved.comments[0].visibility = None
        save_project(saved, room.ws.path)
        ShareService(room.ws).create_record_room()
    assert PRIVATE not in _guest_reads(_link(room.ws))


def _next_document(socket) -> str:
    while True:
        frame = socket.receive_json()
        if frame.get("plane") == "document" and frame.get("type") in ("Snapshot", "Applied"):
            return str(frame)


def _external_write(ws) -> None:
    DocumentSyncService.open(ws.path).publish_document_changed()


def _foreign_head(ws) -> None:
    get_hub()._applied_seqs.clear()
    assert DocumentSyncService.open(ws.path).publish_cross_process_head() is not None


def _host_undo_redo(ws) -> None:
    for move in ("UndoHistory", "RedoHistory"):
        head = DocumentSyncService.open(ws.path).document_snapshot()["project"]["history"]
        submit_host_command_result(str(ws.path), move, {"expected_head_id": head["head_id"]})


@pytest.mark.parametrize(
    ("publish", "frames"),
    [(_external_write, 1), (_foreign_head, 1), (_host_undo_redo, 2)],
)
def test_connected_link_is_pushed_no_hosts_comment(
    minimal_project, sample_wav, tmp_workspace, publish, frames
):
    ws = _recorded_room(minimal_project, sample_wav)
    RecordLandingService(ws).land(align=lambda _p: None)
    token = _link(ws)
    submit_host_command_result(
        str(ws.path), "AddComment", {"body": "later", "author": "host", "timeline_start": 1.0}
    )
    if publish is _foreign_head:
        _external_write(ws)
    with TestClient(create_app()) as client:
        with client.websocket_connect(f"/api/review/{token}/daw/ws") as socket:
            hello = _next_document(socket)
            assert PRIVATE not in hello
            assert OPEN in hello
            publish(ws)
            pushed = [_next_document(socket) for _ in range(frames)]
    assert PRIVATE not in str(pushed)
    assert OPEN in str(pushed)


def test_connected_link_is_pushed_no_hosts_comment_when_a_take_lands(
    minimal_project, sample_wav, tmp_workspace
):
    ws = _recorded_room(minimal_project, sample_wav)
    token = _link(ws)
    with TestClient(create_app()) as client:
        with client.websocket_connect(f"/api/review/{token}/daw/ws") as socket:
            _next_document(socket)
            RecordLandingService(ws).land(align=lambda _p: None)
            pushed = _next_document(socket)
    assert PRIVATE not in pushed
    assert OPEN in pushed


def test_link_undo_and_redo_replies_carry_no_hosts_comment(
    minimal_project, sample_wav, tmp_workspace
):
    ws = _recorded_room(minimal_project, sample_wav)
    RecordLandingService(ws).land(align=lambda _p: None)
    version = ReviewService(ws).publish(label="replies")
    token = ShareService(ws).create(
        review_version_id=version["id"], capabilities=capabilities_for_role("editor")
    )["token"]
    client = TestClient(create_app())
    base = f"/api/review/{token}/daw/document"

    def send(seq: int, kind: str, payload: dict) -> str:
        reply = client.post(
            f"{base}/command",
            json={
                "type": kind,
                "payload": payload,
                "client_id": "link",
                "client_seq": seq,
                "role": "guest",
            },
        )
        assert reply.status_code == 200, reply.text
        return reply.text

    seen = [send(1, "AddChapter", {"title": "mine", "time": 1.0})]
    for seq, move in ((2, "UndoHistory"), (3, "RedoHistory")):
        state = client.get(f"{base}/state?phase=full").json()
        seen.append(send(seq, move, {"expected_head_id": state["project"]["history"]["head_id"]}))
    assert PRIVATE not in str(seen)
    assert OPEN in str(seen[1:])


def test_paused_link_keeps_hosts_comments_out_when_placing_them_fails(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _recorded_room(minimal_project, sample_wav)
    RecordLandingService(ws).land(align=lambda _p: None)
    created = ShareService(ws).create_for_host(role="editor")
    token = created["token"]

    def fail(_self, _live):
        raise ValueError("no timeline")

    monkeypatch.setattr(ShareFrozenState, "_shown_snapshot", fail)
    with TestClient(create_app()) as client:
        with client.websocket_connect(f"/api/review/{token}/daw/ws") as socket:
            _next_document(socket)
            ShareService(ws).set_paused(token, paused=True)
            _next_document(socket)
            _external_write(ws)
            pushed = _next_document(socket)
    assert OPEN in pushed
    assert PRIVATE not in pushed


@pytest.mark.parametrize("known", [None, frozenset()])
def test_guest_event_filter_drops_hosts_comments_for_any_publisher(known):
    rows = [{"id": "a", "body": PRIVATE, "visibility": "hosts"}, {"id": "b", "body": OPEN}]
    event = {
        "type": "Applied",
        "snapshot": {"comments": rows, "project": {"project_path": "", "comments": rows}},
    }
    assert PRIVATE not in str(sanitize_guest_document_event(event, private_comments=known))


def test_new_room_keeps_the_record_of_a_note_still_held_for_an_insert(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    room = _Room(minimal_project, sample_wav, target={"kind": "insert", "at_sec": 0.0})
    room.cmd("Start", 0)
    payload = _comment_payload("private", body=PRIVATE, ago=500)
    payload["visibility"] = "hosts"
    room.svc.submit(_cmd("Comment", payload=payload), now_wall_ms=1_500)
    room.cmd("Stop", 2_000)
    room.ack(0, 0, 2.0)
    room.land()
    saved = load_project(room.ws.path)
    saved.editorial.session_suggestions[0].takes[0].comments[0].visibility = None
    save_project(saved, room.ws.path)
    ws = ProjectWorkspace.open(room.ws.path)

    ShareService(ws).create_record_room()
    monkeypatch.setattr(project_store, "_guard_mode", "warn")
    SessionSuggestionService(ws).accept(saved.editorial.session_suggestions[0].id)

    assert PRIVATE not in _guest_reads(_link(ws))


def _connected_link(minimal_project, sample_wav, monkeypatch):
    ws = _recorded_room(minimal_project, sample_wav)
    RecordLandingService(ws).land(align=lambda _p: None)
    token = _link(ws)
    published: list[dict] = []

    class Hub:
        def publish(self, _key, event) -> None:
            published.append(event)

        def has_guest_listeners(self, _key) -> bool:
            return True

        def mark_published(self, *_args) -> None:
            return None

        def listener_count(self, _key) -> int:
            return 1

    monkeypatch.setattr("podcast_mcp.services.document_sync.service.get_hub", lambda: Hub())
    return ws, token, published


def _lock_comment_record(monkeypatch) -> None:
    def locked(_self, _session_id):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(RecordLiveCommentStore, "hosts_only_ids", locked)


def _assert_guests_got_no_comments(ws, published) -> None:
    assert published
    for event in published:
        known = private_comment_ids(ws.path)
        seen = str(sanitize_guest_document_event(event, private_comments=known))
        assert PRIVATE not in seen
        assert OPEN not in seen


def test_host_comment_is_saved_once_while_the_comment_record_is_locked(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, _token, published = _connected_link(minimal_project, sample_wav, monkeypatch)
    _lock_comment_record(monkeypatch)
    payload = {"body": "later", "author": "host", "timeline_start": 1.0}

    for _ in range(2):
        reply = submit_host_document_command(
            str(ws.path), "AddComment", payload, command_id="cmd-locked"
        )
        assert reply["ok"]

    assert [c.body for c in load_project(ws.path).comments].count("later") == 1
    assert private_comment_ids(ws.path) is None
    _assert_guests_got_no_comments(ws, published)


def test_link_comment_is_saved_while_the_comment_record_is_locked(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, token, published = _connected_link(minimal_project, sample_wav, monkeypatch)
    _lock_comment_record(monkeypatch)

    posted = share_add_comment(token, body="from the link", author="Sam", timeline_start=1.0)
    with pytest.raises(KeyError):
        share_add_reply(token, posted["id"], body="more", author="Sam")

    [saved] = [c for c in load_project(ws.path).comments if c.body == "from the link"]
    assert saved.replies == []
    _assert_guests_got_no_comments(ws, published)


def test_link_reads_no_comments_while_the_comment_record_is_locked(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _recorded_room(minimal_project, sample_wav)
    RecordLandingService(ws).land(align=lambda _p: None)
    token = _link(ws)
    _lock_comment_record(monkeypatch)

    seen = _guest_reads(token)
    assert PRIVATE not in seen
    assert OPEN not in seen
    _row, ws = open_share_workspace(token)
    state = DocumentSyncService.open(ws.path).guest_document_state(projection="full")
    assert state["snapshot"]["project"]["comments"] == []
    with pytest.raises(KeyError):
        share_add_reply(token, "live-private", body="hello", author="Sam")


@pytest.mark.parametrize("audience", ["host", "guest"])
def test_history_moves_and_other_commands_answer_while_the_comment_record_is_locked(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, audience
):
    ws, token, published = _connected_link(minimal_project, sample_wav, monkeypatch)
    _lock_comment_record(monkeypatch)
    if audience == "guest":
        share_add_comment(token, body="from the link", author="Sam", timeline_start=1.0)
    else:
        submit_host_command_result(str(ws.path), "AddChapter", {"title": "one", "time": 1.0})
    for move in ("UndoHistory", "RedoHistory"):
        head = DocumentSyncService.open(ws.path).document_snapshot()["project"]["history"]
        submit_host_command_result(str(ws.path), move, {"expected_head_id": head["head_id"]})

    DocumentSyncService.open(ws.path).publish_document_changed()

    _assert_guests_got_no_comments(ws, published)
