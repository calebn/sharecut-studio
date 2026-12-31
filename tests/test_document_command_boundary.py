"""Boundary validation for typed document commands across HTTP / MCP.

Keeps the published contract honest: invalid payloads must fail at each adapter
before DocumentSyncService.submit (422 / ValidationError / -32602).
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document_sync import submit_host_document_command
from podcast_mcp.services.document_sync.payloads import document_command_json_schema
from podcast_mcp.services.document_sync.payloads_transcript import (
    CorrectTranscriptPhrasePayload,
    CorrectTranscriptWordPayload,
)
from podcast_mcp.services.remote_mcp.protocol import handle_mcp_jsonrpc
from podcast_mcp.services.remote_mcp.tools import tool_input_schema

# Wrong field name for ApproveEdits (real key is ``ids``).
_BAD_APPROVE = {
    "type": "ApproveEdits",
    "payload": {"decision_ids": ["x"]},
    "client_id": "boundary-test",
    "client_seq": 1,
}

_INVISIBLE_TRANSCRIPT_TEXT = " \u200b\ufeff\u2060\u200e\x00\t "


def _seed_premix(minimal_project, sample_wav) -> ProjectWorkspace:
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def _edit_share(ws: ProjectWorkspace, monkeypatch, tmp_workspace) -> dict:
    ver = ReviewService(ws).publish(label="boundary")
    return ShareService(ws).create(
        review_version_id=ver["id"],
        public_base_url="https://share.example",
        capabilities=capabilities_for_role("editor", with_mcp=True),
    )


def test_openapi_document_command_matches_published_schema():
    """Live OpenAPI oneOf set matches the checked-in schema."""
    published = document_command_json_schema()

    client = TestClient(create_app())
    openapi = client.get("/openapi.json").json()
    body = openapi["paths"]["/api/document/command"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]
    assert body.get("discriminator", {}).get("propertyName") == "type"
    oa_refs = [item["$ref"].rsplit("/", 1)[-1] for item in body["oneOf"]]
    pub_defs = published.get("$defs") or {}
    # Pydantic export names commands in $defs; OpenAPI promotes them to components.
    pub_cmds = sorted(k for k in pub_defs if k.endswith("Command"))
    assert sorted(oa_refs) == pub_cmds
    assert len(oa_refs) == len(pub_cmds) >= 30


def test_guest_mcp_input_schema_carries_every_payload_and_envelope_field():
    published = document_command_json_schema()
    definitions = dict(published["$defs"])
    branches = {
        command: definitions.pop(ref.rsplit("/", 1)[-1])["properties"]
        for command, ref in published["discriminator"]["mapping"].items()
    }
    mcp = tool_input_schema("guest_submit_document_command")
    properties = mcp["properties"]

    assert properties["type"]["enum"] == list(branches)
    entries = properties["payload"]["anyOf"]
    assert [entry["title"] for entry in entries] == list(branches)
    for entry in entries:
        assert entry == {**branches[entry["title"]]["payload"], "title": entry["title"]}
    assert mcp["$defs"] == definitions
    assert set(properties) == {key for branch in branches.values() for key in branch}
    for command, branch in branches.items():
        for key in set(branch) - {"type", "payload"}:
            assert properties[key] == branch[key], (command, key)


def test_word_correction_schema_requires_non_empty_text_but_phrase_allows_deletion() -> None:
    definitions = document_command_json_schema()["$defs"]
    word_text = definitions["CorrectTranscriptWordPayload"]["properties"]["text"]
    phrase_text = definitions["CorrectTranscriptPhrasePayload"]["properties"]["text"]

    assert word_text["minLength"] == 1
    assert "minLength" not in phrase_text


def test_host_http_rejects_invalid_document_payload(minimal_project):
    client = TestClient(create_app())
    r = client.post(
        f"/api/document/command?path={quote(str(minimal_project))}",
        json=_BAD_APPROVE,
    )
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert isinstance(detail, list)
    assert any("ids" in str(item) or "decision_ids" in str(item) for item in detail)


@pytest.mark.parametrize(
    ("kind", "payload"),
    [
        ("TrimClipEdge", {"clip_id": "c", "edge": "out", "source_sec": 1.0}),
        ("RollClipJoin", {"left_clip_id": "a", "right_clip_id": "b", "delta_sec": 0.1}),
    ],
)
def test_boundary_http_requires_preview_revision(minimal_project, kind, payload):
    client = TestClient(create_app())
    response = client.post(
        f"/api/document/command?path={quote(str(minimal_project))}",
        json={
            "type": kind,
            "payload": payload,
            "client_id": "boundary-test",
            "client_seq": 1,
        },
    )
    assert response.status_code == 422
    assert "expected_token" in response.text


def test_host_http_rejects_stale_envelope_without_overwriting_peer(envelope_project):
    client = TestClient(create_app())
    url = f"/api/document/command?path={quote(str(envelope_project))}"
    first = client.post(
        url,
        json={
            "type": "SetEnvelope",
            "payload": {
                "track_id": "host",
                "points": [{"id": "first", "time": 0, "value": 1}],
                "expected_points": [],
            },
            "client_id": "first",
            "client_seq": 1,
        },
    )
    assert first.status_code == 200
    stale = client.post(
        url,
        json={
            "type": "SetEnvelope",
            "payload": {
                "track_id": "host",
                "points": [{"id": "second", "time": 0, "value": 0.5}],
                "expected_points": [],
            },
            "client_id": "second",
            "client_seq": 1,
        },
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["conflict"] is True
    assert "not applied" in stale.json()["detail"]["detail"]
    stored = ProjectWorkspace.open(envelope_project).project.automation_envelopes[0]
    assert [(point.id, point.value) for point in stored.points] == [("first", 1)]


def test_guest_http_rejects_invalid_document_payload(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    share = _edit_share(ws, monkeypatch, tmp_workspace)
    client = TestClient(create_app())
    r = client.post(
        f"/api/review/{share['token']}/daw/document/command",
        json=_BAD_APPROVE,
    )
    assert r.status_code == 422


def test_host_mcp_rejects_invalid_payload(minimal_project):
    with pytest.raises(ValidationError):
        submit_host_document_command(
            str(minimal_project),
            "ApproveEdits",
            {"decision_ids": ["x"]},
        )


def test_word_payload_rejects_invisible_text_before_submit() -> None:
    with pytest.raises(ValidationError, match="correction text must not be empty"):
        CorrectTranscriptWordPayload(track_id="host", word_index=0, text=_INVISIBLE_TRANSCRIPT_TEXT)


def test_host_mcp_rejects_invisible_word_before_opening_service() -> None:
    with pytest.raises(ValidationError, match="correction text must not be empty"):
        submit_host_document_command(
            "/not-needed-for-payload-validation",
            "CorrectTranscriptWord",
            {"track_id": "host", "word_index": 0, "text": _INVISIBLE_TRANSCRIPT_TEXT},
        )


def test_phrase_payload_keeps_empty_text_for_deletion() -> None:
    payload = CorrectTranscriptPhrasePayload(
        track_id="host", start_word_index=0, end_word_index=0, text=""
    )

    assert payload.text == ""


def test_guest_mcp_rejects_invalid_document_payload(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    share = _edit_share(ws, monkeypatch, tmp_workspace)
    out = handle_mcp_jsonrpc(
        share["token"],
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "guest_submit_document_command",
                "arguments": {
                    "type": "ApproveEdits",
                    "payload": {"decision_ids": ["x"]},
                    "client_id": "boundary-mcp",
                    "client_seq": 1,
                },
            },
        },
    )
    assert "error" in out
    assert out["error"]["code"] == -32602


def test_guest_comment_http_rejects_overlong_body(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    share = _edit_share(ws, monkeypatch, tmp_workspace)
    client = TestClient(create_app())
    r = client.post(
        f"/api/review/{share['token']}/comments",
        json={
            "body": "x" * 8001,
            "author": "guest",
            "timeline_start": 0.0,
        },
    )
    assert r.status_code == 422


_GUARDED_COMMANDS = {
    "CorrectTranscriptWord": {
        "type": "CorrectTranscriptWord",
        "payload": {"track_id": "host", "word_index": 0, "text": "x", "expected_text": "y"},
        "client_id": "boundary-guest",
        "client_seq": 1,
    },
    "SetTranscriptWordSuppressed": {
        "type": "SetTranscriptWordSuppressed",
        "payload": {
            "track_id": "host",
            "word_index": 0,
            "suppressed": True,
            "expected_text": "y",
        },
        "client_id": "boundary-guest",
        "client_seq": 1,
    },
    "SetTranscriptWordsIgnored": {
        "type": "SetTranscriptWordsIgnored",
        "payload": {
            "track_id": "host",
            "start_word_index": 0,
            "end_word_index": 0,
            "ignored": True,
            "expected_text": "y",
        },
        "client_id": "boundary-guest",
        "client_seq": 1,
    },
    "SetTranscriptWordAutomatic": {
        "type": "SetTranscriptWordAutomatic",
        "payload": {
            "track_id": "host",
            "word_index": 0,
            "expected_text": "y",
        },
        "client_id": "boundary-guest",
        "client_seq": 1,
    },
}


@pytest.mark.parametrize("command", _GUARDED_COMMANDS.values(), ids=_GUARDED_COMMANDS.keys())
def test_guest_http_stale_transcript_command_conflicts(
    command, minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    """An Editor runs the corrections and toggles as the host does, but a stale
    expected_text still conflicts and changes nothing (#650, #744, #824)."""
    ws = _seed_premix(minimal_project, sample_wav)
    share = _edit_share(ws, monkeypatch, tmp_workspace)
    before = minimal_project.read_bytes()
    client = TestClient(create_app())
    r = client.post(f"/api/review/{share['token']}/daw/document/command", json=command)
    assert r.status_code == 409
    assert minimal_project.read_bytes() == before


@pytest.mark.parametrize("command", _GUARDED_COMMANDS.values(), ids=_GUARDED_COMMANDS.keys())
def test_guest_mcp_stale_transcript_command_conflicts(
    command, minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    share = _edit_share(ws, monkeypatch, tmp_workspace)
    before = minimal_project.read_bytes()
    out = handle_mcp_jsonrpc(
        share["token"],
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "guest_submit_document_command", "arguments": command},
        },
    )
    assert out["result"]["structuredContent"]["error_code"] == "transcript_changed"
    assert minimal_project.read_bytes() == before


