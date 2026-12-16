from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.test_host_mcp_http import _initialize, _post_mcp, _rpc_payload
from typer.testing import CliRunner

from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models.actor import (
    ACTOR_ENV_VAR,
    DEFAULT_AGENT_SLUG,
    HostAgent,
    HostPerson,
    actor_to_wire,
    cli_actor_from_wire,
)
from podcast_mcp.services.app.studio_host import handoff_env
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.util.coded_error import CodedValueError


def _audit(project: Path) -> list[tuple[str, str, str | None]]:
    rows = DocumentSyncService.open(project).store.commands_after(0)
    return [(r["type"], r["audit"]["actor_kind"], r["role"]) for r in rows if "audit" in r]


def test_mcp_tool_call_stamps_the_agent_in_the_audit_row(minimal_project: Path) -> None:
    asyncio.run(
        mcp_server.mcp.call_tool(
            "add_comment_tool",
            {"project_path": str(minimal_project), "body": "b", "author": "a", "timeline_start": 1},
        )
    )
    assert _audit(minimal_project) == [("AddComment", "host_agent", "agent")]


def test_studio_mcp_route_stamps_the_agent_in_the_audit_row(minimal_project: Path) -> None:
    with TestClient(create_app(served_project=minimal_project)) as client:
        _initialize(client)
        called = _post_mcp(
            client,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "add_comment_tool",
                    "arguments": {"body": "b", "author": "a", "timeline_start": 1},
                },
            },
        )
        assert _rpc_payload(called)["result"].get("isError") is not True
    assert _audit(minimal_project) == [("AddComment", "host_agent", "agent")]


def _cli_comment(project: Path, env: dict[str, str] | None = None) -> Any:
    return CliRunner().invoke(
        cli_app,
        [
            "comment",
            "add",
            "--project",
            str(project),
            "--body",
            "b",
            "--author",
            "a",
            "--start",
            "1",
        ],
        env={"PODCAST_NO_STUDIO_HANDOFF": "1", **(env or {})},
    )


def test_cli_runs_as_the_host_person(minimal_project: Path) -> None:
    result = _cli_comment(minimal_project)
    assert result.exit_code == 0, result.output
    assert _audit(minimal_project) == [("AddComment", "host_person", "cli")]


@pytest.mark.parametrize("value", ["agent", "agent:claude-code"])
def test_podcast_actor_agent_lowers_the_cli_to_a_host_agent(
    minimal_project: Path, value: str
) -> None:
    result = _cli_comment(minimal_project, {ACTOR_ENV_VAR: value})
    assert result.exit_code == 0, result.output
    assert _audit(minimal_project) == [("AddComment", "host_agent", "agent")]


@pytest.mark.parametrize("value", ["root", "person", "guest", "system"])
def test_podcast_actor_cannot_name_anything_else(minimal_project: Path, value: str) -> None:
    result = _cli_comment(minimal_project, {ACTOR_ENV_VAR: value})
    assert result.exit_code == 1
    assert "actor_unknown" in result.output
    assert _audit(minimal_project) == []


def test_host_actor_wire_names_round_trip() -> None:
    for actor in (HostPerson("cli", "c"), HostAgent(DEFAULT_AGENT_SLUG, "c")):
        assert cli_actor_from_wire(actor_to_wire(actor), client_id="c") == actor
    assert actor_to_wire(HostAgent(DEFAULT_AGENT_SLUG, "c")) == "agent:agent"
    with pytest.raises(CodedValueError) as refused:
        cli_actor_from_wire("system", client_id="c")
    assert refused.value.code == "actor_unknown"


def test_the_handoff_forwards_who_not_the_environment() -> None:
    forwarded = handoff_env({ACTOR_ENV_VAR: "agent", "PODCAST_BATCH": "1"})
    assert forwarded == {"PODCAST_BATCH": "1"}
