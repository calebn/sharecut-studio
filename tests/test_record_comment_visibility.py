from __future__ import annotations

import pytest

from podcast_mcp.models import load_project, save_project
from podcast_mcp.project import store as project_store
from podcast_mcp.services.collaboration import share_preview, share_views
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_access import open_share_workspace
from podcast_mcp.services.collaboration.share_comments import (
    share_add_comment,
    share_add_reply,
    share_set_action_done,
)
from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_document_event
from podcast_mcp.services.document.session_suggestion import SessionSuggestionService
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.record.landing import RecordLandingService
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
        payload = _comment_payload(cid, body=body, pressed=pressed)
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
    payload = _comment_payload("private", body=PRIVATE, pressed=1_000)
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
    seen = str(sanitize_guest_document_event(event))
    assert "from the link" in seen
    assert PRIVATE not in seen
    for view in (share_views.share_project_view, share_views.share_daw_project_view):
        assert PRIVATE not in str(view(pinned)["comments"])
    assert OPEN in str(share_views.share_project_view(pinned)["comments"])
