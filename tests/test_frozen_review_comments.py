"""Tests for stripping unreachable review_version_id on frozen and paused review shares."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from aligned_share_world import AlignedShareWorld, build_aligned_share_world
from podcast_mcp.models import load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.frozen_view import (
    ShareFrozenState,
    frozen_document_snapshot,
    frozen_guest_event,
    sanitize_frozen_comments,
)
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.collaboration.share_registry import get_share_registry
from podcast_mcp.services.collaboration.share_views import share_project_view
from test_share_frozen_timeline import _api, _is_document
from test_share_tokens_on_the_wire import Tap


@pytest.fixture
def world(tmp_path: Path, tmp_workspace: Path) -> AlignedShareWorld:
    del tmp_workspace
    return build_aligned_share_world(
        tmp_path,
        {
            "pinned_viewer": capabilities_for_role("viewer"),
            "pinned_commenter": capabilities_for_role("commenter"),
            "live_viewer": capabilities_for_role("viewer"),
            "live_commenter": capabilities_for_role("commenter"),
            "live_editor": capabilities_for_role("editor"),
        },
        unpinned={"live_viewer", "live_commenter", "live_editor"},
    )


def _pause(world: AlignedShareWorld, link: str, *, paused: bool = True) -> None:
    res = world.client.post(
        f"/api/shares/{world.tokens[link]}/pause",
        json={"path": str(world.path), "paused": paused},
    )
    assert res.status_code == 200, res.text


def _host_comment(world: AlignedShareWorld, body: str, timeline_start: float = 1.0) -> None:
    res = world.host(
        "AddComment",
        {"body": body, "author": "Host", "timeline_start": timeline_start},
    )
    assert res.status_code == 200, res.text


def _comment_by_body(comments: list[dict[str, Any]], body: str) -> dict[str, Any]:
    return next(c for c in comments if c.get("body") == body)


def _comment_from_frame(frame: dict[str, Any], body: str) -> dict[str, Any]:
    snap = frame.get("snapshot") or {}
    return _comment_by_body(snap["comments"], body)


def test_sanitize_frozen_comments_preserves_allowed_and_does_not_mutate_input() -> None:
    raw = [
        {"id": "c1", "body": "pre-pause", "review_version_id": "v1"},
        {"id": "c2", "body": "post-pause", "review_version_id": "v2"},
        {"id": "c3", "body": "untagged", "review_version_id": None},
    ]
    cleaned = sanitize_frozen_comments(raw, "v1")
    assert [c["review_version_id"] for c in cleaned] == ["v1", None, None]
    assert [c["review_version_id"] for c in raw] == ["v1", "v2", None]

    # Fails closed when allowed version is None or empty.
    assert [c["review_version_id"] for c in sanitize_frozen_comments(raw, None)] == [
        None,
        None,
        None,
    ]
    assert [c["review_version_id"] for c in sanitize_frozen_comments(raw, "")] == [
        None,
        None,
        None,
    ]


def test_frozen_snapshot_and_event_strip_unreachable_comment_versions() -> None:
    frozen = {"view": {"project_path": "", "meta": {"name": "ep"}, "tracks": []}}
    live = {
        "server_seq": 3,
        "state_token": "tok-3",
        "comments": [
            {"id": "c1", "body": "keep", "review_version_id": "v1"},
            {"id": "c2", "body": "drop", "review_version_id": "v2"},
        ],
        "history": {"head_id": "h1", "cursor": 0, "can_undo": False, "can_redo": False},
    }
    snap_out = frozen_document_snapshot(frozen, "shell", live, allowed_version_id="v1")
    assert [c["review_version_id"] for c in snap_out["comments"]] == ["v1", None]
    assert [c["review_version_id"] for c in snap_out["project"]["comments"]] == ["v1", None]

    # Default fail-closed when caller omits allowed_version_id.
    default_snap = frozen_document_snapshot(frozen, "shell", live)
    assert [c["review_version_id"] for c in default_snap["comments"]] == [None, None]

    event = {"type": "Delta", "plane": "document", "_frozen_snapshot": live}
    ev_out = frozen_guest_event(event, allowed_version_id="v1")
    assert [c["review_version_id"] for c in ev_out["snapshot"]["comments"]] == ["v1", None]

    default_ev = frozen_guest_event(event)
    assert [c["review_version_id"] for c in default_ev["snapshot"]["comments"]] == [None, None]


def test_paused_and_pinned_http_routes_strip_newer_version_ids_while_host_and_resume_keep_them(
    world: AlignedShareWorld,
) -> None:
    v1 = load_project(world.path).review.active_version_id
    assert v1
    _host_comment(world, "pre-pause comment", 1.0)

    _pause(world, "live_viewer", paused=True)
    _pause(world, "live_commenter", paused=True)

    ReviewService(ProjectWorkspace.open(world.path)).publish(label="Post-pause v2")
    v2 = load_project(world.path).review.active_version_id
    assert v2 and v2 != v1
    _host_comment(world, "post-pause comment", 2.0)

    # Host project comment keeps its v2 version id untouched.
    stored = {c.body: c for c in load_project(world.path).comments}
    assert stored["pre-pause comment"].review_version_id == v1
    assert stored["post-pause comment"].review_version_id == v2

    # Both paused live links and version-pinned links strip v2 while keeping v1.
    for link in ("live_viewer", "live_commenter", "pinned_viewer", "pinned_commenter"):
        pv = share_project_view(world.tokens[link])
        assert _comment_by_body(pv["comments"], "pre-pause comment")["review_version_id"] == v1
        post_pv = _comment_by_body(pv["comments"], "post-pause comment")
        assert post_pv["review_version_id"] is None

        route_res = world.client.get(_api(world, link, "project"))
        assert route_res.status_code == 200, route_res.text
        route_comments = route_res.json()["comments"]
        assert _comment_by_body(route_comments, "pre-pause comment")["review_version_id"] == v1
        assert _comment_by_body(route_comments, "post-pause comment")["review_version_id"] is None
        if link.startswith("live_"):
            assert v2 not in route_res.text

        for phase in ("full", "shell", "comments"):
            daw_res = world.client.get(_api(world, link, f"daw/project?phase={phase}"))
            assert daw_res.status_code == 200, daw_res.text
            assert v2 not in daw_res.text
            daw_comments = daw_res.json()["comments"]
            assert _comment_by_body(daw_comments, "pre-pause comment")["review_version_id"] == v1
            assert _comment_by_body(daw_comments, "post-pause comment")["review_version_id"] is None

        doc_res = world.client.get(_api(world, link, "daw/document/state"))
        assert doc_res.status_code == 200, doc_res.text
        assert v2 not in doc_res.text
        doc_snap = doc_res.json()
        assert (
            _comment_by_body(doc_snap["comments"], "pre-pause comment")["review_version_id"] == v1
        )
        assert (
            _comment_by_body(doc_snap["comments"], "post-pause comment")["review_version_id"]
            is None
        )
        assert (
            _comment_by_body(doc_snap["project"]["comments"], "post-pause comment")[
                "review_version_id"
            ]
            is None
        )

    # Paused guest posting its own comment still records and sees paused version v1.
    guest_post = world.client.post(
        _api(world, "live_commenter", "comments"),
        json={"body": "paused guest note", "author": "Guest", "timeline_start": 1.5},
    )
    assert guest_post.status_code == 200, guest_post.text
    assert guest_post.json()["comment"]["review_version_id"] == v1

    # Unpinned live editor link stays live and sees v2.
    live_ed = share_project_view(world.tokens["live_editor"])
    assert _comment_by_body(live_ed["comments"], "post-pause comment")["review_version_id"] == v2

    # Resuming the paused share restores live v2 review_version_id visibility.
    _pause(world, "live_viewer", paused=False)
    resumed_pv = share_project_view(world.tokens["live_viewer"])
    assert _comment_by_body(resumed_pv["comments"], "post-pause comment")["review_version_id"] == v2
    resumed_doc = world.client.get(_api(world, "live_viewer", "daw/document/state")).json()
    assert (
        _comment_by_body(resumed_doc["comments"], "post-pause comment")["review_version_id"] == v2
    )


def test_paused_and_pinned_ws_events_strip_newer_version_ids_live(
    world: AlignedShareWorld,
) -> None:
    v1 = load_project(world.path).review.active_version_id
    assert v1
    _host_comment(world, "ws pre-pause", 1.0)

    with (
        world.client.websocket_connect(
            _api(world, "live_viewer", "daw/ws?client_id=ltab&name=Live")
        ) as live_ws,
        world.client.websocket_connect(
            _api(world, "pinned_viewer", "daw/ws?client_id=ptab&name=Pinned")
        ) as pinned_ws,
    ):
        live_tap = Tap(live_ws)
        pinned_tap = Tap(pinned_ws)
        live_tap.until("live hello", lambda f: _is_document(f) and f.get("type") == "Snapshot")
        pinned_tap.until("pinned hello", lambda f: _is_document(f) and f.get("type") == "Snapshot")

        _pause(world, "live_viewer", paused=True)
        live_tap.until(
            "pause snapshot",
            lambda f: _is_document(f) and f.get("type") == "Snapshot" and f.get("sharing_paused"),
        )

        ReviewService(ProjectWorkspace.open(world.path)).publish(label="Post-pause WS v2")
        v2 = load_project(world.path).review.active_version_id
        assert v2 and v2 != v1
        _host_comment(world, "ws post-pause", 2.0)

        live_frame = live_tap.until(
            "live paused comment",
            lambda f: (
                _is_document(f)
                and any(
                    c.get("body") == "ws post-pause"
                    for c in (f.get("snapshot") or {}).get("comments", [])
                )
            ),
        )
        pinned_frame = pinned_tap.until(
            "pinned comment",
            lambda f: (
                _is_document(f)
                and any(
                    c.get("body") == "ws post-pause"
                    for c in (f.get("snapshot") or {}).get("comments", [])
                )
            ),
        )

        for frame in (live_frame, pinned_frame):
            pre_c = _comment_from_frame(frame, "ws pre-pause")
            post_c = _comment_from_frame(frame, "ws post-pause")
            assert pre_c["review_version_id"] == v1
            assert post_c["review_version_id"] is None
            assert v2 not in json.dumps(frame)


def test_shown_event_fallback_still_strips_newer_version_id_when_timeline_unreadable(
    world: AlignedShareWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    v1 = load_project(world.path).review.active_version_id
    assert v1
    _pause(world, "live_viewer", paused=True)
    ReviewService(ProjectWorkspace.open(world.path)).publish(label="Post-pause v2")
    v2 = load_project(world.path).review.active_version_id
    assert v2 and v2 != v1

    row = get_share_registry().get_active(world.tokens["live_viewer"])
    assert row is not None
    state = ShareFrozenState(row, ProjectWorkspace.open(world.path))
    monkeypatch.setattr(
        state, "_shown_snapshot", lambda _live: (_ for _ in ()).throw(OSError("gone"))
    )

    event = {
        "type": "Delta",
        "plane": "document",
        "_frozen_snapshot": {
            "server_seq": 9,
            "state_token": "s9",
            "comments": [
                {"id": "c1", "body": "keep", "review_version_id": v1},
                {"id": "c2", "body": "strip", "review_version_id": v2},
            ],
            "history": {"head_id": "h1", "cursor": 0, "can_undo": False, "can_redo": False},
        },
    }
    shown = state.shown_event(event)
    comments = shown["snapshot"]["comments"]
    assert [_comment_by_body(comments, "keep")["review_version_id"]] == [v1]
    assert [_comment_by_body(comments, "strip")["review_version_id"]] == [None]
