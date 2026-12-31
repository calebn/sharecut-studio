"""Tests for split remote MCP schemas, guards, and transcript tool modules."""

from __future__ import annotations

from pathlib import Path

import pytest
from mcp_types.methods import validate_server_result

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import CAP_MCP, CAP_VIEW, ReviewRole
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.remote_mcp.context import (
    RemoteMcpContext,
    clear_remote_mcp_context,
    set_remote_mcp_context,
)
from podcast_mcp.services.remote_mcp.protocol import SUPPORTED_PROTOCOL_VERSIONS
from podcast_mcp.services.remote_mcp.tool_schemas import STATIC_TOOL_SCHEMAS
from podcast_mcp.services.remote_mcp.tools import TOOL_HANDLERS, list_tool_defs, tool_input_schema
from podcast_mcp.services.remote_mcp.tools_guard import (
    fresh_share_row,
    require_live_edit_share,
    require_tool,
)
from podcast_mcp.services.remote_mcp.tools_transcript import (
    guest_transcript_refine_status,
    guest_transcript_vocabulary_get,
)
from podcast_mcp.util.coded_error import CodedPermissionError


def test_remote_mcp_tools_below_size_budget_and_schemas_match() -> None:
    tools_path = (
        Path(__file__).resolve().parents[1] / "src/podcast_mcp/services/remote_mcp/tools.py"
    )
    assert len(tools_path.read_text(encoding="utf-8").splitlines()) <= 800
    for name, schema in STATIC_TOOL_SCHEMAS.items():
        assert name in TOOL_HANDLERS
        assert tool_input_schema(name) == schema


@pytest.mark.parametrize("version", sorted(SUPPORTED_PROTOCOL_VERSIONS))
@pytest.mark.parametrize("role", list(ReviewRole))
def test_each_roles_tool_list_passes_the_mcp_sdk_check(role: ReviewRole, version: str) -> None:
    tools = list_tool_defs(capabilities_for_role(role, with_mcp=True))

    assert tools
    validate_server_result("tools/list", version, {"tools": tools})


def test_tools_guard_helpers_for_context_and_capabilities(minimal_project: Path) -> None:
    row = {"token": "", "capabilities": [CAP_VIEW, CAP_MCP]}
    ws = ProjectWorkspace.open(minimal_project)
    ctx = RemoteMcpContext(
        token="",
        row=row,
        workspace=ws,
        capabilities=[CAP_VIEW, CAP_MCP],
        author="guest-test",
    )
    set_remote_mcp_context(ctx)
    try:
        assert fresh_share_row(ctx) == row
        got_row, got_ws = require_live_edit_share(ctx)
        assert got_row == row
        assert got_ws is ctx.workspace
        require_tool("guest_get_project")
        with pytest.raises(CodedPermissionError, match="share capabilities do not allow tool"):
            require_tool("guest_add_comment")
    finally:
        clear_remote_mcp_context()


def test_transcript_module_handlers_registered_identically() -> None:
    assert TOOL_HANDLERS["guest_transcript_vocabulary_get"] is guest_transcript_vocabulary_get
    assert TOOL_HANDLERS["guest_transcript_refine_status"] is guest_transcript_refine_status