def test_host_mcp_stale_expected_text_is_conflict(minimal_project):
    from podcast_mcp.models import Transcript, TranscriptWord
    from podcast_mcp.services.document_sync.errors import DocumentConflictError

    ws = ProjectWorkspace.open(minimal_project)
    ws.project.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="teh", start=0.0, end=0.5)])
    ]
    ws.save()
    with pytest.raises(DocumentConflictError, match="changed since you read it"):
        submit_host_document_command(
            str(minimal_project),
            "CorrectTranscriptWord",
            {"track_id": "host", "word_index": 0, "text": "the", "expected_text": "tea"},
        )


def _history_command(kind: str, head: str | None) -> dict:
    return {
        "type": kind,
        "payload": {"rerender": True, "expected_head_id": head},
        "client_id": "c",
        "client_seq": 1,
    }


def _history_project(minimal_project, *, undone: bool) -> tuple[ProjectWorkspace, str]:
    from podcast_mcp.services.document import HistoryService

    ws = ProjectWorkspace.open(minimal_project)
    for label in ("one", "two"):
        with ws.transaction():
            ws.record_snapshot(label, force=True)
    if undone:
        HistoryService(ws).undo()
    return ws, HistoryService(ws).status().head_id


def _history_cursor(minimal_project) -> int:
    from podcast_mcp.services.document import HistoryService

    return HistoryService(ProjectWorkspace.open(minimal_project)).status().cursor


