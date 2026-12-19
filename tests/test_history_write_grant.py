"""History MCP tools and CLI commands route through DocumentSyncService under DISPATCHER (#3115)."""

from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from mcp.client import Client
from mcp.server import MCPServer
from pydantic import ValidationError
from typer.testing import CliRunner

from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import history as history_tools
from podcast_mcp.project.history import StaleHistoryError
from podcast_mcp.project.store import (
    WriteGrantKind,
    reset_write_counts_for_tests,
    write_counts,
    write_grant,
    write_guard_mode,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document import TimelineService
from podcast_mcp.services.document.history import HistoryRerenderError
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.capabilities import (
    HOST_ONLY_DOCUMENT_COMMANDS,
    authorize_document_command,
)
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import render_lock_held

pytestmark = pytest.mark.usefixtures("mcp_acts_as_host")

HISTORY_TOOLS_PATH = Path(__file__).resolve().parents[1] / "src/podcast_mcp/mcp/tools/history.py"


def _registered_tools(registrar: Any) -> dict[str, Any]:
    server = MCPServer("check")
    registrar(server)
    return {tool.name: tool.fn for tool in server._tool_manager.list_tools()}


def _journal_rows(project_path: str | Path) -> list[dict[str, Any]]:
    return DocumentSyncService.open(project_path).store.commands_after(0)


@pytest.fixture
def project_path(tmp_path: Path) -> str:
    with write_grant(WriteGrantKind.DISPATCHER):
        path = mcp_server.episode_create(str(tmp_path / "ws"))
    reset_write_counts_for_tests()
    return path


def test_the_guard_is_strict_and_dispatcher_is_the_sole_write_grant() -> None:
    assert write_guard_mode() == "strict"
    assert list(WriteGrantKind) == [WriteGrantKind.DISPATCHER]
    assert not any(member.name.startswith("LEGACY_") for member in WriteGrantKind)
    assert importlib.util.find_spec("podcast_mcp.mcp.tools.agent_notify") is None


def test_no_history_tool_uses_notify_after_mutation() -> None:
    source = HISTORY_TOOLS_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    mutating_sets = [
        {elt.id for elt in node.value.elts if isinstance(elt, ast.Name)}
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "mutating" for t in node.targets)
        and isinstance(node.value, ast.Set)
    ]
    assert mutating_sets == []
    assert "notify_after_mutation" not in source

    tools = _registered_tools(history_tools.register)
    assert len(tools) == 10
    assert {name for name, fn in tools.items() if hasattr(fn, "__wrapped__")} == set()


def _edit(project_path: str, title: str) -> str:
    at_time = float(len(ProjectWorkspace.open(project_path).project.chapters) + 1)
    with write_grant(WriteGrantKind.DISPATCHER):
        TimelineService(ProjectWorkspace.open(project_path)).add_chapter(at_time, title)
    reset_write_counts_for_tests()
    return str(json.loads(mcp_server.history_status_tool(project_path))["head_id"])


def _first_entry_id(project_path: str) -> str:
    return str(json.loads(mcp_server.history_list(project_path))["entries"][0]["id"])


@pytest.mark.asyncio
async def test_mcp_history_tools_use_dispatcher_grant_and_journal_typed_rows(
    project_path: str,
) -> None:
    _edit(project_path, "one")
    head_before_undo = _edit(project_path, "two")
    async with Client(mcp_server.mcp) as client:
        undone = await client.call_tool("history_undo", {"project_path": project_path})
        assert not undone.is_error, undone.content
        undone_data = json.loads(undone.content[0].text)
        assert undone_data["can_redo"] is True
        assert write_counts() == {WriteGrantKind.DISPATCHER.value: 1}

        reset_write_counts_for_tests()
        redone = await client.call_tool(
            "history_redo",
            {
                "project_path": project_path,
                "expected_head_id": undone_data["head_id"],
            },
        )
        assert not redone.is_error, redone.content
        redone_data = json.loads(redone.content[0].text)
        assert redone_data["head_id"] == head_before_undo
        assert write_counts() == {WriteGrantKind.DISPATCHER.value: 1}

        reset_write_counts_for_tests()
        saved = await client.call_tool(
            "history_snapshot_save_tool", {"project_path": project_path, "name": "Both chapters"}
        )
        assert not saved.is_error, saved.content
        assert json.loads(saved.content[0].text)["name"] == "Both chapters"
        assert write_counts() == {WriteGrantKind.DISPATCHER.value: 1}

        reset_write_counts_for_tests()
        went_back = await client.call_tool(
            "history_restore_tool",
            {
                "project_path": project_path,
                "entry_id": _first_entry_id(project_path),
                "expected_head_id": redone_data["head_id"],
            },
        )
        assert not went_back.is_error, went_back.content
        went_back_data = json.loads(went_back.content[0].text)
        assert went_back_data["can_undo"] is True
        assert went_back_data["cleared_undone"] == 0
        assert write_counts() == {WriteGrantKind.DISPATCHER.value: 1}

    rows = _journal_rows(project_path)
    assert [row["type"] for row in rows][-4:] == [
        "UndoHistory",
        "RedoHistory",
        "SaveSnapshot",
        "RestoreHistory",
    ]
    for row in rows[-4:]:
        assert row["client_id"] == "mcp-agent"
        assert row["role"] == "agent"
        assert row["audit"]["actor_kind"] == "host_agent"
        assert row["audit"]["outcome"] == "applied"
        assert row["audit"]["file_before"] != row["audit"]["file_after"]
    assert rows[-4]["payload"]["expected_head_id"] == head_before_undo


