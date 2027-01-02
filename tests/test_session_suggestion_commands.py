"""GUI payload ``session_suggestions`` and the host-only Accept/Skip/Select session commands."""

from __future__ import annotations

import pytest

from actors import HOST_PERSON
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_project_view
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.document_sync.capabilities import (
    EDIT_COMMANDS,
    HOST_ONLY_DOCUMENT_COMMANDS,
    authorize_document_command,
    document_command_types_for_caps,
)
from podcast_mcp.services.document_sync.payloads import DOCUMENT_COMMAND_ADAPTER
from podcast_mcp.services.document_sync.projection_assembler import build_project_view
from podcast_mcp.services.document_sync.registry import apply_command
from podcast_mcp.util.coded_error import CodedValueError
from test_record_replace_accept import SID, _seed_two_speakers, _stage_replace, _words
from test_record_staging import INSERT, _everything, _seed, _seed_timeline, _stage, _suggestion

COMMANDS = ("AcceptSessionSuggestion", "SkipSessionSuggestion", "SelectSessionTake")
TAKE = {0: [("host", 0.0, 3.0)]}


@pytest.fixture
def ws(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    monkeypatch.setattr(
        "podcast_mcp.edits.cut_speech.speech_energy_guard_enabled", lambda _defaults: False
    )
    workspace = _seed(minimal_project, sample_wav)
    _seed_two_speakers(workspace)
    return workspace


def _view(ws) -> dict:
    return build_project_view(ws).model_dump()


def _titles(ws) -> list[str]:
    return [g.title for g in HistoryService(ws).list_entries().groups]


def test_payload_lists_only_pending_suggestions_as_a_small_view(ws) -> None:
    pending = _stage_replace(ws, 2.0, 4.0, {0: [("host", 0.0, 3.0)], 1: [("host", 0.0, 2.0)]})
    decided = _stage_replace(ws, 6.0, 7.0, TAKE, session_id="b" * 12, number=2)
    apply_command(ws, "SkipSessionSuggestion", {"suggestion_id": decided})
    assert _view(ws)["session_suggestions"] == [
        {
            "id": pending,
            "kind": "replace",
            "session_id": SID,
            "session_number": 1,
            "at_sec": None,
            "from_sec": 2.0,
            "to_sec": 4.0,
            "track_ids": ["host"],
            "take_count": 2,
            "take_indexes": [0, 1],
            "selected_take": None,
        }
    ]
    apply_command(ws, "AcceptSessionSuggestion", {"suggestion_id": pending})
    assert _view(ws)["session_suggestions"] == []


def test_the_guest_payload_never_carries_suggestions(ws) -> None:
    _stage_replace(ws, 2.0, 4.0, TAKE)
    view = _view(ws)
    assert view["session_suggestions"]
    assert "session_suggestions" not in sanitize_guest_project_view(view)
    assert "session_suggestions" not in sanitize_guest_project_view(
        {"session_suggestions": view["session_suggestions"]}
    )


def test_accept_a_replace_returns_the_service_reply_and_is_one_undo_step(ws) -> None:
    sid = _stage_replace(ws, 2.0, 4.0, TAKE)
    before = _everything(ws)
    out = apply_command(ws, "AcceptSessionSuggestion", {"suggestion_id": sid, "take_index": 0})
    assert out["suggestion"]["status"] == "accepted"
    assert _titles(ws)[-1] == "Added Session 1"
    accepted = _everything(ws)
    HistoryService(ws).undo()
    assert _everything(ws) == before
    HistoryService(ws).redo()
    assert _everything(ws) == accepted


def test_accept_an_insert(minimal_project, sample_wav, tmp_workspace) -> None:
    ws = _seed(minimal_project, sample_wav)
    _seed_timeline(ws)
    room, _guest, _svc, _landed = _stage(ws, INSERT, takes=2)
    sid = f"ss-{room['session_id']}"
    before = _everything(ws)
    out = apply_command(ws, "AcceptSessionSuggestion", {"suggestion_id": sid})
    assert out["suggestion"]["status"] == "accepted"
    assert _suggestion(ws, room["session_id"]).status == "accepted"
    assert _titles(ws)[-1] == "Added Session 1"
    HistoryService(ws).undo()
    assert _everything(ws) == before
    assert _suggestion(ws, room["session_id"]).status == "pending"


def test_a_held_replace_replies_needs_confirmation_then_applies_with_the_override(ws) -> None:
    _words(ws, "guest", ("so", 2.5, 2.8), ("plan", 3.0, 3.4))
    sid = _stage_replace(ws, 2.0, 4.0, TAKE)
    before = _everything(ws)
    held = apply_command(ws, "AcceptSessionSuggestion", {"suggestion_id": sid})
    assert held["needs_confirmation"]["reason"] == "cuts_other_speech"
    assert _everything(ws) == before
    applied = apply_command(
        ws, "AcceptSessionSuggestion", {"suggestion_id": sid, "override_audio_checks": True}
    )
    assert applied["suggestion"]["status"] == "accepted"


def test_accept_refuses_a_suggestion_that_is_not_pending(ws) -> None:
    sid = _stage_replace(ws, 2.0, 4.0, TAKE)
    apply_command(ws, "SkipSessionSuggestion", {"suggestion_id": sid})
    done = _everything(ws)
    with pytest.raises(CodedValueError) as err:
        apply_command(ws, "AcceptSessionSuggestion", {"suggestion_id": sid})
    assert err.value.code == "session_suggestion_not_pending"
    assert _everything(ws) == done


def test_skip_is_one_undo_step(ws) -> None:
    sid = _stage_replace(ws, 2.0, 4.0, TAKE)
    before = _everything(ws)
    out = apply_command(ws, "SkipSessionSuggestion", {"suggestion_id": sid})
    assert out["status"] == "skipped"
    assert _titles(ws)[-1] == "Skipped Session 1"
    HistoryService(ws).undo()
    assert _everything(ws) == before
    assert _view(ws)["session_suggestions"][0]["id"] == sid
    apply_command(ws, "SkipSessionSuggestion", {"suggestion_id": sid})
    with pytest.raises(CodedValueError) as err:
        apply_command(ws, "SkipSessionSuggestion", {"suggestion_id": sid})
    assert err.value.code == "session_suggestion_not_pending"


def test_select_take_shows_in_the_payload_and_undoes(ws) -> None:
    sid = _stage_replace(ws, 2.0, 4.0, {0: [("host", 0.0, 3.0)], 1: [("host", 0.0, 2.0)]})
    apply_command(ws, "SelectSessionTake", {"suggestion_id": sid, "take_index": 0})
    assert _view(ws)["session_suggestions"][0]["selected_take"] == 0
    assert _titles(ws)[-1] == "Chose take 0 for Session 1"
    HistoryService(ws).undo()
    assert _view(ws)["session_suggestions"][0]["selected_take"] is None


def test_the_commands_validate_as_envelopes() -> None:
    body = DOCUMENT_COMMAND_ADAPTER.validate_python(
        {
            "type": "AcceptSessionSuggestion",
            "payload": {"suggestion_id": "ss-1"},
            "client_id": "c1",
            "client_seq": 1,
        }
    )
    assert body.payload.take_index is None
    assert body.payload.override_audio_checks is False


@pytest.mark.parametrize("command", COMMANDS)
def test_only_the_host_decides_a_staged_session(command: str) -> None:
    assert command in HOST_ONLY_DOCUMENT_COMMANDS
    assert command not in EDIT_COMMANDS
    for role in ("editor", "commenter", "viewer"):
        caps = capabilities_for_role(role)
        assert command not in document_command_types_for_caps(caps)
        with pytest.raises(PermissionError) as raised:
            authorize_document_command(caps, command)
        assert raised.value.code == "share_capability_required"


def test_take_count_counts_takes_not_tracks_or_segments(ws) -> None:
    _stage_replace(
        ws,
        2.0,
        4.0,
        {
            0: [("host", 0.0, 3.0), ("guest", 0.0, 3.0), ("host", 3.0, 1.0)],
            1: [("host", 0.0, 2.0), ("guest", 0.0, 2.0)],
        },
        track_ids=["host", "guest"],
    )
    [row] = _view(ws)["session_suggestions"]
    assert (row["take_count"], row["take_indexes"]) == (2, [0, 1])


def test_non_contiguous_take_indexes_are_reported_as_they_are(ws) -> None:
    sid = _stage_replace(ws, 2.0, 4.0, {0: [("host", 0.0, 3.0)], 3: [("host", 0.0, 2.0)]})
    [row] = _view(ws)["session_suggestions"]
    assert (row["take_count"], row["take_indexes"]) == (2, [0, 3])
    apply_command(ws, "SelectSessionTake", {"suggestion_id": sid, "take_index": 3})
    assert _view(ws)["session_suggestions"][0]["selected_take"] == 3


@pytest.mark.parametrize("command", COMMANDS)
def test_an_unknown_suggestion_is_refused(ws, command: str) -> None:
    payload = {"suggestion_id": "ss-nope", "take_index": 0}
    with pytest.raises(KeyError) as err:
        apply_command(ws, command, payload)
    assert err.value.code == "session_suggestion_not_found"


def test_select_refuses_an_unknown_take_and_changes_nothing(ws) -> None:
    sid = _stage_replace(ws, 2.0, 4.0, {0: [("host", 0.0, 3.0)], 1: [("host", 0.0, 2.0)]})
    before = _everything(ws)
    for bad in (2, -1):
        with pytest.raises(CodedValueError) as err:
            apply_command(ws, "SelectSessionTake", {"suggestion_id": sid, "take_index": bad})
        assert err.value.code == "take_not_found"
    assert _everything(ws) == before


def test_select_on_an_insert_is_not_applicable(minimal_project, sample_wav, tmp_workspace) -> None:
    ws = _seed(minimal_project, sample_wav)
    _seed_timeline(ws)
    room, _guest, _svc, _landed = _stage(ws, INSERT, takes=2)
    before = _everything(ws)
    with pytest.raises(CodedValueError) as err:
        apply_command(
            ws,
            "SelectSessionTake",
            {"suggestion_id": f"ss-{room['session_id']}", "take_index": 0},
        )
    assert err.value.code == "take_not_applicable"
    assert _everything(ws) == before


def test_selecting_the_selected_take_writes_no_history_step(ws) -> None:
    sid = _stage_replace(ws, 2.0, 4.0, {0: [("host", 0.0, 3.0)], 1: [("host", 0.0, 2.0)]})
    apply_command(ws, "SelectSessionTake", {"suggestion_id": sid, "take_index": 1})
    steps = _titles(ws)
    before = _everything(ws)
    apply_command(ws, "SelectSessionTake", {"suggestion_id": sid, "take_index": 1})
    assert _titles(ws) == steps
    assert _everything(ws) == before


def test_skip_after_accept_is_refused_and_changes_nothing(ws) -> None:
    sid = _stage_replace(ws, 2.0, 4.0, TAKE)
    apply_command(ws, "AcceptSessionSuggestion", {"suggestion_id": sid})
    done = _everything(ws)
    with pytest.raises(CodedValueError) as err:
        apply_command(ws, "SkipSessionSuggestion", {"suggestion_id": sid})
    assert err.value.code == "session_suggestion_not_pending"
    assert _everything(ws) == done


def test_a_held_accept_writes_no_history_step_and_leaves_the_suggestion_pending(ws) -> None:
    _words(ws, "guest", ("so", 2.5, 2.8), ("plan", 3.0, 3.4))
    sid = _stage_replace(ws, 2.0, 4.0, TAKE)
    before = _everything(ws)
    head = HistoryService(ws).list_entries().head_id
    titles = _titles(ws)
    held = apply_command(ws, "AcceptSessionSuggestion", {"suggestion_id": sid})
    assert "needs_confirmation" in held
    assert HistoryService(ws).list_entries().head_id == head
    assert _titles(ws) == titles
    assert _everything(ws) == before
    assert [s["id"] for s in _view(ws)["session_suggestions"]] == [sid]


def test_take_index_true_is_taken_as_it_is_today(ws) -> None:
    # Pin: pydantic lax mode coerces True to 1 in the payload model, so the service
    # sees the int 1 (its own bool refusal is not reached through the command).
    body = DOCUMENT_COMMAND_ADAPTER.validate_python(
        {
            "type": "AcceptSessionSuggestion",
            "payload": {"suggestion_id": "ss-1", "take_index": True},
            "client_id": "c1",
            "client_seq": 1,
        }
    )
    assert body.payload.take_index == 1
    assert type(body.payload.take_index) is int


def test_cli_accept_session_suggestion_uses_dispatcher_audit_and_preserves_errors(
    ws, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from typer.testing import CliRunner

    from podcast_mcp.cli.main import app as cli_app
    from podcast_mcp.project import store as project_store
    from podcast_mcp.services.document_sync import DocumentSyncService

    sid = _stage_replace(ws, 2.0, 4.0, TAKE)
    project_store.reset_write_counts_for_tests()
    runner = CliRunner()
    with monkeypatch.context() as strict:
        strict.setattr(project_store, "_guard_mode", "strict")
        ok = runner.invoke(
            cli_app,
            ["review", "accept-session-suggestion", "--project", str(ws.path), "--id", sid],
        )
        assert ok.exit_code == 0, ok.output
        assert json.loads(ok.stdout)["suggestion"]["status"] == "accepted"
        assert project_store.write_counts() == {project_store.WriteGrantKind.DISPATCHER.value: 1}

        missing = runner.invoke(
            cli_app,
            ["review", "accept-session-suggestion", "--project", str(ws.path), "--id", "ss-nope"],
        )
        assert missing.exit_code == 1
        assert "session_suggestion_not_found" in missing.stderr

        again = runner.invoke(
            cli_app,
            ["review", "accept-session-suggestion", "--project", str(ws.path), "--id", sid],
        )
        assert again.exit_code == 1
        assert "session_suggestion_not_pending" in again.stderr

    rows = DocumentSyncService.open(ws.path).store.commands_after(0)
    assert [row["type"] for row in rows] == ["AcceptSessionSuggestion"]
    assert rows[0]["role"] == "cli"
    assert rows[0]["audit"]["actor_kind"] == "host_person"
    assert rows[0]["audit"]["outcome"] == "applied"
    saved = ws.reload()
    assert "audio_check_override" not in saved.history.entries[-1].params
    assert all("audio_check_override" not in rec.params for rec in saved.editorial.edit_log)


@pytest.mark.usefixtures("mcp_acts_as_host")
def test_mcp_accept_session_suggestion_uses_dispatcher_and_agent_audit(
    ws, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from podcast_mcp.mcp.tools.review import accept_session_suggestion_tool
    from podcast_mcp.project import store as project_store
    from podcast_mcp.services.document_sync import DocumentSyncService

    sid = _stage_replace(ws, 2.0, 4.0, TAKE)
    project_store.reset_write_counts_for_tests()
    with monkeypatch.context() as strict:
        strict.setattr(project_store, "_guard_mode", "strict")
        raw = accept_session_suggestion_tool(str(ws.path), sid)
    assert json.loads(raw)["suggestion"]["status"] == "accepted"
    assert project_store.write_counts() == {project_store.WriteGrantKind.DISPATCHER.value: 1}
    rows = DocumentSyncService.open(ws.path).store.commands_after(0)
    assert [row["type"] for row in rows] == ["AcceptSessionSuggestion"]
    assert rows[0]["role"] == "agent"
    assert rows[0]["audit"]["actor_kind"] == "host_agent"
    saved = ws.reload()
    assert "audio_check_override" not in saved.history.entries[-1].params
    assert all("audio_check_override" not in rec.params for rec in saved.editorial.edit_log)


def test_cli_accept_session_suggestion_override_stamps_cli_surface(ws) -> None:
    import json

    from typer.testing import CliRunner

    from podcast_mcp.cli.cut_speech import cli_actor
    from podcast_mcp.cli.main import app as cli_app
    from podcast_mcp.edits.audio_check_override import OVERRIDE_PARAM

    _words(ws, "guest", ("so", 2.5, 2.8))
    sid = _stage_replace(ws, 2.0, 4.0, TAKE)
    runner = CliRunner()

    held = runner.invoke(
        cli_app,
        ["review", "accept-session-suggestion", "--project", str(ws.path), "--id", sid],
    )
    assert held.exit_code == 1
    assert "--override-audio-checks" in held.stderr

    applied = runner.invoke(
        cli_app,
        [
            "review",
            "accept-session-suggestion",
            "--project",
            str(ws.path),
            "--id",
            sid,
            "--override-audio-checks",
        ],
    )
    assert applied.exit_code == 0, applied.output
    assert json.loads(applied.stdout)["suggestion"]["status"] == "accepted"

    saved = ws.reload()
    expected = {"kind": "owner_override", "actor": cli_actor(), "surface": "cli"}
    assert saved.editorial.edit_log[-1].params[OVERRIDE_PARAM] == expected
    assert saved.history.entries[-1].params[OVERRIDE_PARAM] == expected


@pytest.mark.usefixtures("mcp_acts_as_host")
def test_mcp_accept_session_suggestion_override_stamps_host_mcp_surface(ws) -> None:
    import json

    from podcast_mcp.edits.audio_check_override import (
        MCP_HOST_ACTOR,
        MCP_HOST_SURFACE,
        OVERRIDE_PARAM,
    )
    from podcast_mcp.mcp.tools.review import accept_session_suggestion_tool

    _words(ws, "guest", ("so", 2.5, 2.8))
    sid = _stage_replace(ws, 2.0, 4.0, TAKE)

    held = json.loads(accept_session_suggestion_tool(str(ws.path), sid))
    assert held["unchanged"] is True
    assert "override_audio_checks=true" in held["needs_confirmation"]["message"]

    applied = json.loads(
        accept_session_suggestion_tool(str(ws.path), sid, override_audio_checks=True)
    )
    assert applied["suggestion"]["status"] == "accepted"

    saved = ws.reload()
    expected = {
        "kind": "owner_override",
        "actor": MCP_HOST_ACTOR,
        "surface": MCP_HOST_SURFACE,
    }
    assert saved.editorial.edit_log[-1].params[OVERRIDE_PARAM] == expected
    assert saved.history.entries[-1].params[OVERRIDE_PARAM] == expected


def test_viewer_accept_session_suggestion_override_keeps_viewer_surface(ws) -> None:
    from podcast_mcp.edits.audio_check_override import OVERRIDE_PARAM
    from podcast_mcp.services.document_sync import DocumentCommand, DocumentSyncService

    _words(ws, "guest", ("so", 2.5, 2.8))
    sid = _stage_replace(ws, 2.0, 4.0, TAKE)
    reply = DocumentSyncService.open(ws.path).submit(
        DocumentCommand(
            type="AcceptSessionSuggestion",
            payload={"suggestion_id": sid, "override_audio_checks": True},
            client_id="viewer-1",
            client_seq=1,
            role="viewer",
        ),
        actor=HOST_PERSON,
    )
    assert reply["ok"] is True

    saved = ws.reload()
    expected = {"kind": "owner_override", "actor": "viewer-1", "surface": "viewer"}
    assert saved.editorial.edit_log[-1].params[OVERRIDE_PARAM] == expected
    assert saved.history.entries[-1].params[OVERRIDE_PARAM] == expected