@pytest.mark.parametrize("kind", ["UndoHistory", "RedoHistory"])
def test_host_http_undo_history_rerender_takes_render_lock_before_commit_lock(
    minimal_project, monkeypatch, kind
):
    import json

    from podcast_mcp.util.project_state import render_lock_held

    _ws, head = _history_project(minimal_project, undone=kind == "RedoHistory")
    cursor_before = _history_cursor(minimal_project)
    seen: list[bool] = []

    class _Runner:
        def __init__(self, *args, **kwargs):
            pass

        def run(self, project, *args, **kwargs):
            seen.append(render_lock_held(project))

        def __getattr__(self, name):
            return lambda *args, **kwargs: None

    monkeypatch.setattr("podcast_mcp.services.pipeline.preview.PipelineRunner", _Runner)
    monkeypatch.setattr(
        "podcast_mcp.services.document.history.render_preview_result",
        lambda *a, **k: json.dumps({"stub": "preview"}),
    )
    client = TestClient(create_app())
    r = client.post(
        f"/api/document/command?path={quote(str(minimal_project))}",
        json=_history_command(kind, head),
    )
    assert r.status_code == 200, r.text
    result = r.json()["command"]["payload"]["result"]
    assert result["preview"] == {"stub": "preview"}
    assert seen and all(seen)
    expected = cursor_before - 1 if kind == "UndoHistory" else cursor_before + 1
    assert _history_cursor(minimal_project) == expected


