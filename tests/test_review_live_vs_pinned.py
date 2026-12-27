"""Unpinned Review links are live; only pinned links freeze (#5315, D-review-live-vs-pinned)."""

from __future__ import annotations

from typing import Any

import pytest

from aligned_share_world import (
    MOODY,
    UNCLE,
    AlignedShareWorld,
    build_aligned_share_world,
    render_stems,
)
from podcast_mcp.models import load_project
from podcast_mcp.services.collaboration.frozen_view import is_pinned_frozen
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.collaboration.share_views import share_project_view
from test_share_frozen_timeline import (
    _api,
    _assert_host_client_stripped,
    _clip_count,
    _cut,
    _frames_until,
    _is_document,
    _is_frozen_refusal,
    _project,
    _seed_host_session,
    _session_snapshot,
)

LIVE = ("live_viewer", "live_commenter")
PINNED = ("viewer", "commenter")


@pytest.fixture
def world(tmp_path, tmp_workspace) -> AlignedShareWorld:
    return build_aligned_share_world(
        tmp_path,
        {
            "viewer": capabilities_for_role("viewer"),
            "commenter": capabilities_for_role("commenter"),
            "live_viewer": capabilities_for_role("viewer"),
            "live_commenter": capabilities_for_role("commenter"),
            "live_editor": capabilities_for_role("editor"),
        },
        unpinned={"live_viewer", "live_commenter", "live_editor"},
    )


def test_pinned_frozen_predicate_follows_follow_latest_and_role():
    viewer = capabilities_for_role("viewer")
    editor = capabilities_for_role("editor")
    assert is_pinned_frozen({"capabilities": viewer, "follow_latest": False})
    assert not is_pinned_frozen({"capabilities": viewer, "follow_latest": True})
    assert not is_pinned_frozen({"capabilities": editor, "follow_latest": False})


@pytest.mark.parametrize("link", LIVE)
def test_unpinned_link_serves_the_live_timeline_and_document_state(world, link):
    before = _clip_count(_project(world, link))
    _cut(world)
    live = _clip_count(_project(world, "live_editor"))
    assert live > before
    assert _clip_count(_project(world, link)) == live
    assert _clip_count(_project(world, link, "clips")) == live
    state = world.client.get(_api(world, link, "daw/document/state?phase=full"))
    assert state.status_code == 200, state.text
    assert _clip_count(state.json()["project"]) == live


@pytest.mark.parametrize("link", LIVE)
def test_unpinned_link_is_not_flagged_frozen_in_bootstrap(world, link):
    view = share_project_view(world.tokens[link])
    assert view["frozen_review_view"] is False
    assert view["link_follows_latest"] is True


@pytest.mark.parametrize("link", PINNED)
def test_pinned_link_stays_on_the_published_timeline(world, link):
    published = _clip_count(_project(world, link))
    _cut(world)
    assert _clip_count(_project(world, "live_editor")) > published
    assert _clip_count(_project(world, link)) == published
    assert share_project_view(world.tokens[link])["frozen_review_view"] is True


@pytest.mark.parametrize("link", LIVE)
def test_unpinned_socket_receives_live_document_deltas(world, link):
    with world.client.websocket_connect(_api(world, link, "daw/ws")) as socket:
        _frames_until(socket, lambda f: _is_document(f) and "snapshot" in f)
        _cut(world)
        frames = _frames_until(
            socket,
            lambda f: (
                _is_document(f)
                and any(k in (f.get("snapshot") or {}) for k in ("patch", "delta", "project"))
            ),
        )
    assert frames


@pytest.mark.parametrize("link", PINNED)
def test_pinned_socket_receives_no_live_timeline(world, link):
    body = f"{link} note"

    def carries(frame: dict[str, Any]) -> bool:
        comments = (frame.get("snapshot") or {}).get("comments", [])
        return _is_document(frame) and any(c.get("body") == body for c in comments)

    with world.client.websocket_connect(_api(world, link, "daw/ws")) as socket:
        _frames_until(socket, lambda f: _is_document(f) and "snapshot" in f)
        _cut(world)
        posted = world.client.post(
            _api(world, "commenter", "comments"),
            json={"body": body, "author": "guest", "timeline_start": 1.0},
        )
        assert posted.status_code == 200, posted.text
        frames = _frames_until(socket, carries)
    for frame in frames:
        if _is_document(frame):
            snap = frame.get("snapshot") or {}
            assert "patch" not in snap and "delta" not in snap