def test_mcp_history_stale_head_and_rerender_errors_preserve_types_and_write_nothing(
    project_path: str,
) -> None:
    stale_head = _edit(project_path, "first")
    _edit(project_path, "second")
    rows_before = len(_journal_rows(project_path))

    with pytest.raises(StaleHistoryError) as exc_info:
        mcp_server.history_undo(project_path, expected_head_id=stale_head)
    assert exc_info.value.code == "history_stale"
    with pytest.raises(StaleHistoryError) as restore_exc:
        mcp_server.history_restore_tool(
            project_path, entry_id=_first_entry_id(project_path), expected_head_id=stale_head
        )
    assert restore_exc.value.code == "history_stale"
    assert "go back" in str(restore_exc.value)
    assert write_counts() == {}
    assert len(_journal_rows(project_path)) == rows_before

    with patch(
        "podcast_mcp.services.document.history.rerender_preview",
        side_effect=OSError("render boom"),
    ):
        with pytest.raises(HistoryRerenderError) as rr_exc:
            mcp_server.history_undo(project_path, rerender=True)
    assert rr_exc.value.code == "rerender_failed"


def test_undo_rerender_takes_render_lock_before_commit_lock(
    project_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _edit(project_path, "first")
    _edit(project_path, "second")
    seen: list[bool] = []

    class _Runner:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def run(self, project: Any, *args: Any, **kwargs: Any) -> None:
            seen.append(render_lock_held(project))

        def __getattr__(self, _name: str) -> Any:
            return lambda *args, **kwargs: None

    monkeypatch.setattr("podcast_mcp.services.pipeline.preview.PipelineRunner", _Runner)
    monkeypatch.setattr(
        "podcast_mcp.services.document.history.render_preview_result",
        lambda *a, **k: json.dumps({"stub": "preview"}),
    )

    out = json.loads(mcp_server.history_undo(project_path, rerender=True))
    assert out["can_redo"] is True
    assert out["preview"] == {"stub": "preview"}
    assert seen and all(seen)


HOST_ONLY_HISTORY_COMMANDS = (
    "RestoreHistory",
    "SaveSnapshot",
    "RenameSnapshot",
    "DeleteSnapshot",
    "UndeleteSnapshot",
)


def test_go_back_and_snapshot_commands_are_host_only_and_validate_payloads() -> None:
    for cmd in HOST_ONLY_HISTORY_COMMANDS:
        assert cmd in HOST_ONLY_DOCUMENT_COMMANDS
        for role in ("editor", "commenter", "viewer"):
            with pytest.raises(PermissionError):
                authorize_document_command(capabilities_for_role(role), cmd)
    assert "GotoHistory" not in HOST_ONLY_DOCUMENT_COMMANDS
    assert "RecordHistory" not in HOST_ONLY_DOCUMENT_COMMANDS

    with pytest.raises(CodedValueError) as no_target:
        validate_payload("RestoreHistory", {"target": {}, "expected_head_id": "h"})
    assert no_target.value.code == "invalid_payload"

    with pytest.raises(CodedValueError) as bad_name:
        validate_payload("SaveSnapshot", {"name": ""})
    assert bad_name.value.code == "invalid_payload"

    with pytest.raises(CodedValueError) as long_name:
        validate_payload("SaveSnapshot", {"name": "x" * 81})
    assert long_name.value.code == "invalid_payload"

    assert validate_payload(
        "RestoreHistory", {"target": {"snapshot_id": "s1"}, "expected_head_id": "h"}
    ) == {"target": {"snapshot_id": "s1"}, "expected_head_id": "h"}

    with pytest.raises(ValidationError):
        validate_payload("UndoHistory", {})
    with pytest.raises(ValidationError):
        validate_payload("RedoHistory", {"expected_head_id": None})


def test_cli_history_commands_use_dispatcher_grant_and_journal_typed_rows(
    project_path: str,
) -> None:
    _edit(project_path, "c1")
    _edit(project_path, "c2")
    runner = CliRunner()
    u = runner.invoke(cli_app, ["undo", "--project", project_path])
    assert u.exit_code == 0, u.output
    r = runner.invoke(cli_app, ["redo", "--project", project_path])
    assert r.exit_code == 0, r.output
    s = runner.invoke(
        cli_app, ["history", "snapshot", "save", "--project", project_path, "--name", "Both"]
    )
    assert s.exit_code == 0, s.output
    g = runner.invoke(
        cli_app,
        ["history", "restore", "--project", project_path, "--step", _first_entry_id(project_path)],
    )
    assert g.exit_code == 0, g.output

    counts = write_counts()
    assert counts == {WriteGrantKind.DISPATCHER.value: 4}
    rows = _journal_rows(project_path)
    assert [row["type"] for row in rows][-4:] == [
        "UndoHistory",
        "RedoHistory",
        "SaveSnapshot",
        "RestoreHistory",
    ]
    for row in rows[-4:]:
        assert row["client_id"] == "cli"
        assert row["role"] == "cli"
        assert row["audit"]["actor_kind"] == "host_person"
        assert row["audit"]["outcome"] == "applied"