def test_host_http_undo_history_rerender_render_failure_is_conflict_with_rerender_advice(
    minimal_project, monkeypatch
):
    _ws, head = _history_project(minimal_project, undone=False)

    def _boom(*args, **kwargs):
        raise OSError("render exploded")

    monkeypatch.setattr("podcast_mcp.services.pipeline.preview.PipelineRunner", _boom)
    client = TestClient(create_app())
    r = client.post(
        f"/api/document/command?path={quote(str(minimal_project))}",
        json=_history_command("UndoHistory", head),
    )
    assert r.status_code == 409, r.text
    assert r.headers["X-Sharecut-Error-Code"] == "document_conflict"
    assert "re-rendering the preview failed" in r.json()["detail"]["detail"]
    assert "render_lock taken while holding" not in r.text


def test_host_http_undo_history_rerender_stale_head_never_renders(minimal_project, monkeypatch):
    _ws, _head = _history_project(minimal_project, undone=False)
    calls: list[int] = []

    def _runner(*args, **kwargs):
        calls.append(1)
        raise AssertionError("render must not run")

    monkeypatch.setattr("podcast_mcp.services.pipeline.preview.PipelineRunner", _runner)
    cursor_before = _history_cursor(minimal_project)
    client = TestClient(create_app())
    r = client.post(
        f"/api/document/command?path={quote(str(minimal_project))}",
        json=_history_command("UndoHistory", "not-the-head"),
    )
    assert r.status_code == 409, r.text
    assert r.headers["X-Sharecut-Error-Code"] == "history_stale"
    assert calls == []
    assert _history_cursor(minimal_project) == cursor_before


@pytest.mark.parametrize("kind", ["UndoHistory", "RedoHistory"])
def test_host_http_undo_history_rerender_busy_render_saves_nothing(
    minimal_project, monkeypatch, kind
):
    from podcast_mcp.util.project_state import RenderBusyError

    _ws, head = _history_project(minimal_project, undone=kind == "RedoHistory")
    cursor_before = _history_cursor(minimal_project)

    def _busy(*args, **kwargs):
        raise RenderBusyError("render.lock")

    monkeypatch.setattr("podcast_mcp.services.document_sync.render_locks.render_lock", _busy)
    client = TestClient(create_app())
    r = client.post(
        f"/api/document/command?path={quote(str(minimal_project))}",
        json=_history_command(kind, head),
    )
    assert r.status_code == 503, r.text
    assert r.headers["X-Sharecut-Error-Code"] == "project_busy"
    assert _history_cursor(minimal_project) == cursor_before
