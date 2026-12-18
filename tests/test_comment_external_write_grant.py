from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from typer.testing import CliRunner

from podcast_mcp.cli.comment import comment_app
from podcast_mcp.edits.comments import COMMENT_BODY_MAX
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import comments as comment_tools
from podcast_mcp.project.store import (
    WriteGrantKind,
    reset_write_counts_for_tests,
    write_counts,
    write_grant,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import CommentService
from podcast_mcp.services.document_sync import DocumentSyncService

pytestmark = pytest.mark.usefixtures("mcp_acts_as_host")

runner = CliRunner()


class _Registry:
    def __init__(self) -> None:
        self.tools: dict[str, Callable[..., Any]] = {}

    def tool(self) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def keep(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.tools[fn.__name__] = fn
            return fn

        return keep


@pytest.fixture
def tools() -> dict[str, Callable[..., Any]]:
    registry = _Registry()
    comment_tools.register(registry)  # type: ignore[arg-type]
    return registry.tools


@pytest.fixture
def seeded(minimal_project: Path) -> tuple[str, str, str]:
    with write_grant(WriteGrantKind.DISPATCHER):
        comment = CommentService(ProjectWorkspace.open(minimal_project)).add(
            body="seed", author="host", timeline_start=1.0, action_texts=["do"]
        )
    reset_write_counts_for_tests()
    return str(minimal_project), comment.id, comment.action_items[0].id


def _cli(project: str, *args: str) -> dict[str, Any]:
    result = runner.invoke(comment_app, [*args, "--project", project])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def _only_dispatcher_and_journaled(project: str | Path, command_type: str, client_id: str) -> None:
    assert write_counts() == {WriteGrantKind.DISPATCHER.value: 1}
    rows = DocumentSyncService.open(project).store.commands_after(0)
    assert [(r["type"], r["client_id"]) for r in rows] == [(command_type, client_id)]


def test_mcp_add_takes_dispatcher_grant_and_journals(tools, minimal_project: Path) -> None:
    tools["add_comment_tool"](str(minimal_project), "b", "a", 1.0)

    _only_dispatcher_and_journaled(minimal_project, "AddComment", "mcp-agent")


def test_mcp_update_takes_dispatcher_grant_and_journals(tools, seeded) -> None:
    project, cid, _ = seeded

    tools["update_comment_tool"](project, cid, body="new")

    _only_dispatcher_and_journaled(project, "UpdateComment", "mcp-agent")


def test_mcp_resolve_takes_dispatcher_grant_and_journals(tools, seeded) -> None:
    project, cid, _ = seeded

    tools["resolve_comment_tool"](project, cid, "h")

    _only_dispatcher_and_journaled(project, "ResolveComment", "mcp-agent")


def test_mcp_add_action_takes_dispatcher_grant_and_journals(tools, seeded) -> None:
    project, cid, _ = seeded

    tools["add_comment_action_tool"](project, cid, "more")

    _only_dispatcher_and_journaled(project, "AddAction", "mcp-agent")


def test_mcp_reply_takes_dispatcher_grant_and_journals(tools, seeded) -> None:
    project, cid, _ = seeded

    tools["add_comment_reply_tool"](project, cid, "r", "h")

    _only_dispatcher_and_journaled(project, "AddReply", "mcp-agent")


def test_mcp_action_done_takes_dispatcher_grant_and_journals(tools, seeded) -> None:
    project, cid, action = seeded

    tools["set_comment_action_done_tool"](project, cid, action, "h")

    _only_dispatcher_and_journaled(project, "SetActionDone", "mcp-agent")


def test_mcp_delete_takes_dispatcher_grant_and_journals(tools, seeded) -> None:
    project, cid, _ = seeded

    tools["delete_comment_tool"](project, cid)

    _only_dispatcher_and_journaled(project, "DeleteComment", "mcp-agent")


def test_mcp_reads_need_no_grant(tools, seeded) -> None:
    project, cid, _ = seeded

    tools["list_comments_tool"](project)
    tools["get_comment_tool"](project, cid)

    assert write_counts() == {}


def test_cli_add_takes_dispatcher_grant_and_journals(minimal_project: Path) -> None:
    _cli(str(minimal_project), "add", "--body", "b", "--author", "a", "--start", "1")

    _only_dispatcher_and_journaled(minimal_project, "AddComment", "cli")


def test_cli_update_takes_dispatcher_grant_and_journals(seeded) -> None:
    project, cid, _ = seeded

    _cli(project, "update", "--id", cid, "--body", "new")

    _only_dispatcher_and_journaled(project, "UpdateComment", "cli")


def test_cli_add_action_takes_dispatcher_grant_and_journals(seeded) -> None:
    project, cid, _ = seeded

    _cli(project, "add-action", "--id", cid, "--text", "more")

    _only_dispatcher_and_journaled(project, "AddAction", "cli")


def test_cli_reply_takes_dispatcher_grant_and_journals(seeded) -> None:
    project, cid, _ = seeded

    _cli(project, "reply", "--id", cid, "--body", "r", "--author", "h")

    _only_dispatcher_and_journaled(project, "AddReply", "cli")


def test_cli_resolve_takes_dispatcher_grant_and_journals(seeded) -> None:
    project, cid, _ = seeded

    _cli(project, "resolve", "--id", cid, "--by", "h")

    _only_dispatcher_and_journaled(project, "ResolveComment", "cli")


def test_cli_done_takes_dispatcher_grant_and_journals(seeded) -> None:
    project, cid, action = seeded

    _cli(project, "done", "--id", cid, "--action-id", action, "--by", "h")

    _only_dispatcher_and_journaled(project, "SetActionDone", "cli")


def test_cli_delete_takes_dispatcher_grant_and_journals(seeded) -> None:
    project, cid, _ = seeded

    _cli(project, "delete", "--id", cid)

    _only_dispatcher_and_journaled(project, "DeleteComment", "cli")


def test_cli_reads_need_no_grant(seeded) -> None:
    project, cid, _ = seeded

    _cli(project, "list")
    _cli(project, "get", "--id", cid)

    assert write_counts() == {}


@pytest.mark.parametrize(
    "args",
    [
        ["update", "--id", "nope", "--body", "new"],
        ["add-action", "--id", "nope", "--text", "more"],
        ["reply", "--id", "nope", "--body", "r", "--author", "h"],
        ["resolve", "--id", "nope", "--by", "h"],
        ["done", "--id", "nope", "--action-id", "a1", "--by", "h"],
        ["delete", "--id", "nope"],
    ],
)
def test_cli_missing_comment_still_exits_one(seeded, args: list[str]) -> None:
    project, _, _ = seeded

    result = runner.invoke(comment_app, [*args, "--project", project])

    assert result.exit_code == 1
    assert "comment not found: nope" in result.output
    assert write_counts() == {}


@pytest.mark.parametrize(
    "args",
    [
        ["add", "--body", "   ", "--author", "a", "--start", "1"],
        ["add", "--body", "b", "--author", "a", "--start", "5", "--end", "2"],
    ],
)
def test_cli_invalid_inputs_exit_one(minimal_project: Path, args: list[str]) -> None:
    result = runner.invoke(comment_app, [*args, "--project", str(minimal_project)])

    assert result.exit_code == 1
    assert write_counts() == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "extra"),
    [
        ("update_comment_tool", {"body": "new"}),
        ("add_comment_action_tool", {"text": "more"}),
        ("add_comment_reply_tool", {"body": "r", "author": "h"}),
        ("resolve_comment_tool", {"by": "h"}),
        ("set_comment_action_done_tool", {"action_id": "a1", "by": "h"}),
        ("delete_comment_tool", {}),
    ],
)
async def test_mcp_missing_comment_returns_comment_not_found(
    seeded, tool_name: str, extra: dict[str, Any]
) -> None:
    project, _, _ = seeded
    async with Client(mcp_server.mcp) as client:
        result = await client.call_tool(
            tool_name, {"project_path": project, "comment_id": "nope", **extra}
        )

    assert result.is_error
    assert result.structured_content["error_code"] == "comment_not_found"
    assert "comment not found: nope" in result.content[0].text
    assert write_counts() == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("overrides", "expected_code"),
    [
        ({"body": "   "}, "empty_text"),
        ({"timeline_start": 5.0, "timeline_end": 2.0}, "invalid_range"),
    ],
)
async def test_mcp_invalid_add_returns_coded_refusal(
    minimal_project: Path, overrides: dict[str, Any], expected_code: str
) -> None:
    args: dict[str, Any] = {
        "project_path": str(minimal_project),
        "body": "b",
        "author": "a",
        "timeline_start": 1.0,
        **overrides,
    }
    async with Client(mcp_server.mcp) as client:
        result = await client.call_tool("add_comment_tool", args)

    assert result.is_error
    assert result.structured_content["error_code"] == expected_code
    assert write_counts() == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "extra", "expected_kind"),
    [
        ("add_comment_tool", {"author": "a", "timeline_start": 1.0}, "comment"),
        ("update_comment_tool", {}, "comment"),
        ("add_comment_reply_tool", {"author": "h"}, "reply"),
    ],
)
async def test_mcp_body_over_max_returns_text_too_long(
    seeded, tool_name: str, extra: dict[str, Any], expected_kind: str
) -> None:
    project, cid, _ = seeded
    args: dict[str, Any] = {
        "project_path": project,
        "body": "x" * (COMMENT_BODY_MAX + 1),
        **extra,
    }
    if tool_name != "add_comment_tool":
        args["comment_id"] = cid
    async with Client(mcp_server.mcp) as client:
        result = await client.call_tool(tool_name, args)

    assert result.is_error
    assert result.structured_content["error_code"] == "text_too_long"
    assert f"{expected_kind} body exceeds {COMMENT_BODY_MAX} characters" in result.content[0].text
    assert write_counts() == {}


def test_no_registered_comment_tool_uses_legacy_write_grant_wrapper(tools) -> None:
    wrapped = {name for name, fn in tools.items() if hasattr(fn, "__wrapped__")}

    assert wrapped == set()
