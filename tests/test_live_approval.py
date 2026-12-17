"""Tests for live episode approval state, changed-since-approved, HTTP, MCP, and CLI."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.edits.comments import add_comment, resolve_comment
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.tools.review_approval import (
    clear_review_approval_tool,
    review_approval_status_tool,
)
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    Clip,
    EpisodeProject,
    ReviewMixVersion,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    CAP_PLAY,
    LiveApprovalService,
    ShareService,
    capabilities_for_role,
)
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.remote_mcp.allowlist import tool_allowed
from podcast_mcp.services.remote_mcp.context import (
    clear_remote_mcp_context,
    resolve_remote_mcp_context,
    set_remote_mcp_context,
)
from podcast_mcp.services.remote_mcp.tools import call_tool, list_tool_defs
from podcast_mcp.services.session_sync import get_hub
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError


def _make_workspace(tmp_path: Path) -> ProjectWorkspace:
    ws_dir = tmp_path / "ep"
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(ws_dir, name="Approval Ep")

        def _seed(proj: EpisodeProject) -> None:
            proj.sources.append(SourceRecording(id="src-1", path="raw/host.wav", duration_sec=60.0))
            proj.timeline.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE))
            proj.timeline.clips.append(
                Clip(
                    id="c1",
                    track_id="host",
                    source_id="src-1",
                    source_start=0.0,
                    source_end=60.0,
                    timeline_start=0.0,
                    timeline_end=60.0,
                )
            )
            proj.timeline.duration_sec = 60.0
            proj.transcript_data.per_track.append(
                Transcript(
                    track_id="host",
                    source_id="src-1",
                    words=[
                        TranscriptWord(text="hello", start=1.0, end=1.5),
                        TranscriptWord(text="um", start=2.0, end=2.3),
                    ],
                )
            )
            proj.review.versions.append(
                ReviewMixVersion(
                    id="v1",
                    label="Cut 1",
                    created_at="2026-12-17T00:00:00Z",
                    audio_relpath="artifacts/review/v1/mix.wav",
                )
            )
            proj.review.active_version_id = "v1"

        ws.mutate("initial", "initial", _seed)
    return ws


def _mint_share(
    ws: ProjectWorkspace,
    *,
    role: str = "commenter",
    follow_latest: bool = True,
    with_mcp: bool = False,
    caps: list[str] | None = None,
) -> dict[str, Any]:
    svc = ShareService(ws)
    return svc.create(
        review_version_id="v1",
        capabilities=caps if caps is not None else capabilities_for_role(role, with_mcp=with_mcp),
        follow_latest=follow_latest,
    )


def test_live_approval_lifecycle_non_audio_vs_audio_and_undo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_SHARE_REGISTRY", str(tmp_path / "share_registry.sqlite"))
    ws = _make_workspace(tmp_path)
    share = _mint_share(ws, role="commenter", follow_latest=True)
    token = share["token"]

    # Initially none for both host and guest.
    assert LiveApprovalService.host_status(ws)["status"] == "none"
    initial_guest = LiveApprovalService.guest_status(token)
    assert initial_guest["status"] == "none"
    assert initial_guest["can_approve"] is True
    assert initial_guest["reviewer_role"] == "commenter"

    # Approving does not mutate episode.sharecut or undo history.
    bytes_before = ws.path.read_bytes()
    head_before = ws.project.history.head_id()
    approved = LiveApprovalService.guest_approve(token, reviewer_name="Host")
    assert approved["status"] == "approved"
    assert approved["reviewer_label"] == "Host (guest)"
    assert approved["approved_edit_head_id"] == ws.project.history.edit_head_id()
    assert ws.path.read_bytes() == bytes_before
    assert ws.project.history.head_id() == head_before

    host_view = LiveApprovalService.host_status(ws)
    assert host_view["status"] == "approved"
    assert host_view["approved_count"] == 1
    assert host_view["changed_count"] == 0
    assert host_view["approvals"][0]["share_id"] == share["id"]

    # Non-audio edits (comments + resolve + track label rename + word text/suppressed) keep status == approved.
    def _edit_text_and_suppressed(p: EpisodeProject) -> None:
        p.timeline.tracks[0].label = "Main Host"
        p.transcript_data.per_track[0].words[0].text = "Hello"
        p.transcript_data.per_track[0].words[0].suppressed = True

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate(
            "before comment",
            "after comment",
            lambda p: add_comment(p, body="Looks great", author="Host", timeline_start=5.0),
        )
        comment_id = ws.project.review.comments[0].id
        ws.mutate(
            "before resolve",
            "after resolve",
            lambda p: resolve_comment(p, comment_id, resolved=True, by="Host"),
        )
        ws.mutate(
            "before rename track and text",
            "after rename track and text",
            _edit_text_and_suppressed,
        )
    assert LiveApprovalService.guest_status(token)["status"] == "approved"
    assert LiveApprovalService.host_status(ws)["status"] == "approved"

    # Muting a word via ignored=True (SetTranscriptWordsIgnored) alters heard audio -> changed_since_approved, and Undo restores approved.
    def _ignore_word(p: EpisodeProject) -> None:
        p.transcript_data.per_track[0].words[1].ignored = True

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before ignore word", "after ignore word", _ignore_word)
    assert LiveApprovalService.guest_status(token)["status"] == "changed_since_approved"
    assert LiveApprovalService.host_status(ws)["status"] == "changed_since_approved"
    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ws).undo()
    assert LiveApprovalService.guest_status(token)["status"] == "approved"
    assert LiveApprovalService.host_status(ws)["status"] == "approved"

    # Audio edit (envelope / fader / clip trim) flips immediately to changed_since_approved.
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate(
            "before fader",
            "after fader",
            lambda p: setattr(p.timeline.tracks[0], "fader_db", -3.0),
        )
    changed_guest = LiveApprovalService.guest_status(token)
    assert changed_guest["status"] == "changed_since_approved"
    host_changed = LiveApprovalService.host_status(ws)
    assert host_changed["status"] == "changed_since_approved"
    assert host_changed["approved_count"] == 0
    assert host_changed["changed_count"] == 1

    # Undo back to the approved audio state restores status == approved automatically.
    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ws).undo()
    assert LiveApprovalService.guest_status(token)["status"] == "approved"
    assert LiveApprovalService.host_status(ws)["status"] == "approved"

    # Another audio edit (volume envelope) flips to changed_since_approved; 1-tap re-approve restores.
    def _add_env(p: EpisodeProject) -> None:
        p.mix.automation_envelopes.append(
            AutomationEnvelope(
                track_id="host",
                parameter="volume",
                points=[
                    AutomationPoint(id="p1", time=0.0, value=0.5),
                    AutomationPoint(id="p2", time=10.0, value=0.5),
                ],
            )
        )

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before env", "after env", _add_env)
    assert LiveApprovalService.guest_status(token)["status"] == "changed_since_approved"
    reapproved = LiveApprovalService.guest_approve(token, reviewer_name="Producer Alex")
    assert reapproved["status"] == "approved"
    assert reapproved["reviewer_label"] == "Producer Alex"
    assert reapproved["approved_edit_head_id"] == ws.project.history.edit_head_id()

    # Revoking the share removes it from active host approvals automatically.
    ShareService(ws).revoke(token)
    assert LiveApprovalService.host_status(ws)["status"] == "none"
    assert LiveApprovalService.host_status(ws)["approvals"] == []


def test_live_approval_authz_roles_pinned_and_ws_broadcast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_SHARE_REGISTRY", str(tmp_path / "share_registry.sqlite"))
    ws = _make_workspace(tmp_path)
    viewer = _mint_share(ws, role="viewer", follow_latest=True)
    commenter = _mint_share(ws, role="commenter", follow_latest=True)
    editor = _mint_share(ws, role="editor", follow_latest=True)
    pinned = _mint_share(ws, role="commenter", follow_latest=False)
    listen_only = _mint_share(ws, follow_latest=True, caps=[CAP_PLAY])

    # Viewer can read (can_approve=False) without creating sync.db, and cannot approve or clear.
    sync_db = ws.project.workspace_path() / "artifacts" / "session" / "sync.db"
    assert not sync_db.exists()
    assert LiveApprovalService.host_status(ws)["status"] == "none"
    v_status = LiveApprovalService.guest_status(viewer["token"])
    assert v_status["status"] == "none"
    assert v_status["can_approve"] is False
    assert not sync_db.exists()
    with pytest.raises(CodedPermissionError) as exc_v:
        LiveApprovalService.guest_approve(viewer["token"])
    assert exc_v.value.code == "share_capability_required"
    with pytest.raises(CodedPermissionError) as exc_v_del:
        LiveApprovalService.guest_clear(viewer["token"])
    assert exc_v_del.value.code == "share_capability_required"

    # Pinned link is refused on read & write with live_approval_pinned_link.
    with pytest.raises(CodedValueError) as exc_pin:
        LiveApprovalService.guest_status(pinned["token"])
    assert exc_pin.value.code == "live_approval_pinned_link"
    with pytest.raises(CodedValueError) as exc_pin_w:
        LiveApprovalService.guest_approve(pinned["token"])
    assert exc_pin_w.value.code == "live_approval_pinned_link"

    # Listen-only link (no review role) is refused with live_approval_unavailable.
    with pytest.raises(CodedPermissionError) as exc_listen:
        LiveApprovalService.guest_status(listen_only["token"])
    assert exc_listen.value.code == "live_approval_unavailable"

    # WS hub receives ReviewApprovalChanged on approve and clear.
    loop = asyncio.new_event_loop()
    hub = get_hub()
    session_key = str(ws.project.workspace_path().resolve())
    queue = hub.subscribe(session_key, loop)
    try:
        LiveApprovalService.guest_approve(commenter["token"], reviewer_name="Sam")
        # Live Viewer now sees read-only episode approval without another guest's name.
        v_approved = LiveApprovalService.guest_status(viewer["token"])
        assert v_approved["status"] == "approved"
        assert v_approved["can_approve"] is False
        assert v_approved["reviewer_label"] is None
        LiveApprovalService.guest_approve(editor["token"], reviewer_name="Pat")
        LiveApprovalService.guest_clear(commenter["token"])
        loop.run_until_complete(asyncio.sleep(0))
        events: list[dict[str, Any]] = []
        while not queue.empty():
            events.append(queue.get_nowait())
        approval_events = [e for e in events if e.get("type") == "ReviewApprovalChanged"]
        assert len(approval_events) == 3
    finally:
        hub.unsubscribe(session_key, queue)
        loop.close()


def test_live_approval_http_routes_and_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_SHARE_REGISTRY", str(tmp_path / "share_registry.sqlite"))
    monkeypatch.setenv("PODCAST_RATE_LIMIT", "0")
    ws = _make_workspace(tmp_path)
    viewer = _mint_share(ws, role="viewer", follow_latest=True)
    commenter = _mint_share(ws, role="commenter", follow_latest=True)
    pinned = _mint_share(ws, role="commenter", follow_latest=False)

    app = create_app()
    client = TestClient(app)

    # Host GET starts none.
    r = client.get("/api/review-approvals", params={"path": str(ws.path)})
    assert r.status_code == 200
    assert r.json()["status"] == "none"

    # Relayed request cannot access host route.
    r_relay = client.get(
        "/api/review-approvals",
        params={"path": str(ws.path)},
        headers={"X-Sharecut-Relayed": "1"},
    )
    assert r_relay.status_code == 403

    # Viewer GET ok, POST forbidden (403 share_capability_required).
    r_v = client.get(f"/api/review/{viewer['token']}/approval")
    assert r_v.status_code == 200
    assert r_v.json()["can_approve"] is False
    r_v_post = client.post(f"/api/review/{viewer['token']}/approval", json={})
    assert r_v_post.status_code == 403
    assert r_v_post.headers.get("X-Sharecut-Error-Code") == "share_capability_required"

    # Pinned link returns 409 live_approval_pinned_link.
    r_pin = client.get(f"/api/review/{pinned['token']}/approval")
    assert r_pin.status_code == 409
    assert r_pin.headers.get("X-Sharecut-Error-Code") == "live_approval_pinned_link"

    # Real Deliver Listen link (deliver_listen=True, caps=["play", "view"]) returns 403 live_approval_unavailable.
    from podcast_mcp.services.collaboration.review_shares import create_listen_share

    real_listen = create_listen_share(
        ws.project,
        review_version_id="v1",
        capabilities=["play", "view"],
    )
    r_listen = client.get(f"/api/review/{real_listen['token']}/approval")
    assert r_listen.status_code == 403
    assert r_listen.headers.get("X-Sharecut-Error-Code") == "live_approval_unavailable"
    r_listen_post = client.post(f"/api/review/{real_listen['token']}/approval", json={})
    assert r_listen_post.status_code == 403
    assert r_listen_post.headers.get("X-Sharecut-Error-Code") == "live_approval_unavailable"

    # Unknown extra field on GuestLiveApprovalRequest is rejected (422).
    r_extra = client.post(
        f"/api/review/{commenter['token']}/approval",
        json={"reviewer_name": "Sam", "approved_edit_head_id": "forged"},
    )
    assert r_extra.status_code == 422

    # Commenter approves cleanly -> host sees approved -> host clears -> none.
    r_ok = client.post(
        f"/api/review/{commenter['token']}/approval",
        json={"reviewer_name": "Sam"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["status"] == "approved"
    assert r_ok.json()["reviewer_label"] == "Sam"

    r_host = client.get("/api/review-approvals", params={"path": str(ws.path)})
    assert r_host.status_code == 200
    assert r_host.json()["status"] == "approved"
    assert r_host.json()["approved_count"] == 1

    r_clear = client.delete(
        "/api/review-approvals",
        params={"path": str(ws.path), "share_id": commenter["id"]},
    )
    assert r_clear.status_code == 200
    assert r_clear.json()["status"] == "none"
    assert r_clear.json()["cleared"] == 1


def test_live_approval_host_mcp_guest_mcp_and_cli_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_SHARE_REGISTRY", str(tmp_path / "share_registry.sqlite"))
    ws = _make_workspace(tmp_path)
    viewer = _mint_share(ws, role="viewer", follow_latest=True, with_mcp=True)
    commenter = _mint_share(ws, role="commenter", follow_latest=True, with_mcp=True)

    # Guest MCP allowlist checks: viewer can read, cannot write; commenter can read & write.
    v_caps = viewer["capabilities"]
    c_caps = commenter["capabilities"]
    assert tool_allowed(v_caps, "guest_get_review_approval", profile="review")
    assert not tool_allowed(v_caps, "guest_approve_review", profile="review")
    assert not tool_allowed(v_caps, "guest_clear_review_approval", profile="review")
    assert tool_allowed(c_caps, "guest_get_review_approval", profile="review")
    assert tool_allowed(c_caps, "guest_approve_review", profile="review")
    assert tool_allowed(c_caps, "guest_clear_review_approval", profile="review")
    assert "guest_approve_review" in {d["name"] for d in list_tool_defs(c_caps, profile="review")}

    # Invoke guest MCP tools under RemoteMcpContext.
    set_remote_mcp_context(resolve_remote_mcp_context(commenter["token"], query_profile="review"))
    try:
        res_get = call_tool("guest_get_review_approval", {})
        assert res_get["status"] == "none"
        res_app = call_tool("guest_approve_review", {"reviewer_name": "Agent Review"})
        assert res_app["status"] == "approved"
        assert res_app["reviewer_label"] == "Agent Review"
    finally:
        clear_remote_mcp_context()

    # Host MCP reads the live approval.
    host_mcp = json.loads(review_approval_status_tool(str(ws.path)))
    assert host_mcp["status"] == "approved"
    assert host_mcp["approved_count"] == 1

    # CLI status & clear parity.
    runner = CliRunner()
    cli_status = runner.invoke(
        cli_app,
        ["review", "approval", "status", "--project", str(ws.path)],
    )
    assert cli_status.exit_code == 0, cli_status.output
    assert json.loads(cli_status.output)["status"] == "approved"

    cli_clear = runner.invoke(
        cli_app,
        ["review", "approval", "clear", "--project", str(ws.path)],
    )
    assert cli_clear.exit_code == 0, cli_clear.output
    assert json.loads(cli_clear.output)["status"] == "none"

    # Host MCP clear returns cleared=0 when already empty.
    host_cleared = json.loads(clear_review_approval_tool(str(ws.path)))
    assert host_cleared["status"] == "none"
    assert host_cleared["cleared"] == 0


def test_live_approval_fail_closed_filtering_quiescence_and_cross_process_watcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.collaboration import live_approval as la_mod
    from podcast_mcp.services.collaboration.review_shares import create_listen_share
    from podcast_mcp.services.document.cross_process_sync import CrossProcessWatcher
    from podcast_mcp.services.session_sync import drain_cached_stores_under
    from podcast_mcp.util.coded_error import HostSetupError

    monkeypatch.setenv("PODCAST_SHARE_REGISTRY", str(tmp_path / "share_registry.sqlite"))
    ws = _make_workspace(tmp_path)
    commenter = _mint_share(ws, role="commenter", follow_latest=True)
    real_listen = create_listen_share(
        ws.project, review_version_id="v1", capabilities=["play", "view"]
    )

    # Real Deliver Listen link fails closed at service layer with live_approval_unavailable (not pinned).
    with pytest.raises(CodedPermissionError) as exc_dl:
        LiveApprovalService.guest_status(real_listen["token"])
    assert exc_dl.value.code == "live_approval_unavailable"

    LiveApprovalService.guest_approve(commenter["token"], reviewer_name="Sam")
    assert LiveApprovalService.host_status(ws)["status"] == "approved"

    # Fail closed when registry access raises HostSetupError (e.g. registry_not_private).
    def _boom(_project: EpisodeProject) -> list[dict[str, Any]]:
        raise HostSetupError("registry permissions unsafe", code="registry_not_private")

    with monkeypatch.context() as m:
        m.setattr(la_mod, "list_usable_shares", _boom)
        with pytest.raises(HostSetupError) as exc_setup:
            LiveApprovalService.host_status(ws)
        assert exc_setup.value.code == "registry_not_private"

    # Tokenless sidecar rows (e.g. copied workspace without active registry token) are excluded.
    with monkeypatch.context() as m:
        m.setattr(
            la_mod,
            "list_usable_shares",
            lambda _p: [
                {
                    "id": commenter["id"],
                    "follow_latest": True,
                    "deliver_listen": False,
                    "revoked": False,
                }
            ],
        )
        assert LiveApprovalService.host_status(ws)["status"] == "none"

    # CrossProcessWatcher publishes ReviewApprovalChanged on restorable revoke, restore, and external clear.
    loop = asyncio.new_event_loop()
    hub = get_hub()
    session_key = str(ws.project.workspace_path().resolve())
    queue = hub.subscribe(session_key, loop)
    watcher = CrossProcessWatcher(ws, interval=60.0)
    try:
        watcher._approval_fp = watcher._read_approval_fingerprint()
        # Restorable Stop sharing hides approval immediately and ticks ReviewApprovalChanged.
        ShareService(ws).revoke(commenter["token"], restorable_for=60.0)
        assert LiveApprovalService.host_status(ws)["status"] == "none"
        watcher.tick()
        # Restoring brings approval back and ticks ReviewApprovalChanged.
        ShareService(ws).restore(commenter["token"])
        assert LiveApprovalService.host_status(ws)["status"] == "approved"
        watcher.tick()
        # Direct SQLite clear (simulating out-of-process CLI/MCP) also ticks ReviewApprovalChanged.
        store = la_mod._store_for(ws.project, create=False)
        assert store is not None
        store.revoke(share_id=None, revoked_at="2026-12-17T10:00:00+00:00")
        watcher.tick()

        loop.run_until_complete(asyncio.sleep(0))
        events: list[dict[str, Any]] = []
        while not queue.empty():
            events.append(queue.get_nowait())
        approval_events = [e for e in events if e.get("type") == "ReviewApprovalChanged"]
        assert len(approval_events) == 3
    finally:
        watcher.close_stores()
        hub.unsubscribe(session_key, queue)
        loop.close()

    # Workspace quiescence drain closes cached ReviewApprovalStore cleanly without recreating it.
    import sqlite3
    import time

    held_store = la_mod._store_for(ws.project, create=False)
    assert held_store is not None
    drain_cached_stores_under(ws.project.workspace_path(), deadline=time.monotonic() + 5.0)
    with pytest.raises(sqlite3.ProgrammingError):
        held_store.list_active()
