"""Tests for Pause sharing and host editing presence isolation (#5990, #3127 Slice 2B)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aligned_share_world import MOODY, UNCLE, AlignedShareWorld, build_aligned_share_world
from podcast_mcp.cli.main import app
from podcast_mcp.mcp.server import set_review_share_paused_tool
from podcast_mcp.models import load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    PausedViewUnavailableError,
    SharePauseNotLiveError,
    ShareService,
    get_share_registry,
    share_project_view,
)
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.collaboration.share_pause import (
    PAUSED_META_NAME,
    cleanup_paused_snapshot,
    paused_snapshot_dir,
)
from podcast_mcp.services.collaboration.share_registry import SqliteShareRegistry
from test_share_frozen_timeline import (
    _api,
    _assert_host_client_stripped,
    _clip_count,
    _cut,
    _is_document,
    _project,
    _seed_host_session,
    _session_snapshot,
)


@pytest.fixture
def world(tmp_path, tmp_workspace) -> AlignedShareWorld:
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


def _pause_res(world: AlignedShareWorld, link: str, paused: bool = True):
    return world.client.post(
        f"/api/shares/{world.tokens[link]}/pause",
        json={"path": str(world.path), "paused": paused},
    )


def _suggest(world: AlignedShareWorld, link: str, word: int = UNCLE):
    return world.guest(
        link, "EditSelectedRange", {"action": "cut", "targets": [world.target(word)]}
    )


def test_registry_schema_and_restorable_revoke_preserve_pause_state(tmp_path: Path) -> None:
    db_path = tmp_path / "share_registry.sqlite"
    reg = SqliteShareRegistry(db_path)
    ws_dir = str((tmp_path / "ep").resolve())
    reg.claim_active(
        {
            "token": "calm-live-fox",
            "id": "sh1234",
            "project_workspace": ws_dir,
            "review_version_id": "v1",
            "capabilities": capabilities_for_role("commenter"),
            "kind": "review",
            "role": None,
            "session_id": None,
            "follow_latest": True,
        }
    )
    updated = reg.set_paused(
        "calm-live-fox", project_workspace=ws_dir, paused=True, paused_at="2026-12-17T08:00:00Z"
    )
    assert updated.get("paused") is True
    assert updated.get("paused_at") == "2026-12-17T08:00:00Z"

    from datetime import timedelta

    reg.begin_pending_revoke(
        ["calm-live-fox"],
        project_workspace=ws_dir,
        group_id="calm-live-fox",
        window=timedelta(seconds=30),
    )
    restored = reg.restore_group("calm-live-fox", project_workspace=ws_dir)
    assert len(restored) == 1
    active = reg.get_active("calm-live-fox")
    assert active is not None
    assert active.get("paused") is True
    assert active.get("paused_at") == "2026-12-17T08:00:00Z"
    reg.close()


@pytest.mark.parametrize("link", ("pinned_viewer", "pinned_commenter"))
def test_pause_refuses_pinned_links(world: AlignedShareWorld, link: str) -> None:
    svc = ShareService(ProjectWorkspace.open(world.path))
    with pytest.raises(SharePauseNotLiveError):
        svc.set_paused(world.tokens[link], paused=True)
    res = _pause_res(world, link, paused=True)
    assert res.status_code == 409, res.text
    assert res.headers.get("X-Sharecut-Error-Code") == "share_pause_not_live"


def test_pause_refuses_listen_and_record_and_missing(world: AlignedShareWorld) -> None:
    svc = ShareService(ProjectWorkspace.open(world.path))
    with pytest.raises(KeyError):
        svc.set_paused("missing-nonexistent-token", paused=True)

    res = world.client.post(
        "/api/shares/missing-nonexistent-token/pause",
        json={"path": str(world.path), "paused": True},
    )
    assert res.status_code == 404
    assert res.headers.get("X-Sharecut-Error-Code") == "share_not_found"

    # Simulated deliver_listen row must also refuse pause
    row = get_share_registry().get_active(world.tokens["pinned_viewer"])
    assert row is not None
    rec = svc.create_record_room()
    guest_rec_token = rec["guest"]["token"]
    with pytest.raises(SharePauseNotLiveError):
        svc.set_paused(guest_rec_token, paused=True)


def test_pause_freezes_timeline_proxies_and_edits_while_keeping_comments_live(
    world: AlignedShareWorld,
) -> None:
    token = world.tokens["live_editor"]
    share_id = get_share_registry().get_active(token)["id"]
    before_clips = _clip_count(_project(world, "live_editor"))

    # Pause live_editor via REST; token/URL stay identical
    paused = _pause_res(world, "live_editor", paused=True)
    assert paused.status_code == 200, paused.text
    share_body = paused.json()["share"]
    assert share_body["token"] == token
    assert share_body.get("paused") is True

    proj = load_project(world.path)
    snap_dir = paused_snapshot_dir(proj, str(share_id))
    assert (snap_dir / "timeline.json").is_file()
    assert (snap_dir / PAUSED_META_NAME).is_file()

    # Subsequent host cut + newly published version must NOT move paused live_editor
    _cut(world)
    ReviewService(ProjectWorkspace.open(world.path)).publish(label="After pause")

    view = share_project_view(token)
    assert view["sharing_paused"] is True
    assert view["link_follows_latest"] is True
    assert view["frozen_review_view"] is False
    assert _clip_count(_project(world, "live_editor")) == before_clips

    # Other unpinned links that were NOT paused keep seeing live edits
    assert _clip_count(_project(world, "live_commenter")) > before_clips

    # Editing/suggesting on paused link is refused with 409 share_paused
    cmd_res = _suggest(world, "live_editor", word=UNCLE)
    assert cmd_res.status_code == 409, cmd_res.text
    assert cmd_res.headers.get("X-Sharecut-Error-Code") == "share_paused"

    # Comments still work on the paused link!
    comment_res = world.client.post(
        _api(world, "live_editor", "comments"),
        json={"body": "Pause comment ok", "author": "guest", "timeline_start": 1.0},
    )
    assert comment_res.status_code == 200, comment_res.text
    assert any(
        c["body"] == "Pause comment ok"
        for c in _project(world, "live_editor", "comments")["comments"]
    )

    # Resuming clears pause snapshot and catches up cleanly on the same URL/token
    resumed = _pause_res(world, "live_editor", paused=False)
    assert resumed.status_code == 200, resumed.text
    assert not resumed.json()["share"].get("paused")
    assert not snap_dir.exists()
    assert share_project_view(token)["sharing_paused"] is False
    assert _clip_count(_project(world, "live_editor")) > before_clips
    assert _suggest(world, "live_editor", word=MOODY).status_code == 200


def test_missing_pause_snapshot_fails_closed(world: AlignedShareWorld) -> None:
    svc = ShareService(ProjectWorkspace.open(world.path))
    token = world.tokens["live_viewer"]
    share_id = get_share_registry().get_active(token)["id"]
    svc.set_paused(token, paused=True)
    cleanup_paused_snapshot(load_project(world.path), str(share_id))
    with pytest.raises(PausedViewUnavailableError):
        share_project_view(token)
    svc.set_paused(token, paused=False)


def test_ws_pause_resume_clears_and_restores_editing_presence_and_timeline(
    world: AlignedShareWorld,
) -> None:
    from podcast_mcp.services.session_sync import SessionSyncService, SyncCommand
    from test_share_tokens_on_the_wire import Tap

    _seed_host_session(world)
    SessionSyncService(ProjectWorkspace.open(world.path).project).submit(
        SyncCommand(
            type="PresenceHeartbeat",
            payload={
                "label": "Host",
                "playhead_sec": 12.5,
                "meta": {
                    "display_name": "Host",
                    "selection": {"kind": "track", "track_id": "reference"},
                    "editing": {
                        "start_sec": 1.0,
                        "end_sec": 3.5,
                        "track_id": "reference",
                        "label": "Being edited",
                    },
                },
            },
            client_id="host-browser-1",
            role="viewer",
            client_seq=3,
        )
    )
    svc = ShareService(ProjectWorkspace.open(world.path))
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

        live_host = next(
            c
            for c in _session_snapshot(live_tap.seen)["clients"]
            if c["client_id"] == "host-browser-1"
        )
        assert (live_host.get("meta") or {}).get("editing") == {
            "start_sec": 1.0,
            "end_sec": 3.5,
            "track_id": "reference",
            "label": "Being edited",
        }
        pinned_host = next(
            c
            for c in _session_snapshot(pinned_tap.seen)["clients"]
            if c["client_id"] == "host-browser-1"
        )
        _assert_host_client_stripped(pinned_host)
        assert "editing" not in (pinned_host.get("meta") or {})

        # Pause while guest WS is connected -> immediate stripped Presence & frozen Snapshot
        svc.set_paused(world.tokens["live_viewer"], paused=True)
        pause_frames = live_tap.until(
            "paused roster",
            lambda f: (
                f.get("plane") == "session"
                and f.get("type") == "Presence"
                and any(
                    c["client_id"] == "host-browser-1"
                    and "editing" not in (c.get("meta") or {})
                    and c.get("playhead_sec") is None
                    for c in (f.get("clients") or [])
                )
            ),
        )
        assert pause_frames

        before_cut = _clip_count(_project(world, "live_viewer"))
        _cut(world)
        # Live comment still arrives over the paused socket without leaking timeline patch
        comment = world.client.post(
            _api(world, "live_commenter", "comments"),
            json={"body": "live while paused", "author": "peer", "timeline_start": 0.5},
        )
        assert comment.status_code == 200
        cmt_frame = live_tap.until(
            "comment while paused",
            lambda f: (
                _is_document(f)
                and any(
                    c.get("body") == "live while paused"
                    for c in (f.get("snapshot") or {}).get("comments", [])
                )
            ),
        )
        assert cmt_frame
        for frame in live_tap.seen:
            if _is_document(frame) and frame.get("type") == "Applied":
                snap = frame.get("snapshot") or {}
                assert "patch" not in snap and "delta" not in snap

        # Resume -> pushes live Snapshot with host cut + restores host editing presence
        svc.set_paused(world.tokens["live_viewer"], paused=False)
        resumed_frames = live_tap.until(
            "resumed snapshot",
            lambda f: (
                _is_document(f)
                and f.get("type") == "Snapshot"
                and _clip_count((f.get("snapshot") or {}).get("project", {})) > before_cut
            ),
        )
        assert resumed_frames
        resumed_presence = live_tap.until(
            "resumed presence",
            lambda f: (
                f.get("plane") == "session"
                and f.get("type") == "Presence"
                and any(
                    c["client_id"] == "host-browser-1"
                    and (c.get("meta") or {}).get("editing") is not None
                    for c in (f.get("clients") or [])
                )
            ),
        )
        assert resumed_presence


def test_cli_and_mcp_pause_resume_share_parity(world: AlignedShareWorld) -> None:
    token = world.tokens["live_commenter"]
    runner = CliRunner()
    res_pause = runner.invoke(
        app,
        ["review", "pause-share", "--project", str(world.path), "--token", token],
    )
    assert res_pause.exit_code == 0, res_pause.output
    assert json.loads(res_pause.stdout)["paused"] is True
    assert share_project_view(token)["sharing_paused"] is True

    res_resume = runner.invoke(
        app,
        ["review", "pause-share", "--project", str(world.path), "--token", token, "--resume"],
    )
    assert res_resume.exit_code == 0, res_resume.output
    assert not json.loads(res_resume.stdout).get("paused")
    assert share_project_view(token)["sharing_paused"] is False

    mcp_paused = json.loads(set_review_share_paused_tool(str(world.path), token, paused=True))
    assert mcp_paused["paused"] is True
    mcp_resumed = json.loads(set_review_share_paused_tool(str(world.path), token, paused=False))
    assert not mcp_resumed.get("paused")


def test_permanent_revoke_cleans_pause_snapshot(world: AlignedShareWorld) -> None:
    svc = ShareService(ProjectWorkspace.open(world.path))
    token = world.tokens["live_viewer"]
    share_id = str(get_share_registry().get_active(token)["id"])
    svc.set_paused(token, paused=True)
    snap_dir = paused_snapshot_dir(load_project(world.path), share_id)
    assert snap_dir.exists()
    svc.revoke(token, restorable_for=None)
    assert not snap_dir.exists()
