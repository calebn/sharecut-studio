"""Deliver output skipping, payload capability gates, edit_head invariance, and status twins."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.export.render_record import write_export_render
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.tools.deliver import deliver_status_tool
from podcast_mcp.models import (
    ChapterMarker,
    Clip,
    SocialClipCandidate,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_project_view
from podcast_mcp.services.document import DeliverService
from podcast_mcp.services.document_sync import submit_host_command_result
from podcast_mcp.services.document_sync.capabilities import authorize_document_payload
from podcast_mcp.services.document_sync.projection_assembler import build_project_view
from podcast_mcp.services.remote_mcp.protocol import handle_mcp_jsonrpc
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError


def _prepare_shareable(ws: ProjectWorkspace, sample_wav: Path) -> str:
    ws.project.artifacts_dir().mkdir(parents=True, exist_ok=True)
    (ws.project.artifacts_dir() / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(ws.project, ws.path)
    ws.reload()
    return str(ReviewService(ws).publish(label="v1")["id"])


def test_set_deliver_skip_persists_undoes_and_keeps_edit_head_after_export(
    minimal_project: Path,
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    if not ws.project.clips:
        if not ws.project.tracks:
            ws.project.tracks = [Track(id="t1", label="Host", role=TrackRole.DIALOGUE)]
        tid = ws.project.tracks[0].id
        ws.project.clips = [
            Clip(id="c1", track_id=tid, source_start=0.0, source_end=5.0, timeline_start=0.0)
        ]
        save_project(ws.project, ws.path)
        ws.reload()
    # Record an initial edit so history holds a baseline snapshot matching the project before export.
    submit_host_command_result(
        minimal_project, "RenameProject", {"name": "Episode 1"}, client_id="ui"
    )
    ws.reload()

    head_before = ws.project.history.edit_head_id()
    assert head_before != "root"
    write_export_render(ws.project, head_before, [])

    skipped = submit_host_command_result(
        minimal_project, "SetDeliverSkip", {"output": "chapters", "skip": True}, client_id="ui"
    )
    assert skipped["deliver_skip"] == ["chapters"]
    assert skipped["edit_head_id"] == head_before

    ws.reload()
    assert ws.project.editorial.deliver_skip == ["chapters"]
    assert ws.project.history.edit_head_id() == head_before

    again = submit_host_command_result(
        minimal_project, "SetDeliverSkip", {"output": "chapters", "skip": True}, client_id="ui"
    )
    assert again["deliver_skip"] == ["chapters"]
    assert again["edit_head_id"] == head_before

    status = DeliverService(ws).status(role="host")
    assert status.rows[0].id == "episode"
    assert status.rows[0].state == "done"
    assert status.rows[0].status == "Exported"
    chapters_row = next(r for r in status.rows if r.id == "chapters")
    assert chapters_row.skipped is True
    assert chapters_row.status == "Skipped for this episode"
    assert chapters_row.holds_nothing is True

    ws.reload()
    submit_host_command_result(
        minimal_project,
        "UndoHistory",
        {"expected_head_id": ws.project.history.head_id()},
        client_id="ui",
    )
    ws.reload()
    assert ws.project.editorial.deliver_skip == []
    assert ws.project.history.edit_head_id() == head_before
    assert DeliverService(ws).status(role="host").rows[0].status == "Exported"

    # An unrecorded export_render.json (no export_id/mastered_sha256) still detects edits.
    submit_host_command_result(
        minimal_project, "RenameProject", {"name": "Episode 2"}, client_id="ui"
    )
    ws.reload()
    edited_status = DeliverService(ws).status(role="host")
    assert edited_status.rows[0].id == "episode"
    assert edited_status.rows[0].state == "needs-you"
    assert edited_status.rows[0].status == "Edited since export"


def test_content_wins_without_clearing_skip(minimal_project: Path) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    submit_host_command_result(
        minimal_project, "SetDeliverSkip", {"output": "chapters", "skip": True}, client_id="ui"
    )
    submit_host_command_result(
        minimal_project, "SetDeliverSkip", {"output": "clips", "skip": True}, client_id="ui"
    )

    ws.reload()
    ws.project.editorial.chapters.append(ChapterMarker(time=1.0, title="Intro"))
    ws.project.social.clip_candidates.append(
        SocialClipCandidate(id="c1", track_id="t1", start=0.0, end=5.0, score=0.9)
    )
    save_project(ws.project, ws.path)
    ws.reload()

    status = DeliverService(ws).status(role="host")
    by_id = {row.id: row for row in status.rows}
    assert by_id["chapters"].skipped is False
    assert by_id["chapters"].holds_nothing is False
    assert by_id["chapters"].status == "1 chapter"
    assert by_id["clips"].skipped is False
    assert by_id["clips"].holds_nothing is False
    assert status.deliver_skip == ["chapters", "clips"]

    submit_host_command_result(
        minimal_project, "SetDeliverSkip", {"output": "clips", "skip": False}, client_id="ui"
    )
    ws.reload()
    assert ws.project.editorial.deliver_skip == ["chapters"]


def test_editor_set_deliver_skip_payload_gate(minimal_project: Path, sample_wav: Path) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    editor_caps = capabilities_for_role("editor")

    authorize_document_payload(editor_caps, "SetDeliverSkip", {"output": "chapters", "skip": True})
    authorize_document_payload(editor_caps, "SetDeliverSkip", {"output": "feed", "skip": True})

    for host_only in ("listen", "clips"):
        with pytest.raises(CodedPermissionError) as exc_info:
            authorize_document_payload(
                editor_caps, "SetDeliverSkip", {"output": host_only, "skip": True}
            )
        assert exc_info.value.code == "share_capability_required"

    with pytest.raises(CodedPermissionError) as exc_info:
        authorize_document_payload(
            ["view", "play"], "SetDeliverSkip", {"output": "feed", "skip": True}
        )
    assert exc_info.value.code == "share_capability_required"

    with pytest.raises(CodedValueError) as exc_info:
        authorize_document_payload(
            editor_caps, "SetDeliverSkip", {"output": "episode", "skip": True}
        )
    assert exc_info.value.code == "invalid_deliver_output"

    version_id = _prepare_shareable(ws, sample_wav)
    share = ShareService(ws)
    token = share.create(
        review_version_id=version_id, capabilities=capabilities_for_role("editor", with_mcp=True)
    )["token"]
    viewer = share.create(
        review_version_id=version_id, capabilities=capabilities_for_role("viewer")
    )["token"]
    client = TestClient(create_app(served_project=ws.path))

    ok = client.post(
        f"/api/review/{token}/daw/document/command",
        json={
            "type": "SetDeliverSkip",
            "payload": {"output": "chapters", "skip": True},
            "client_id": "guest",
            "client_seq": 1,
        },
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["command"] == {"type": "SetDeliverSkip"}
    ws.reload()
    assert ws.project.editorial.deliver_skip == ["chapters"]

    denied = client.post(
        f"/api/review/{token}/daw/document/command",
        json={
            "type": "SetDeliverSkip",
            "payload": {"output": "listen", "skip": True},
            "client_id": "guest",
            "client_seq": 2,
        },
    )
    assert denied.status_code == 403
    assert denied.headers.get("x-sharecut-error-code") == "share_capability_required"

    viewer_res = client.post(
        f"/api/review/{viewer}/daw/document/command",
        json={
            "type": "SetDeliverSkip",
            "payload": {"output": "chapters", "skip": True},
            "client_id": "viewer",
            "client_seq": 1,
        },
    )
    assert viewer_res.status_code == 403


def test_deliver_status_twins_and_guest_scoping(minimal_project: Path, sample_wav: Path) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    version_id = _prepare_shareable(ws, sample_wav)
    for out in ("chapters", "listen", "clips"):
        submit_host_command_result(
            minimal_project, "SetDeliverSkip", {"output": out, "skip": True}, client_id="ui"
        )
    ws.reload()

    host_view = build_project_view(ws, audience="host")
    assert host_view.deliver_skip == ["chapters", "listen", "clips"]
    assert set(host_view.deliver_empty) == {"chapters", "listen", "feed", "clips"}

    guest_view = build_project_view(ws, audience="guest")
    assert guest_view.deliver_skip == ["chapters"]
    assert set(guest_view.deliver_empty) == {"chapters", "feed"}

    sanitized = sanitize_guest_project_view(host_view.model_dump())
    assert sanitized["deliver_skip"] == ["chapters"]
    assert set(sanitized["deliver_empty"]) == {"chapters", "feed"}

    share = ShareService(ws)
    editor_caps = capabilities_for_role("editor", with_mcp=True)
    editor_token = share.create(review_version_id=version_id, capabilities=editor_caps)["token"]
    from podcast_mcp.engines.mastering import MasterTarget
    from podcast_mcp.engines.play_audit import master_fingerprint, write_mastered_hash
    from podcast_mcp.export.render_record import cached_file_sha256
    from podcast_mcp.models.history import baseline_entry_id
    from podcast_mcp.services.pipeline import read_export_settings

    mastered = ws.project.artifacts_dir() / "mastered.wav"
    mastered.write_bytes(sample_wav.read_bytes())
    mt = MasterTarget.from_defaults(ws.effective_config())
    write_mastered_hash(ws.project, mt, master_fingerprint(ws.project, mt))
    ep_wav = ws.project.export_dir() / "episode.wav"
    ep_wav.parent.mkdir(parents=True, exist_ok=True)
    ep_wav.write_bytes(sample_wav.read_bytes())
    settings_res = read_export_settings(ws.path)
    write_export_render(
        ws.project,
        baseline_entry_id(ws.project.history.entries),
        [ep_wav],
        export_id="exp-1",
        finished_at="2026-12-16T00:00:00Z",
        applied_settings=settings_res.get("settings"),
        mastered_sha256=cached_file_sha256(mastered),
    )
    viewer_token = share.create_for_host(listen=True)["token"]
    # Minting a tracked Listen link means content wins over listen skip.
    mcp_payload = json.loads(deliver_status_tool(str(ws.path)))
    assert [r["id"] for r in mcp_payload["rows"]] == [
        "episode",
        "chapters",
        "listen",
        "feed",
        "clips",
    ]
    assert mcp_payload["deliver_skip"] == ["chapters", "listen", "clips"]
    listen_row = next(r for r in mcp_payload["rows"] if r["id"] == "listen")
    assert listen_row["skipped"] is False
    assert listen_row["holds_nothing"] is False

    cli_res = CliRunner().invoke(
        cli_app, ["--no-progress", "deliver", "status", "-p", str(ws.path), "--json"]
    )
    assert cli_res.exit_code == 0, cli_res.output
    assert json.loads(cli_res.output) == mcp_payload

    client = TestClient(create_app(served_project=ws.path))

    host_http = client.get("/api/deliver/status", params={"path": str(ws.path)})
    assert host_http.status_code == 200
    assert host_http.json() == mcp_payload

    guest_http = client.get(f"/api/review/{editor_token}/daw/deliver/status")
    assert guest_http.status_code == 200
    guest_body = guest_http.json()
    assert [r["id"] for r in guest_body["rows"]] == ["episode", "chapters", "feed"]
    assert guest_body["deliver_skip"] == ["chapters"]

    viewer_http = client.get(f"/api/review/{viewer_token}/daw/deliver/status")
    assert viewer_http.status_code == 403

    mcp_res = handle_mcp_jsonrpc(
        editor_token,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "guest_deliver_status", "arguments": {}},
        },
    )
    assert mcp_res["result"].get("isError") is not True
    assert json.loads(mcp_res["result"]["content"][0]["text"]) == guest_body

    loaded = load_project(ws.path)
    assert loaded.version == "2.44"
