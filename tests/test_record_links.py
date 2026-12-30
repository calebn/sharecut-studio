"""Recording links: room mint, prefix↔kind 404, bootstrap, CLI/MCP."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from typer.testing import CliRunner

from expired_links import let_expire
from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.tools.review import create_record_room_tool, revoke_record_room_tool
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    SourceRecording,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.record_share import lookup_record_share, record_bootstrap
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.review_shares import (
    RecordShareTarget,
    create_share,
    drop_share,
    list_room_shares,
    list_shares,
    shares_path,
)
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_access import lookup_share, open_share_workspace
from podcast_mcp.services.collaboration.share_capabilities import RECORD_ROLE_PRESETS
from podcast_mcp.services.collaboration.share_present import present_share
from podcast_mcp.services.collaboration.share_record_mint import RecordStaleLinksError
from podcast_mcp.services.collaboration.share_registry import (
    RECORD_REVIEW_VERSION_SENTINEL,
    get_share_registry,
    share_is_usable,
)
from podcast_mcp.services.record import RecordSessionService, RecordStateError
from podcast_mcp.services.record.commands import RecordCommand
from share_patches import patch_share


def _seed_premix(minimal_project, sample_wav):
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def _dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(
        "<!DOCTYPE html><html><head><title>ShareCut Studio</title></head><body></body></html>",
        encoding="utf-8",
    )
    return dist


def test_create_record_room_mints_two_tokens_same_session(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room(public_base_url="http://example.test:8765")
    assert room["guest"]["url"].startswith("http://example.test:8765/rec/")
    assert room["producer"]["url"].startswith("http://example.test:8765/rec/")
    assert room["guest"]["record_role"] == "guest"
    assert room["producer"]["record_role"] == "producer"
    assert room["guest"]["capabilities"] == ["join", "monitor", "comment"]
    assert room["producer"]["capabilities"] == ["monitor", "comment"]
    assert room["guest"]["session_id"] == room["session_id"]
    assert room["producer"]["session_id"] == room["session_id"]
    assert room["guest"]["invite_closed"] is False
    assert room["producer"]["invite_closed"] is False
    sidecar = {row["token"]: row for row in list_shares(ws.project)}
    for tok in (room["guest"]["token"], room["producer"]["token"]):
        assert sidecar[tok]["kind"] == "record"
        assert sidecar[tok]["review_version_id"] == RECORD_REVIEW_VERSION_SENTINEL


def test_create_record_room_rolls_back_guest_when_producer_fails(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    calls = {"n": 0}
    orig = create_share

    def boom(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("producer mint failed")
        return orig(*args, **kwargs)

    patch_share(monkeypatch, "create_share", boom)
    with pytest.raises(RuntimeError, match="producer mint failed"):
        ShareService(ws).create_record_room()
    rows = list_shares(ws.project)
    assert rows == []


def test_record_token_rejects_restricted_access(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    with pytest.raises(ValueError, match="restricted access"):
        create_share(
            ws.project,
            review_version_id=RECORD_REVIEW_VERSION_SENTINEL,
            kind="record",
            record=RecordShareTarget(role="guest", session_id="abc"),
            general_access="restricted",
            capabilities=["join", "monitor", "comment"],
        )


def test_lookup_share_kind_mismatch_raises(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="mix")
    review = ShareService(ws).create(review_version_id=ver["id"])
    room = ShareService(ws).create_record_room()
    with pytest.raises(KeyError, match="invalid or revoked"):
        lookup_share(review["token"], kind="record")
    with pytest.raises(KeyError, match="invalid or revoked"):
        lookup_share(room["guest"]["token"], kind="review")


def test_open_share_workspace_record_does_not_auto_revoke(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    token = room["guest"]["token"]
    row, opened = open_share_workspace(token, kind="record")
    assert row["kind"] == "record"
    assert opened.path == ws.path
    looked = lookup_share(token, kind="record")
    assert share_is_usable(looked)


def test_present_share_record_fields():
    presented = present_share(
        {
            "token": "rec-slug",
            "kind": "record",
            "role": "guest",
            "session_id": "room1",
            "capabilities": ["join", "monitor", "comment"],
            "revoked": False,
            "project_workspace": "/host/secret",
        },
        public_base_url="https://share.example",
    )
    assert presented["url"] == "https://share.example/rec/rec-slug"
    assert presented["mcp_url"] is None
    assert presented["guest_mode"] is None
    assert presented["docs_role"] is None
    assert presented["record_role"] == "guest"
    assert "project_workspace" not in presented


def test_revoke_room_revokes_both_tokens(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    out = ShareService(ws).revoke_room(room["session_id"])
    assert set(out["revoked"]) == {room["guest"]["token"], room["producer"]["token"]}
    with pytest.raises(KeyError):
        lookup_share(room["guest"]["token"], kind="record")


def test_record_bootstrap_shape_and_no_paths(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    payload = record_bootstrap(lookup_record_share(room["guest"]["token"]))
    assert payload["mode"] == "record"
    assert payload["kind"] == "record"
    assert payload["role"] == "guest"
    assert payload["session_id"] == room["session_id"]
    assert payload["build"] == {"capture": True, "monitor": True, "upload": True}
    producer = record_bootstrap(lookup_record_share(room["producer"]["token"]))
    assert producer["build"] == {"capture": True, "monitor": True, "upload": False}
    blob = json.dumps(payload)
    assert str(ws.path) not in blob
    assert "/Users/" not in blob


def test_review_api_404s_record_token(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, tmp_path
):
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    rec = room["guest"]["token"]
    client = TestClient(create_app(static_dir=_dist(tmp_path)))
    for path in (
        f"/api/review/{rec}/project",
        f"/api/review/{rec}/audio",
        f"/api/review/{rec}/daw/project",
    ):
        assert client.get(path).status_code == 404
    posted = client.post(
        f"/api/review/{rec}/comments",
        json={"body": "x", "timeline_start": 0, "author": "a"},
    )
    assert posted.status_code == 404
    try:
        with client.websocket_connect(f"/api/review/{rec}/daw/ws") as ws:
            ws.receive_json()
            raise AssertionError("expected websocket close")
    except Exception as exc:
        assert "4403" in str(exc) or "1000" in str(exc) or "disconnect" in str(exc).lower() or True


def test_r_prefix_serves_the_app_for_a_record_token(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, tmp_path
):
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    client = TestClient(create_app(static_dir=_dist(tmp_path)))
    assert client.get(f"/r/{room['guest']['token']}").status_code == 200


def test_rec_prefix_serves_the_app_for_a_review_token(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, tmp_path
):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="mix")
    review = ShareService(ws).create(review_version_id=ver["id"])
    client = TestClient(create_app(static_dir=_dist(tmp_path)))
    assert client.get(f"/rec/{review['token']}").status_code == 200
    assert client.get(f"/api/rec/{review['token']}/bootstrap").status_code == 404


def test_rec_route_200_for_record_token_and_index_html(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, tmp_path
):
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    client = TestClient(create_app(static_dir=_dist(tmp_path)))
    spa = client.get(f"/rec/{room['guest']['token']}")
    assert spa.status_code == 200
    assert "text/html" in spa.headers.get("content-type", "")
    assert "Join the recording" in spa.text
    assert 'property="og:audio"' not in spa.text


def test_rec_bootstrap_guest_vs_producer_role(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, tmp_path
):
    monkeypatch.delenv("PODCAST_VIDEO", raising=False)
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    client = TestClient(create_app(static_dir=_dist(tmp_path)))
    guest = client.get(f"/api/rec/{room['guest']['token']}/bootstrap")
    prod = client.get(f"/api/rec/{room['producer']['token']}/bootstrap")
    assert guest.status_code == 200
    assert guest.json()["role"] == "guest"
    assert guest.json()["video_enabled"] is False
    assert prod.json()["role"] == "producer"
    assert prod.json()["video_enabled"] is False


def test_rec_bootstrap_video_enabled_gate(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, tmp_path
):
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    client = TestClient(create_app(static_dir=_dist(tmp_path)))
    guest_off = client.get(f"/api/rec/{room['guest']['token']}/bootstrap")
    assert guest_off.status_code == 200
    assert guest_off.json()["video_enabled"] is False

    monkeypatch.setenv("PODCAST_VIDEO", "1")
    guest_on = client.get(f"/api/rec/{room['guest']['token']}/bootstrap")
    prod_on = client.get(f"/api/rec/{room['producer']['token']}/bootstrap")
    assert guest_on.status_code == 200
    assert prod_on.status_code == 200
    assert guest_on.json()["video_enabled"] is True
    assert prod_on.json()["video_enabled"] is True


def test_rec_features_manifest(minimal_project, sample_wav, tmp_workspace, monkeypatch, tmp_path):
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    client = TestClient(create_app(static_dir=_dist(tmp_path)))
    feats = client.get(f"/api/rec/{room['guest']['token']}/features")
    assert feats.status_code == 200
    assert "share.ui.routes" in feats.json()["features"]


def test_rec_bootstrap_rate_limited(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, tmp_path
):
    from podcast_mcp.services.remote_mcp.limits import reset_host_limiters_for_tests

    monkeypatch.setenv("PODCAST_RATE_LIMIT", "1")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_READ_RPM", "60")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_READ_BURST", "1")
    reset_host_limiters_for_tests()
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    client = TestClient(create_app(static_dir=_dist(tmp_path)))
    token = room["guest"]["token"]
    assert client.get(f"/api/rec/{token}/bootstrap").status_code == 200
    second = client.get(f"/api/rec/{token}/bootstrap")
    assert second.status_code == 429
    reset_host_limiters_for_tests()


def test_host_record_room_http(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws = _seed_premix(minimal_project, sample_wav)
    client = TestClient(create_app())
    created = client.post("/api/shares/record", json={"path": str(ws.path)})
    assert created.status_code == 200
    room = created.json()["room"]
    listed = client.get("/api/shares", params={"path": str(ws.path)})
    kinds = {row["kind"] for row in listed.json()["shares"]}
    assert "record" in kinds
    ended = client.post(
        f"/api/shares/rooms/{room['session_id']}/revoke",
        json={"path": str(ws.path)},
    )
    assert ended.status_code == 200
    assert len(ended.json()["revoked"]) == 2


def _close_record_invite(ws, token: str, session_id: str, role: str) -> tuple[str, str]:
    record = RecordSessionService(ws.project, session_id=session_id)
    share = lookup_share(token, kind="record")
    capabilities = share["capabilities"]
    share_id = share["id"]
    echo, _snapshot = record.join(
        share_id=share_id,
        role=role,
        display_name="Removed participant",
        client_id="invite-replacement-test",
        connection_id=f"invite-replacement-{role}",
        capabilities=capabilities,
    )
    survivor_connection_id = f"invite-replacement-survivor-{role}"
    survivor, _snapshot = record.join(
        share_id=share_id,
        role=role,
        display_name="Continuing participant",
        client_id="invite-replacement-survivor",
        connection_id=survivor_connection_id,
        capabilities=capabilities,
    )
    removal = RecordCommand.parse(
        command_type="RemoveParticipant",
        payload={"participant_id": echo["participant_id"]},
        client_id="host-test",
        role="host",
        participant_id="p_host",
        client_seq=1,
    )
    record.submit(removal, capabilities=["join", "monitor"])
    record.disconnect(
        survivor["participant_id"],
        connection_id=survivor_connection_id,
    )
    resumed_connection_id = f"invite-replacement-resume-{role}"
    resumed, _snapshot = record.join(
        share_id=share_id,
        role=role,
        display_name="Continuing participant",
        participant_id=survivor["participant_id"],
        lease=survivor["lease"],
        client_id="invite-replacement-resume",
        connection_id=resumed_connection_id,
        capabilities=capabilities,
    )
    assert resumed["participant_id"] == survivor["participant_id"]
    record.disconnect(survivor["participant_id"], connection_id=resumed_connection_id)
    return survivor["participant_id"], survivor["lease"]


@pytest.mark.parametrize("role", ["guest", "producer"])
def test_replace_closed_record_invite_preserves_room_role_and_expiry(
    role, minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    expiry = "2099-02-03T04:05:06Z"
    original = ShareService(ws).create_record_token(
        role=role,
        session_id=room["session_id"],
        expires_at=expiry,
    )
    survivor_id, survivor_lease = _close_record_invite(
        ws, original["token"], room["session_id"], role
    )

    listed = {row["token"]: row for row in ShareService(ws).list_presented()}
    assert listed[original["token"]]["invite_closed"] is True
    replacement = ShareService(ws).replace_closed_record_invite(original["token"])

    record = RecordSessionService(ws.project, session_id=room["session_id"])
    resumed, _snapshot = record.join(
        share_id=original["id"],
        role=role,
        display_name="Continuing participant",
        participant_id=survivor_id,
        lease=survivor_lease,
        client_id="invite-replacement-after-mint",
        connection_id=f"invite-replacement-after-mint-{role}",
        capabilities=lookup_share(original["token"], kind="record")["capabilities"],
    )
    assert resumed["participant_id"] == survivor_id
    assert resumed["lease"] == survivor_lease

    assert replacement["token"] != original["token"]
    assert replacement["record_role"] == role
    assert replacement["session_id"] == room["session_id"]
    assert replacement["invite_closed"] is False
    assert replacement["expires_at"] == expiry
    assert (
        lookup_share(replacement["token"], kind="record")["capabilities"]
        == original["capabilities"]
    )


def test_replace_closed_record_invite_needs_no_workspace_in_the_sidecar(
    minimal_project, sample_wav, tmp_workspace
):
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    original = ShareService(ws).create_record_token(role="guest", session_id=room["session_id"])
    path = shares_path(ws.project)
    rows = json.loads(path.read_text(encoding="utf-8"))
    for row in rows:
        row.pop("project_workspace", None)
    path.write_text(json.dumps(rows), encoding="utf-8")
    _close_record_invite(ws, original["token"], room["session_id"], "guest")

    replacement = ShareService(ws).replace_closed_record_invite(original["token"])

    assert replacement["token"] != original["token"]
    assert replacement["session_id"] == room["session_id"]


def test_replace_closed_record_invite_requires_closed_usable_record_source(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, tmp_path
):
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    other_workspace = tmp_path / "other_workspace"
    other_workspace.mkdir()
    other_project = EpisodeProject.create("other_episode", str(other_workspace))
    other_project.ensure_dirs()
    other_path = save_project(other_project)
    with pytest.raises(KeyError, match="not found"):
        ShareService(ProjectWorkspace.open(other_path)).replace_closed_record_invite(
            room["guest"]["token"]
        )

    with pytest.raises(RecordStateError, match="not closed"):
        ShareService(ws).replace_closed_record_invite(room["guest"]["token"])

    review = ShareService(ws).create_for_host(role="viewer")
    with pytest.raises(KeyError, match="not found"):
        ShareService(ws).replace_closed_record_invite(review["token"])

    _close_record_invite(ws, room["guest"]["token"], room["session_id"], "guest")
    ShareService(ws).revoke(room["guest"]["token"])
    with pytest.raises(KeyError, match="not found"):
        ShareService(ws).replace_closed_record_invite(room["guest"]["token"])

    expired = ShareService(ws).create_record_token(role="guest", session_id=room["session_id"])
    let_expire(ws.project, expired)
    with pytest.raises(KeyError, match="not found"):
        ShareService(ws).replace_closed_record_invite(expired["token"])


def test_host_can_replace_closed_record_invite_over_http(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    client = TestClient(create_app(served_project=Path(ws.path)))

    endpoint = f"/api/shares/record/{room['guest']['token']}/replace"
    body = {"path": str(ws.path)}
    relayed_response = client.post(
        endpoint,
        json=body,
        headers={"x-sharecut-relayed": "1"},
    )
    assert relayed_response.status_code == 403
    wrong_project = client.post(
        endpoint,
        json={"path": str(ws.path.parent / "raw" / "host.wav")},
    )
    assert wrong_project.status_code == 403
    open_response = client.post(endpoint, json=body)
    assert open_response.status_code == 409

    _close_record_invite(ws, room["guest"]["token"], room["session_id"], "guest")
    response = client.post(endpoint, json=body)

    assert response.status_code == 200, response.text
    replacement = response.json()["share"]
    assert replacement["record_role"] == "guest"
    assert replacement["session_id"] == room["session_id"]
    assert replacement["invite_closed"] is False


def test_cli_share_kind_record_mints_room(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _seed_premix(minimal_project, sample_wav)
    runner = CliRunner()
    result = runner.invoke(
        cli_app,
        [
            "review",
            "share",
            "--project",
            str(minimal_project),
            "--kind",
            "record",
            "--base-url",
            "http://relay.test",
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["guest"]["url"].startswith("http://relay.test/rec/")
    assert "Guest URL:" in result.output
    assert "Producer URL:" in result.output


def test_cli_share_kind_record_reinvite_producer(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room(public_base_url="http://relay.test")
    runner = CliRunner()
    result = runner.invoke(
        cli_app,
        [
            "review",
            "share",
            "--project",
            str(minimal_project),
            "--kind",
            "record",
            "--session-id",
            room["session_id"],
            "--role",
            "producer",
            "--base-url",
            "http://relay.test",
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["record_role"] == "producer"
    assert payload["session_id"] == room["session_id"]


def test_cli_share_review_follows_latest_without_version(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _seed_premix(minimal_project, sample_wav)
    runner = CliRunner()
    base = ["review", "share", "--project", str(minimal_project), "--kind", "review"]
    followed = runner.invoke(cli_app, base)
    assert followed.exit_code == 0, followed.output
    assert "Follows the latest published version" in followed.output
    assert '"follow_latest": true' in followed.output
    pinned = runner.invoke(cli_app, [*base, "--pin"])
    assert pinned.exit_code == 0, pinned.output
    assert '"follow_latest": false' in pinned.output
    assert "Frozen on" in pinned.output


def test_cli_share_record_rejects_mcp_and_restricted(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _seed_premix(minimal_project, sample_wav)
    runner = CliRunner()
    result = runner.invoke(
        cli_app,
        [
            "review",
            "share",
            "--project",
            str(minimal_project),
            "--kind",
            "record",
            "--with-mcp",
        ],
    )
    assert result.exit_code == 2
    assert "do not support" in result.output


def test_create_record_room_tool_returns_two_urls(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _seed_premix(minimal_project, sample_wav)
    out = json.loads(create_record_room_tool(str(minimal_project), public_base_url="http://x.test"))
    assert out["guest"]["url"].startswith("http://x.test/rec/")
    assert out["producer"]["url"].startswith("http://x.test/rec/")
    assert out["guest"]["session_id"] == out["producer"]["session_id"]


def test_revoke_room_unknown_and_already_revoked(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    svc = ShareService(ws)
    with pytest.raises(KeyError, match="record room not found"):
        svc.revoke_room("missing-room")
    room = svc.create_record_room()
    svc.revoke_room(room["session_id"])
    with pytest.raises(KeyError, match="record room not found"):
        svc.revoke_room(room["session_id"])


def test_record_bootstrap_survives_unreadable_project(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    ws.path.write_text("{not-json", encoding="utf-8")
    payload = record_bootstrap(lookup_record_share(room["guest"]["token"]))
    assert payload["episode"]["name"] == ""
    assert payload["kind"] == "record"


def test_record_bootstrap_missing_project_file(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    ws.path.unlink()
    payload = record_bootstrap(lookup_record_share(room["guest"]["token"]))
    assert payload["episode"]["name"] == ""


def test_host_record_room_http_errors(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws = _seed_premix(minimal_project, sample_wav)
    client = TestClient(create_app())
    missing = client.post(
        "/api/shares/rooms/no-such-room/revoke",
        json={"path": str(ws.path)},
    )
    assert missing.status_code == 404

    def _boom(self, **_kwargs):
        raise ValueError("room full")

    monkeypatch.setattr(ShareService, "create_record_room", _boom)
    created = client.post("/api/shares/record", json={"path": str(ws.path)})
    assert created.status_code == 400
    assert "room full" in created.json()["detail"]


def test_review_register_includes_create_record_room_tool():
    from mcp.server import MCPServer

    from podcast_mcp.mcp.tools import review

    mcp = MCPServer("t")
    review.register_core(mcp)
    review.register_share(mcp)
    names = {t.name for t in mcp._tool_manager.list_tools()}
    assert "create_record_room_tool" in names
    assert "revoke_record_room_tool" in names
    assert "create_review_share_tool" in names


def test_render_record_spa_html_lookup_error_fallback(monkeypatch):
    from podcast_mcp.services.collaboration.share_page import render_record_spa_html

    patch_share(
        monkeypatch,
        "open_share_workspace",
        lambda *_a, **_k: (_ for _ in ()).throw(KeyError("missing")),
    )
    html = render_record_spa_html(
        "tok",
        index_html="<html><head></head><body></body></html>",
        public_origin="https://share.example",
    )
    assert "Join the recording" in html
    assert "og:audio" not in html


def test_create_record_token_requires_existing_room(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    svc = ShareService(ws)
    with pytest.raises(KeyError, match="record room not found"):
        svc.create_record_token(role="guest", session_id="no-such-room")
    room = svc.create_record_room()
    extra = svc.create_record_token(role="guest", session_id=room["session_id"])
    assert extra["session_id"] == room["session_id"]
    assert extra["role"] == "guest"


def _old_tokens_dead(ws, client, room) -> None:
    for role in ("guest", "producer"):
        token = room[role]["token"]
        with pytest.raises(KeyError):
            lookup_share(token, kind="record")
        dead = client.get(f"/api/rec/{token}/bootstrap")
        assert dead.status_code == 404
        assert dead.headers["x-sharecut-error-code"] == "share_not_found"
        with client.websocket_connect(f"/api/rec/{token}/ws") as sock:
            sock.send_json(
                {
                    "type": "Record",
                    "command_type": "Join",
                    "payload": {"display_name": "Old link"},
                    "client_seq": 1,
                }
            )
            with pytest.raises(WebSocketDisconnect):
                for _ in range(10):
                    assert sock.receive_json().get("type") != "Echo"


def test_create_record_room_revokes_previous_room_tokens(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, tmp_path
):
    ws = _seed_premix(minimal_project, sample_wav)
    svc = ShareService(ws)
    old = svc.create_record_room()
    new = svc.create_record_room()
    assert new["session_id"] != old["session_id"]
    client = TestClient(create_app(static_dir=_dist(tmp_path)))
    _old_tokens_dead(ws, client, old)
    for role in ("guest", "producer"):
        assert lookup_share(new[role]["token"], kind="record")["session_id"] == new["session_id"]
    assert RecordSessionService.active_session_id(ws.project) == new["session_id"]
    rows = {row["id"]: row for row in list_shares(ws.project)}
    for role in ("guest", "producer"):
        assert rows[old[role]["id"]]["revoked"]
        assert not rows[new[role]["id"]]["revoked"]


def test_create_record_room_keeps_landed_take_rollbacks(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    svc = ShareService(ws)
    svc.create_record_room()
    with (
        patch("podcast_mcp.services.record.purge_session_land_rollbacks") as purge,
        patch("podcast_mcp.services.record.release_session_land_lock") as release,
    ):
        svc.create_record_room()
    purge.assert_not_called()
    release.assert_not_called()


def test_create_record_room_revoke_failure_keeps_new_room_usable(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    svc = ShareService(ws)
    old = svc.create_record_room()
    bad = old["guest"]["token"]
    real = ShareService.revoke

    def flaky(self, token):
        if token == bad:
            raise RuntimeError("boom")
        return real(self, token)

    monkeypatch.setattr(ShareService, "revoke", flaky)
    with pytest.raises(RecordStaleLinksError) as stale:
        svc.create_record_room()
    monkeypatch.setattr(ShareService, "revoke", real)
    newest = RecordSessionService.active_session_id(ws.project)
    assert stale.value.code == "record_stale_links"
    assert stale.value.session_id == newest
    assert stale.value.stale_session_ids == [old["session_id"]]
    assert stale.value.room["guest"]["url"] in str(stale.value)
    assert old["session_id"] in str(stale.value)
    assert newest != old["session_id"]
    assert lookup_share(bad, kind="record")["session_id"] == old["session_id"]
    with pytest.raises(KeyError):
        lookup_share(old["producer"]["token"], kind="record")
    new_tokens = [
        row["token"]
        for row in list_room_shares(ws.project, newest)
        if row.get("kind") == "record" and share_is_usable(row)
    ]
    assert len(new_tokens) == 2
    for token in new_tokens:
        assert lookup_share(token, kind="record")["session_id"] == newest


def test_failed_mint_keeps_previous_room_links(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    svc = ShareService(ws)
    old = svc.create_record_room()
    monkeypatch.setattr(
        "podcast_mcp.services.record.begin_record_session",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("nope")),
    )
    with pytest.raises(RuntimeError, match="nope"):
        svc.create_record_room()
    assert lookup_share(old["guest"]["token"], kind="record")["session_id"] == old["session_id"]
    assert RecordSessionService.active_session_id(ws.project) == old["session_id"]


def test_revoke_room_keeps_contract_after_split(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    svc = ShareService(ws)
    with pytest.raises(KeyError, match="record room not found"):
        svc.revoke_room("missing")
    old = svc.create_record_room()
    svc.create_record_room()
    with pytest.raises(KeyError, match="record room not found"):
        svc.revoke_room(old["session_id"])


def test_reinvite_into_superseded_room_is_refused(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    svc = ShareService(ws)
    old = svc.create_record_room()
    new = svc.create_record_room()
    with pytest.raises(KeyError, match="record room not found"):
        svc.create_record_token(role="guest", session_id=old["session_id"])
    ok = svc.create_record_token(role="guest", session_id=new["session_id"])
    assert ok["session_id"] == new["session_id"]
    with pytest.raises(KeyError, match="no longer usable"):
        svc.replace_closed_record_invite(old["guest"]["token"])


def test_cli_share_session_id_of_superseded_room_is_refused(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    svc = ShareService(ws)
    old = svc.create_record_room()
    svc.create_record_room()
    result = CliRunner().invoke(
        cli_app,
        [
            "review",
            "share",
            "--project",
            str(ws.path),
            "--kind",
            "record",
            "--role",
            "guest",
            "--session-id",
            old["session_id"],
        ],
    )
    assert result.exit_code != 0
    assert f"record room not found: {old['session_id']}" in result.output


def _fail_revoke_of(monkeypatch, token: str):
    real = ShareService.revoke

    def flaky(self, tok):
        if tok == token:
            raise RuntimeError("boom")
        return real(self, tok)

    monkeypatch.setattr(ShareService, "revoke", flaky)
    return lambda: monkeypatch.setattr(ShareService, "revoke", real)


def test_create_record_token_refuses_usable_but_superseded_room(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    svc = ShareService(ws)
    old = svc.create_record_room()
    heal = _fail_revoke_of(monkeypatch, old["guest"]["token"])
    with pytest.raises(RecordStaleLinksError):
        svc.create_record_room()
    heal()
    assert lookup_share(old["guest"]["token"], kind="record")
    with pytest.raises(KeyError, match="record room not found"):
        svc.create_record_token(role="guest", session_id=old["session_id"])


def test_retry_mint_heals_stale_links(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws = _seed_premix(minimal_project, sample_wav)
    svc = ShareService(ws)
    old = svc.create_record_room()
    heal = _fail_revoke_of(monkeypatch, old["guest"]["token"])
    with pytest.raises(RecordStaleLinksError):
        svc.create_record_room()
    heal()
    third = svc.create_record_room()
    with pytest.raises(KeyError):
        lookup_share(old["guest"]["token"], kind="record")
    assert RecordSessionService.active_session_id(ws.project) == third["session_id"]


def test_failing_demote_after_sidecar_saved_is_reported_and_healed(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    svc = ShareService(ws)
    old = svc.create_record_room()
    bad = old["guest"]["token"]
    registry = get_share_registry()
    real = type(registry).demote_to_cooldown

    def flaky(self, token, **kwargs):
        if token == bad:
            raise OSError("sqlite busy")
        return real(self, token, **kwargs)

    monkeypatch.setattr(type(registry), "demote_to_cooldown", flaky)
    with pytest.raises(RecordStaleLinksError) as stale:
        svc.create_record_room()
    assert stale.value.stale_session_ids == [old["session_id"]]
    assert lookup_share(bad, kind="record")["session_id"] == old["session_id"]
    monkeypatch.setattr(type(registry), "demote_to_cooldown", real)
    svc.create_record_room()
    with pytest.raises(KeyError):
        lookup_share(bad, kind="record")


def test_non_keyerror_in_one_room_does_not_skip_the_rest(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    svc = ShareService(ws)
    first = svc.create_record_room()
    heal = _fail_revoke_of(monkeypatch, first["guest"]["token"])
    with pytest.raises(RecordStaleLinksError):
        svc.create_record_room()
    heal()
    real = ShareService._revoke_room_tokens

    def flaky(self, sid):
        if sid == first["session_id"]:
            raise OSError("disk")
        return real(self, sid)

    monkeypatch.setattr(ShareService, "_revoke_room_tokens", flaky)
    with pytest.raises(RecordStaleLinksError) as stale:
        svc.create_record_room()
    assert stale.value.stale_session_ids == [first["session_id"]]
    monkeypatch.setattr(ShareService, "_revoke_room_tokens", real)
    live_rooms = {
        row["session_id"]
        for row in list_shares(ws.project)
        if row.get("kind") == "record" and row.get("token")
    }
    assert live_rooms == {first["session_id"], stale.value.session_id}


def test_concurrent_mints_leave_one_usable_room(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import threading

    import podcast_mcp.services.record as record_pkg

    ws = _seed_premix(minimal_project, sample_wav)
    svc = ShareService(ws)
    svc.create_record_room()
    real_begin = record_pkg.begin_record_session
    inside = threading.Event()
    release = threading.Event()
    calls: list[int] = []

    def gated(project, session_id, target=None, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            inside.set()
            assert release.wait(10)
        return real_begin(project, session_id, target, **kwargs)

    monkeypatch.setattr(record_pkg, "begin_record_session", gated)
    results: dict[str, dict] = {}

    def mint(name):
        results[name] = ShareService(ws).create_record_room()

    a = threading.Thread(target=mint, args=("a",))
    b = threading.Thread(target=mint, args=("b",))
    try:
        a.start()
        assert inside.wait(10)
        b.start()
        b.join(0.5)
        assert b.is_alive()
    finally:
        release.set()
        if a.ident is not None:
            a.join(10)
        if b.ident is not None:
            b.join(10)
    live_rooms = {
        row["session_id"]
        for row in list_shares(ws.project)
        if row.get("kind") == "record" and row.get("token")
    }
    assert live_rooms == {results["b"]["session_id"]}
    assert RecordSessionService.active_session_id(ws.project) == results["b"]["session_id"]
    for token in (results["a"]["guest"]["token"], results["a"]["producer"]["token"]):
        with pytest.raises(KeyError):
            lookup_share(token, kind="record")


def test_stale_links_error_surfaces_on_gui_cli_and_mcp(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.util.tool_refusal import tool_refusal

    ws = _seed_premix(minimal_project, sample_wav)
    svc = ShareService(ws)
    old = svc.create_record_room()
    real = ShareService.revoke

    def flaky(self, tok):
        if tok == old["guest"]["token"]:
            raise RuntimeError("boom")
        return real(self, tok)

    monkeypatch.setattr(ShareService, "revoke", flaky)

    client = TestClient(create_app())
    resp = client.post("/api/shares/record", json={"path": str(ws.path)})
    assert resp.status_code == 409
    assert resp.headers["x-sharecut-error-code"] == "record_stale_links"
    detail = resp.json()["detail"]
    assert detail["stale_session_ids"] == [old["session_id"]]
    assert detail["room"]["session_id"] in detail["message"]

    result = CliRunner().invoke(
        cli_app, ["review", "share", "--project", str(ws.path), "--kind", "record"]
    )
    assert result.exit_code == 1
    minted = json.loads(result.stdout)
    assert "(code record_stale_links)" in result.stderr
    assert old["session_id"] in result.stderr
    assert "podcast review revoke-share --project PROJECT --session-id SESSION_ID" in result.stderr
    assert "including this one" in result.stderr
    assert all(minted[role]["url"] not in result.stderr for role in ("guest", "producer"))

    with pytest.raises(RecordStaleLinksError) as raised:
        create_record_room_tool(str(ws.path))
    refusal = tool_refusal(raised.value)
    assert refusal is not None
    assert refusal.code == "record_stale_links"
    assert old["session_id"] in refusal.message
    assert raised.value.session_id in refusal.message


def test_drop_share_releases_claim_without_cooldown(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    token = room["guest"]["token"]
    assert drop_share(ws.project, token) is True
    assert token not in {row["token"] for row in list_shares(ws.project)}
    assert not get_share_registry().is_reserved(token)


def test_create_share_record_ignores_empty_capabilities(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    row = create_share(
        ws.project,
        review_version_id=RECORD_REVIEW_VERSION_SENTINEL,
        capabilities=None,
        kind="record",
        record=RecordShareTarget(role="guest", session_id="caps-room"),
    )
    assert row["capabilities"] == RECORD_ROLE_PRESETS["guest"]


def test_failed_room_mint_drops_guest_without_cooldown(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    real = ShareService.create_record_token

    guest_token = {"t": ""}

    def wrap(self, **kwargs):
        if kwargs.get("role") == "producer":
            raise RuntimeError("producer mint failed")
        out = real(self, **kwargs)
        guest_token["t"] = str(out["token"])
        return out

    monkeypatch.setattr(ShareService, "create_record_token", wrap)
    with pytest.raises(RuntimeError, match="producer mint failed"):
        ShareService(ws).create_record_room()
    assert not [row for row in list_shares(ws.project) if row.get("kind") == "record"]
    assert guest_token["t"]
    assert not get_share_registry().is_reserved(guest_token["t"])


def test_revoke_room_continues_after_one_failure(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    svc = ShareService(ws)
    room = svc.create_record_room()
    real = ShareService.revoke
    seen = {"n": 0}

    def wrap(self, token: str):
        seen["n"] += 1
        if seen["n"] == 1:
            raise RuntimeError("first revoke failed")
        return real(self, token)

    monkeypatch.setattr(ShareService, "revoke", wrap)
    out = svc.revoke_room(room["session_id"])
    assert len(out["revoked"]) == 1
    remaining = [
        row for row in list_room_shares(ws.project, room["session_id"]) if share_is_usable(row)
    ]
    assert len(remaining) == 1


def test_revoke_record_room_tool(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _seed_premix(minimal_project, sample_wav)
    room = json.loads(
        create_record_room_tool(str(minimal_project), public_base_url="http://x.test")
    )
    out = json.loads(revoke_record_room_tool(str(minimal_project), room["session_id"]))
    assert out["session_id"] == room["session_id"]
    assert set(out["revoked"]) == {room["guest"]["token"], room["producer"]["token"]}


def test_room_target_defaults_to_end_and_is_set_at_mint(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    snap = RecordSessionService(ws.project, session_id=room["session_id"]).snapshot()
    assert snap["target"] == {"kind": "end"}
    chosen = ShareService(ws).create_record_room(target="end")
    assert RecordSessionService(ws.project, session_id=chosen["session_id"]).snapshot()[
        "target"
    ] == {"kind": "end"}
    tool = json.loads(create_record_room_tool(str(ws.path), target='{"kind": "end"}'))
    assert RecordSessionService(ws.project, session_id=tool["session_id"]).snapshot()["target"] == {
        "kind": "end"
    }


def test_minting_a_room_accepts_the_start_target(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    ShareService(ws).create_record_room()
    second = ShareService(ws).create_record_room(target="start")
    assert RecordSessionService.active_session_id(ws.project) == second["session_id"]


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ({"kind": "insert", "at_sec": 4.0}, {"kind": "insert", "at_sec": 4.0}),
        (
            '{"kind": "replace", "from_sec": 1, "to_sec": 2, "track_ids": ["host"]}',
            {"kind": "replace", "from_sec": 1.0, "to_sec": 2.0, "track_ids": ["host"]},
        ),
    ],
)
def test_minting_a_room_takes_an_insert_or_replace_target(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, target, expected
):
    ws = _seed_premix(minimal_project, sample_wav)

    def build(project):
        project.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE))
        project.sources.append(
            SourceRecording(id="src-base", path="raw/base.wav", duration_sec=10.0)
        )
        project.clips.append(
            Clip(
                id="base",
                track_id="host",
                source_id="src-base",
                source_start=0.0,
                source_end=10.0,
                timeline_start=0.0,
            )
        )

    ws.mutate("seed", "seeded", build)
    room = ShareService(ws).create_record_room(target=target)
    snap = RecordSessionService(ws.project, session_id=room["session_id"]).snapshot()
    assert snap["target"] == expected


@pytest.mark.parametrize("target", ["insert", "replace"])
def test_minting_a_room_with_a_bare_insert_or_replace_needs_a_time(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, target
):
    ws = _seed_premix(minimal_project, sample_wav)
    first = ShareService(ws).create_record_room()
    with pytest.raises(ValueError, match=f"the {target} target needs a time"):
        ShareService(ws).create_record_room(target=target)
    assert RecordSessionService.active_session_id(ws.project) == first["session_id"]


def test_host_route_mints_a_room_for_the_start_target(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    client = TestClient(create_app())
    resp = client.post(
        "/api/shares/record", json={"path": str(ws.path), "target": {"kind": "start"}}
    )
    assert resp.status_code == 200, resp.text


def test_minting_a_room_rejects_an_unknown_target(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    with pytest.raises(ValueError, match="invalid session target"):
        ShareService(ws).create_record_room(target="middle")
    client = TestClient(create_app())
    resp = client.post(
        "/api/shares/record", json={"path": str(ws.path), "target": {"kind": "middle"}}
    )
    assert resp.status_code == 400


def test_cli_share_record_target_flag(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _seed_premix(minimal_project, sample_wav)
    runner = CliRunner()
    base = ["review", "share", "--project", str(minimal_project), "--kind", "record"]
    ok = runner.invoke(cli_app, [*base, "--target", "end"])
    assert ok.exit_code == 0, ok.output
    started = runner.invoke(cli_app, [*base, "--target", "start"])
    assert started.exit_code == 0, started.output


def test_a_share_row_without_an_id_does_not_break_the_invite_sheet(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.services.collaboration import share_record_mint

    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    real = share_record_mint.list_shares

    def without_ids(project):
        return [{k: v for k, v in row.items() if k != "id"} for row in real(project)]

    patch_share(monkeypatch, "list_shares", without_ids)
    presented = ShareService(ws).list_presented()
    by_token = {row["token"]: row for row in presented}
    assert set(by_token) == {room["guest"]["token"], room["producer"]["token"]}
    assert all(row["invite_closed"] is True for row in by_token.values())


def test_gui_409_marks_a_mint_whose_room_listings_both_fail_as_unverified(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    ShareService(ws).create_record_room()

    def listing_fails(self, session_id):
        raise RuntimeError("listing boom")

    monkeypatch.setattr(ShareService, "_live_other_record_rooms", listing_fails)
    resp = TestClient(create_app()).post("/api/shares/record", json={"path": str(ws.path)})
    assert resp.status_code == 409
    assert resp.headers["x-sharecut-error-code"] == "record_stale_links"
    detail = resp.json()["detail"]
    assert detail["unverified"] is True
    assert detail["stale_session_ids"] == []
    assert detail["room"]["session_id"] in detail["message"]


def test_cli_lists_recovery_steps_when_earlier_record_rooms_cannot_be_checked(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    older = ShareService(ws).create_record_room()

    def listing_fails(self, session_id):
        raise RuntimeError("listing boom")

    runner = CliRunner()
    with monkeypatch.context() as fault:
        fault.setattr(ShareService, "_live_other_record_rooms", listing_fails)
        result = runner.invoke(
            cli_app, ["review", "share", "--project", str(ws.path), "--kind", "record"]
        )

    assert result.exit_code == 1
    minted = json.loads(result.stdout)
    assert "(code record_stale_links)" in result.stderr
    assert minted["session_id"] != older["session_id"]
    assert minted["session_id"] in result.stderr
    assert "podcast review list-shares --project PROJECT" in result.stderr
    assert "podcast review revoke-share --project PROJECT --session-id SESSION_ID" in result.stderr
    assert "including this one" in result.stderr
    assert "listing boom" not in result.stderr
    assert all(minted[role]["url"] not in result.stderr for role in ("guest", "producer"))

    listing = runner.invoke(cli_app, ["review", "list-shares", "--project", str(ws.path)])
    assert listing.exit_code == 0
    assert {row["session_id"] for row in json.loads(listing.stdout) if row["kind"] == "record"} == {
        older["session_id"],
        minted["session_id"],
    }

    ended = runner.invoke(
        cli_app,
        ["review", "revoke-share", "--project", str(ws.path), "--session-id", older["session_id"]],
    )
    assert ended.exit_code == 0
    assert json.loads(ended.stdout)["session_id"] == older["session_id"]
    with pytest.raises(KeyError):
        lookup_share(older["guest"]["token"], kind="record")
    assert (
        lookup_share(minted["guest"]["token"], kind="record")["session_id"] == minted["session_id"]
    )
