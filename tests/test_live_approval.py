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
    MediaAsset,
    ReviewMixVersion,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.project.io import open_project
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
            proj.timeline.tracks.append(
                Track(
                    id="host",
                    label="Host",
                    role=TrackRole.DIALOGUE,
                    media=MediaAsset(path="raw/host.wav", duration_sec=60.0),
                )
            )
            proj.timeline.clips.append(
                Clip(
                    id="c1",
                    track_id="host",
                    source_id="src-1",
                    source_start=0.0,
                    source_end=60.0,
                    timeline_start=0.0,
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

    # Minting shares logs delegated-sharing Activity in sync.db; remove it first so
    # this check still proves read-only approval queries do not recreate sync.db.
    from podcast_mcp.services.session_sync.store_cache import drop_cached_stores_under

    sync_db = ws.project.workspace_path() / "artifacts" / "session" / "sync.db"
    drop_cached_stores_under(ws.project.workspace_path())
    for suffix in ("", "-wal", "-shm"):
        Path(f"{sync_db}{suffix}").unlink(missing_ok=True)
    # Viewer can read (can_approve=False) without creating sync.db, and cannot approve or clear.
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

    # Pinned link supports ReviewMixVersion approval independently of live edits.
    v_pin_before = LiveApprovalService.guest_status(pinned["token"])
    assert v_pin_before["status"] == "none"
    assert v_pin_before["can_approve"] is True
    assert v_pin_before["pinned"] is True
    assert v_pin_before["version_id"] == "v1"
    assert v_pin_before["version_label"] == "Cut 1"
    p_approved = LiveApprovalService.guest_approve(pinned["token"], reviewer_name="Pinned Guest")
    assert p_approved["status"] == "approved"
    assert p_approved["pinned"] is True
    assert p_approved["version_id"] == "v1"
    assert p_approved["version_label"] == "Cut 1"
    LiveApprovalService.guest_clear(pinned["token"])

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
        loop.call_soon(loop.stop)
        loop.run_forever()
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

    # Pinned link returns 200 and approves its ReviewMixVersion cleanly while live edits leave it approved.
    r_pin = client.get(f"/api/review/{pinned['token']}/approval")
    assert r_pin.status_code == 200
    assert r_pin.json()["pinned"] is True
    assert r_pin.json()["version_id"] == "v1"
    assert r_pin.json()["version_label"] == "Cut 1"
    r_pin_post = client.post(
        f"/api/review/{pinned['token']}/approval",
        json={"reviewer_name": "Pinned Reviewer"},
    )
    assert r_pin_post.status_code == 200
    assert r_pin_post.json()["status"] == "approved"
    assert r_pin_post.json()["pinned"] is True

    # Host edit to live draft does not invalidate the pinned v1 approval.
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate(
            "before fader",
            "after fader",
            lambda p: setattr(p.timeline.tracks[0], "fader_db", -2.0),
        )
    assert client.get(f"/api/review/{pinned['token']}/approval").json()["status"] == "approved"
    r_host_pin = client.get("/api/review-approvals", params={"path": str(ws.path)}).json()
    assert r_host_pin["status"] == "approved"
    assert r_host_pin["approvals"][0]["pinned"] is True
    assert r_host_pin["approvals"][0]["version_label"] == "Cut 1"
    client.delete(
        "/api/review-approvals",
        params={"path": str(ws.path), "share_id": pinned["id"]},
    )
    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ws).undo()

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

        loop.call_soon(loop.stop)
        loop.run_forever()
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


def test_live_approval_audio_basis_copy_move_touch_and_changed_bands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import shutil
    import wave

    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.engines.clips_ops import (
        clips_for_track,
        remove_timeline_range_from_clips,
        set_track_clips,
    )

    defaults = load_defaults()

    monkeypatch.setenv("PODCAST_SHARE_REGISTRY", str(tmp_path / "share_registry.sqlite"))
    ws_dir = tmp_path / "orig_ep"
    (ws_dir / "raw").mkdir(parents=True)
    for wav_name in ("host.wav", "guest.wav"):
        with wave.open(str(ws_dir / "raw" / wav_name), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(8000)
            out.writeframes(bytes(range(256)) * (8000 * 2 * 12 // 256))

    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(ws_dir, name="Basis Ep")

        def _seed(proj: EpisodeProject) -> None:
            proj.sources = [
                SourceRecording(id="src-h", path="raw/host.wav", duration_sec=12.0),
                SourceRecording(id="src-g", path="raw/guest.wav", duration_sec=12.0),
            ]
            proj.timeline.tracks = [
                Track(
                    id="host",
                    label="Host",
                    role=TrackRole.DIALOGUE,
                    media=MediaAsset(path="raw/host.wav", duration_sec=12.0),
                ),
                Track(
                    id="guest",
                    label="Guest",
                    role=TrackRole.DIALOGUE,
                    media=MediaAsset(path="raw/guest.wav", duration_sec=12.0),
                ),
            ]
            proj.timeline.clips = [
                Clip(
                    id="ch1",
                    track_id="host",
                    source_id="src-h",
                    source_start=0.0,
                    source_end=12.0,
                    timeline_start=0.0,
                ),
                Clip(
                    id="cg1",
                    track_id="guest",
                    source_id="src-g",
                    source_start=0.0,
                    source_end=12.0,
                    timeline_start=0.0,
                ),
            ]
            proj.timeline.duration_sec = 12.0
            proj.review.versions.append(
                ReviewMixVersion(
                    id="v1",
                    label="Cut 1",
                    created_at="2026-12-17T00:00:00Z",
                    audio_relpath="artifacts/review/v1/mix.wav",
                )
            )
            proj.review.active_version_id = "v1"

        ws.mutate("seed", "seed", _seed)

    share = _mint_share(ws, role="commenter", follow_latest=True, with_mcp=True)
    token = share["token"]
    app_approved = LiveApprovalService.guest_approve(token, reviewer_name="Sam")
    assert app_approved["changed_bands"] == []

    # Copy, touch mtimes, and move workspace -> content-stable audio_basis keeps approval!
    copied_dir = tmp_path / "relocated" / "copied_ep"
    shutil.copytree(ws_dir, copied_dir, copy_function=shutil.copy2)
    for item in copied_dir.rglob("*.wav"):
        os.utime(item, (1_800_000_000, 1_800_000_000))
    _, copied_proj = open_project(copied_dir / "episode.sharecut")
    copied_proj.meta.workspace_dir = str(copied_dir.resolve())
    assert LiveApprovalService.audio_digest(copied_proj) == LiveApprovalService.audio_digest(
        ws.project
    )

    # Ripple cut [2.0, 4.0) on Host + fader change on Guest -> source-term changed_bands cleanly scoped.
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate(
            "before cut host",
            "after cut host",
            lambda p: set_track_clips(
                p,
                "host",
                remove_timeline_range_from_clips(
                    clips_for_track(p, "host"), 2.0, 4.0, defaults=defaults
                ),
            ),
        )
        ws.mutate(
            "before guest fader",
            "after guest fader",
            lambda p: setattr(p.timeline.tracks[1], "fader_db", -2.5),
        )

    guest_changed = LiveApprovalService.guest_status(token)
    assert guest_changed["status"] == "changed_since_approved"
    summaries = [b["summary"] for b in guest_changed["changed_bands"]]
    assert "Host · raw/host.wav 0:02-0:04" in summaries
    assert "Guest: level/FX changed" in summaries
    assert all(str(tmp_path) not in s for s in summaries)

    host_changed = LiveApprovalService.host_status(ws)
    assert [b["summary"] for b in host_changed["changed_bands"]] == summaries
    assert host_changed["approvals"][0]["changed_bands"] == guest_changed["changed_bands"]

    # HTTP, host MCP, guest MCP, and CLI parity for changed_bands.
    client = TestClient(create_app())
    r_guest = client.get(f"/api/review/{token}/approval").json()
    assert [b["summary"] for b in r_guest["changed_bands"]] == summaries
    r_host = client.get("/api/review-approvals", params={"path": str(ws.path)}).json()
    assert [b["summary"] for b in r_host["changed_bands"]] == summaries

    set_remote_mcp_context(resolve_remote_mcp_context(token, query_profile="review"))
    try:
        mcp_guest = call_tool("guest_get_review_approval", {})
        assert [b["summary"] for b in mcp_guest["changed_bands"]] == summaries
    finally:
        clear_remote_mcp_context()

    mcp_host = json.loads(review_approval_status_tool(str(ws.path)))
    assert [b["summary"] for b in mcp_host["changed_bands"]] == summaries

    cli_out = CliRunner().invoke(
        cli_app, ["review", "approval", "status", "--project", str(ws.path)]
    )
    assert cli_out.exit_code == 0, cli_out.output
    assert [b["summary"] for b in json.loads(cli_out.output)["changed_bands"]] == summaries

    # Undo both edits restores approved and clears changed_bands.
    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ws).undo()
        HistoryService(ws).undo()
    restored = LiveApprovalService.guest_status(token)
    assert restored["status"] == "approved"
    assert restored["changed_bands"] == []


def test_live_approval_pinned_viewer_isolation_and_missing_version_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_SHARE_REGISTRY", str(tmp_path / "share_registry.sqlite"))
    ws = _make_workspace(tmp_path)
    pinned_commenter = _mint_share(ws, role="commenter", follow_latest=False)
    pinned_viewer = _mint_share(ws, role="viewer", follow_latest=False)
    live_viewer = _mint_share(ws, role="viewer", follow_latest=True)

    # Pinned commenter approves v1 -> pinned viewer sees approved, live viewer stays none.
    LiveApprovalService.guest_approve(pinned_commenter["token"], reviewer_name="Alex")
    pv_status = LiveApprovalService.guest_status(pinned_viewer["token"])
    assert pv_status["status"] == "approved"
    assert pv_status["can_approve"] is False
    assert pv_status["pinned"] is True
    assert pv_status["version_id"] == "v1"
    assert pv_status["version_label"] == "Cut 1"
    assert LiveApprovalService.guest_status(live_viewer["token"])["status"] == "none"

    # Pinned link whose version was pruned fails closed with 409 frozen_review_view_unavailable.
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("prune v1", "prune v1", lambda p: p.review.versions.clear())
    with pytest.raises(CodedValueError) as exc_missing:
        LiveApprovalService.guest_status(pinned_commenter["token"])
    assert exc_missing.value.code == "frozen_review_view_unavailable"


def test_live_approval_store_additive_migration_preserves_readonly_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    from podcast_mcp.services.collaboration import live_approval as la_mod
    from podcast_mcp.services.session_sync import sync_db_path

    monkeypatch.setenv("PODCAST_SHARE_REGISTRY", str(tmp_path / "share_registry.sqlite"))
    ws = _make_workspace(tmp_path)
    commenter = _mint_share(ws, role="commenter", follow_latest=True)

    # Seed legacy schema without approved_basis_json column.
    db_path = sync_db_path(ws.project)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE review_approvals (
          share_id TEXT PRIMARY KEY,
          reviewer_label TEXT NOT NULL,
          reviewer_role TEXT NOT NULL,
          approved_edit_head_id TEXT NOT NULL,
          approved_audio_digest TEXT NOT NULL,
          approved_at TEXT NOT NULL,
          revoked_at TEXT
        )
        """
    )
    conn.execute(
        """
        INSERT INTO review_approvals (
          share_id, reviewer_label, reviewer_role,
          approved_edit_head_id, approved_audio_digest, approved_at, revoked_at
        ) VALUES (?, 'Legacy Reviewer', 'commenter', 'h0', 'old-digest', '2026-12-17T00:00:00Z', NULL)
        """,
        (commenter["id"],),
    )
    conn.commit()
    conn.close()

    # create=False read never modifies schema and gracefully degrades changed_bands to [].
    host_read = LiveApprovalService.host_status(ws)
    assert host_read["status"] == "changed_since_approved"
    assert host_read["changed_bands"] == []
    assert (
        LiveApprovalService.guest_status(commenter["token"])["status"] == "changed_since_approved"
    )
    conn_check = sqlite3.connect(str(db_path))
    cols_before = {
        r[1] for r in conn_check.execute("PRAGMA table_info(review_approvals)").fetchall()
    }
    conn_check.close()
    assert "approved_basis_json" not in cols_before

    # Subsequent in-process write upgrades the cached read store seamlessly without draining.
    la_mod.LiveApprovalService.guest_approve(commenter["token"], reviewer_name="Sam")
    # Re-verify upsert when cached store already has column and get(missing) -> None.
    upgraded_store = la_mod.open_approval_store(ws.project, create=False)
    assert upgraded_store is not None
    assert upgraded_store.get("missing-share") is None
    conn_after = sqlite3.connect(str(db_path))
    cols_after = {
        r[1] for r in conn_after.execute("PRAGMA table_info(review_approvals)").fetchall()
    }
    conn_after.close()
    assert "approved_basis_json" in cols_after


def test_live_approval_edge_branches_dedupe_pinned_viewer_filter_and_cli_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    from podcast_mcp.services.collaboration import live_approval as la_mod
    from podcast_mcp.services.collaboration import live_approval_store as store_mod
    from podcast_mcp.services.session_sync import sync_db_path

    monkeypatch.setenv("PODCAST_SHARE_REGISTRY", str(tmp_path / "share_registry.sqlite"))
    ws = _make_workspace(tmp_path)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate(
            "add v2",
            "add v2",
            lambda p: p.review.versions.append(
                ReviewMixVersion(
                    id="v2",
                    label="Cut 2",
                    created_at="2026-12-17T01:00:00Z",
                    audio_relpath="artifacts/review/v2/mix.wav",
                )
            ),
        )

    c1 = _mint_share(ws, role="commenter", follow_latest=True)
    c2 = _mint_share(ws, role="editor", follow_latest=True)
    revoked = _mint_share(ws, role="commenter", follow_latest=True)
    pinned_v2 = ShareService(ws).create(
        review_version_id="v2",
        capabilities=capabilities_for_role("commenter"),
        follow_latest=False,
    )
    pinned_v1_viewer = _mint_share(ws, role="viewer", follow_latest=False)
    pinned_v2_viewer = ShareService(ws).create(
        review_version_id="v2",
        capabilities=capabilities_for_role("viewer"),
        follow_latest=False,
    )

    LiveApprovalService.guest_approve(c1["token"], reviewer_name="Pat")
    LiveApprovalService.guest_approve(c2["token"], reviewer_name="Lee")
    LiveApprovalService.guest_approve(revoked["token"], reviewer_name="Revoked")
    ShareService(ws).revoke(revoked["token"])
    LiveApprovalService.guest_approve(pinned_v2["token"], reviewer_name="PinnedV2")

    # Pinned v1 viewer must NOT inherit live or pinned-v2 approvals, whereas pinned-v2 viewer sees it.
    assert LiveApprovalService.guest_status(pinned_v1_viewer["token"])["status"] == "none"
    assert LiveApprovalService.guest_status(pinned_v2_viewer["token"])["status"] == "approved"

    # Trigger change on Host -> host_status dedupes identical Host band across c1 & c2.
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate(
            "mute host",
            "mute host",
            lambda p: setattr(p.timeline.tracks[0], "muted", True),
        )
    host_changed = LiveApprovalService.host_status(ws)
    assert len(host_changed["changed_bands"]) == 1
    assert host_changed["changed_bands"][0]["summary"] == "Host: level/FX changed"

    # Corrupt approved_basis_json gracefully degrades without crashing; pruning v2 shows pinned unavailable on host.
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("prune versions", "prune versions", lambda p: p.review.versions.clear())
    assert la_mod._parse_basis_json("{bad-json") is None
    assert la_mod._parse_basis_json("[1,2]") is None
    host_pruned = LiveApprovalService.host_status(ws)
    assert any(
        b["summary"] == "Published version is unavailable" for b in host_pruned["changed_bands"]
    )

    # CLI error exit branch coverage (status and clear handle CodedError -> exit 1).
    runner = CliRunner()
    assert (
        runner.invoke(
            cli_app,
            ["review", "approval", "clear", "--project", str(ws.path), "--share-id", "missing-id"],
        ).exit_code
        == 0
    )
    monkeypatch.setattr(
        LiveApprovalService,
        "host_status",
        staticmethod(lambda *_a, **_kw: (_ for _ in ()).throw(CodedValueError("boom", code="bad"))),
    )
    monkeypatch.setattr(
        LiveApprovalService,
        "host_clear",
        staticmethod(lambda *_a, **_kw: (_ for _ in ()).throw(CodedValueError("boom", code="bad"))),
    )
    assert (
        runner.invoke(
            cli_app, ["review", "approval", "status", "--project", str(ws.path)]
        ).exit_code
        == 1
    )
    assert (
        runner.invoke(cli_app, ["review", "approval", "clear", "--project", str(ws.path)]).exit_code
        == 1
    )

    # HTTP DELETE route + UnknownShareError + sync_fingerprint coverage.
    import time

    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.services.session_sync import drain_cached_stores_under

    client = TestClient(create_app())
    assert client.delete(f"/api/review/{c1['token']}/approval").status_code == 200
    with pytest.raises(la_mod.UnknownShareError):
        la_mod.LiveApprovalService.guest_status("unknown-token-xyz")

    ws_empty = _make_workspace(tmp_path / "empty_sync")
    assert la_mod.LiveApprovalService.sync_fingerprint(ws_empty.project) is None
    assert (
        la_mod._changed_bands_for_live_row(
            store_mod.StoredApprovalRow("s", "L", "commenter", "h", "d", "t", None, None),
            ws_empty.project,
            defaults=load_defaults(),
            current_digest="d",
        )
        == []
    )

    # Corrupt existing sync.db raises OperationalError even when create=False (fails closed when file exists);
    # absent sync.db returns None cleanly.
    db_path = sync_db_path(ws.project)
    drain_cached_stores_under(ws.project.workspace_path(), deadline=time.monotonic() + 5.0)
    monkeypatch.setattr(
        store_mod,
        "cached_store",
        lambda *_a, **_kw: (_ for _ in ()).throw(sqlite3.OperationalError("boom")),
    )
    assert db_path.is_file()
    with pytest.raises(sqlite3.OperationalError):
        store_mod.open_approval_store(ws.project, create=False)
    assert store_mod.open_approval_store(ws_empty.project, create=False) is None


def test_review_project_bootstrap_embeds_live_approval_without_breaking_deliver_listen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from podcast_mcp.services.collaboration import share_project_view
    from podcast_mcp.services.collaboration.review_shares import create_listen_share
    from podcast_mcp.services.collaboration.review_versions import (
        TIMELINE_SNAPSHOT_FORMAT,
        TIMELINE_SNAPSHOT_NAME,
        review_artifacts_dir,
    )

    monkeypatch.setenv("PODCAST_SHARE_REGISTRY", str(tmp_path / "share_registry.sqlite"))
    ws = _make_workspace(tmp_path)
    snap_dir = review_artifacts_dir(ws.project) / "v1"
    snap_dir.mkdir(parents=True, exist_ok=True)
    (snap_dir / TIMELINE_SNAPSHOT_NAME).write_text(
        json.dumps({"format": TIMELINE_SNAPSHOT_FORMAT, "view": {"timeline_duration_sec": 60.0}})
    )
    commenter = _mint_share(ws, role="commenter", follow_latest=True)
    viewer = _mint_share(ws, role="viewer", follow_latest=True)
    listen = create_listen_share(ws.project, review_version_id="v1", capabilities=["play", "view"])

    client = TestClient(create_app())

    commenter_res = client.get(f"/api/review/{commenter['token']}/project")
    assert commenter_res.status_code == 200
    assert commenter_res.json()["live_approval"] == LiveApprovalService.guest_status(
        commenter["token"]
    )

    LiveApprovalService.guest_approve(commenter["token"], reviewer_name="Pat")
    viewer_res = client.get(f"/api/review/{viewer['token']}/project")
    assert viewer_res.status_code == 200
    assert viewer_res.json()["live_approval"] == LiveApprovalService.guest_status(viewer["token"])
    assert viewer_res.json()["live_approval"]["status"] == "approved"

    # Deliver Listen links omit live_approval cleanly.
    listen_res = client.get(f"/api/review/{listen['token']}/project")
    assert listen_res.status_code == 200
    assert listen_res.json()["live_approval"] is None
    assert "live_approval" not in share_project_view(listen["token"])

    # Unavailable pinned version degrades guest_status_for_view -> None instead of breaking /project.
    pinned_missing_ver = ShareService(ws).create(
        review_version_id="v1",
        capabilities=capabilities_for_role("commenter"),
        follow_latest=False,
    )
    assert (
        LiveApprovalService.guest_status_for_view(
            {
                "id": pinned_missing_ver["id"],
                "capabilities": capabilities_for_role("commenter"),
                "follow_latest": True,
            },
            ws,
        )
        is not None
    )
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("clear versions", "clear versions", lambda p: p.review.versions.clear())
    assert (
        LiveApprovalService.guest_status_for_view(
            {
                "id": pinned_missing_ver["id"],
                "review_version_id": "missing",
                "capabilities": capabilities_for_role("commenter"),
                "follow_latest": False,
            },
            ws,
        )
        is None
    )
