from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.types import Implementation
from pydantic import ValidationError

from fixtures.command_samples import OWN_EDIT, build_fixture_project
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import EditDecision, load_project, save_project
from podcast_mcp.models.actor import without_actor
from podcast_mcp.models.agent_policy import AgentReview
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document_sync import submit_host_document_command
from podcast_mcp.services.document_sync.payloads import validate_payload

CLAUDE = Implementation(name="claude-code", version="1")
MINE = "mine"


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_fixture_project(tmp_path_factory.mktemp("expected") / "template")


@pytest.fixture
def cell(template: Path, tmp_path: Path) -> Callable[[AgentReview], Path]:
    def make(review: AgentReview) -> Path:
        target = tmp_path / "cell"
        shutil.copytree(template.parent, target)
        path = target / template.name
        project = load_project(path)
        project.meta.agent_review = review
        project.edit_decisions.append(
            EditDecision(
                id=MINE,
                track_id="c",
                start=12.0,
                end=12.4,
                review_required=True,
                applied=False,
                author="agent:claude-code",
                queued_under="off",
            )
        )
        with write_grant(WriteGrantKind.DISPATCHER):
            save_project(project)
        return path

    return make


def _baseline(path: Path, edit_id: str) -> dict[str, Any]:
    edit = next(e for e in load_project(path).edit_decisions if e.id == edit_id)
    return {
        "track_id": edit.track_id,
        "type": edit.type.value,
        "timebase": edit.timebase or "source",
        "start": edit.start,
        "end": edit.end,
    }


def test_the_payload_requires_the_pending_edit_baseline(
    cell: Callable[[AgentReview], Path],
) -> None:
    path = cell("required")
    bare = {"id": OWN_EDIT, "start": 1.0, "end": 1.4, "snap": False}
    with pytest.raises(ValidationError) as raised:
        validate_payload("UpdatePendingEdit", bare)
    assert "expected" in str(raised.value)
    assert validate_payload("UpdatePendingEdit", {**bare, "expected": _baseline(path, MINE)})[
        "expected"
    ]


def test_a_host_command_without_the_baseline_is_refused_and_changes_nothing(
    cell: Callable[[AgentReview], Path],
) -> None:
    path = cell("required")
    before = path.read_bytes()
    with pytest.raises(ValidationError):
        submit_host_document_command(
            path,
            "UpdatePendingEdit",
            {"id": OWN_EDIT, "start": 1.0, "end": 1.4, "snap": False},
            command_id="no-baseline",
        )
    assert path.read_bytes() == before


async def _tool(path: Path, **arguments: Any) -> Any:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            return await client.call_tool(
                "update_pending_edit_tool",
                {"project_path": str(path), "edit_id": MINE, "snap": False, **arguments},
            )


@pytest.mark.asyncio
@pytest.mark.parametrize("review", ["required", "off"])
async def test_the_tool_requires_the_baseline_at_both_settings(
    cell: Callable[[AgentReview], Path], review: AgentReview
) -> None:
    path = cell(review)
    result = await _tool(path, start=1.0, end=1.4)
    assert result.is_error is True
    assert "expected" in result.content[0].text


@pytest.mark.asyncio
async def test_a_tool_call_with_the_baseline_updates_the_agents_own_pending_edit(
    cell: Callable[[AgentReview], Path],
) -> None:
    path = cell("off")
    expected = _baseline(path, MINE)
    result = await _tool(path, start=12.1, end=12.3, expected=expected)
    assert result.is_error is not True, result
    assert json.loads(result.content[0].text)["operation"] == "update_pending_edit"


@pytest.mark.asyncio
async def test_a_stale_baseline_changes_nothing(cell: Callable[[AgentReview], Path]) -> None:
    path = cell("off")
    stale = {**_baseline(path, MINE), "end": 99.0}
    before = path.read_bytes()
    result = await _tool(path, start=1.0, end=1.4, expected=stale)
    assert result.is_error is True
    assert "pending_edit_changed" in json.dumps(result.structured_content)
    assert path.read_bytes() == before