def _host_row(frames: list[dict[str, Any]]) -> dict[str, Any]:
    clients = _session_snapshot(frames)["clients"]
    return next(c for c in clients if c["client_id"] == "host-browser-1")


def test_host_presence_reaches_unpinned_viewer_and_not_pinned_viewer(world):
    from test_share_tokens_on_the_wire import Tap

    _seed_host_session(world)
    with (
        world.client.websocket_connect(
            _api(world, "live_viewer", "daw/ws?client_id=ltab&name=Live")
        ) as live_ws,
        world.client.websocket_connect(
            _api(world, "viewer", "daw/ws?client_id=ptab&name=Pinned")
        ) as pinned_ws,
    ):
        live_tap = Tap(live_ws)
        pinned_tap = Tap(pinned_ws)
        live_tap.until("live hello", lambda f: _is_document(f) and f.get("type") == "Snapshot")
        pinned_tap.until("pinned hello", lambda f: _is_document(f) and f.get("type") == "Snapshot")
        live_host = _host_row(live_tap.seen)
        assert live_host["playhead_sec"] == 12.5
        assert (live_host.get("meta") or {}).get("selection") == {
            "kind": "track",
            "track_id": "reference",
        }
        _assert_host_client_stripped(_host_row(pinned_tap.seen))


def _suggest(world: AlignedShareWorld, link: str, word: int = UNCLE):
    return world.guest(
        link, "EditSelectedRange", {"action": "cut", "targets": [world.target(word)]}
    )


def test_unpinned_commenter_can_suggest_a_cut(world):
    res = _suggest(world, "live_commenter")
    assert res.status_code == 200, res.text
    assert load_project(world.path).edit_decisions


def test_unpinned_viewer_cannot_suggest_a_cut(world):
    res = _suggest(world, "live_viewer", MOODY)
    assert res.status_code == 403, res.text
    assert not _is_frozen_refusal(res)
    assert load_project(world.path).edit_decisions == []


def test_pinned_commenter_suggestion_is_refused_as_frozen(world):
    res = _suggest(world, "commenter")
    assert _is_frozen_refusal(res), res.text
    assert load_project(world.path).edit_decisions == []


def test_audio_route_is_live_for_unpinned_and_exact_version_for_pinned(world):
    render_stems(world)
    version = load_project(world.path).review.versions[0]
    pinned = world.client.get(_api(world, "viewer", f"daw/audio?kind=premix&v={version.id}"))
    assert pinned.status_code == 200, pinned.text
    stale = world.client.get(_api(world, "viewer", "daw/audio?kind=premix&v=not-the-version"))
    assert stale.status_code == 404
    track = load_project(world.path).tracks[0].id
    for link in LIVE:
        live = world.client.get(_api(world, link, "daw/audio?kind=premix"))
        assert live.status_code == 200, live.text
        stem = world.client.get(_api(world, link, f"daw/audio?kind=stem&track_id={track}"))
        assert not _is_frozen_refusal(stem), stem.text
    pinned_stem = world.client.get(_api(world, "viewer", f"daw/audio?kind=stem&track_id={track}"))
    assert _is_frozen_refusal(pinned_stem)


def _host_share(world: AlignedShareWorld, **body: Any) -> str:
    res = world.client.post("/api/shares", json={"path": str(world.path), "role": "viewer", **body})
    assert res.status_code == 200, res.text
    return res.json()["share"]["token"]


def _host_share_clips(world: AlignedShareWorld, token: str) -> int:
    res = world.client.get(f"/api/review/{token}/daw/project?phase=clips")
    assert res.status_code == 200, res.text
    return _clip_count(res.json())


def test_deliver_listen_link_is_pinned_and_frozen(world):
    token = _host_share(world, freeze=True)
    published = _host_share_clips(world, token)
    _cut(world)
    assert _host_share_clips(world, token) == published
    assert share_project_view(token)["frozen_review_view"] is True


def test_host_share_without_freeze_is_live(world):
    token = _host_share(world)
    published = _host_share_clips(world, token)
    _cut(world)
    assert _host_share_clips(world, token) > published


def test_unpinned_links_are_live_and_pinned_links_are_frozen(world):
    published = _clip_count(_project(world, "viewer"))
    _cut(world)
    live = _clip_count(_project(world, "live_editor"))
    assert live > published
    for link in LIVE:
        assert _clip_count(_project(world, link)) == live
        assert share_project_view(world.tokens[link])["frozen_review_view"] is False
    for link in PINNED:
        assert _clip_count(_project(world, link)) == published
        assert share_project_view(world.tokens[link])["frozen_review_view"] is True
