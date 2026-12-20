from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.types import Implementation

from fixtures.command_samples import OWN_EDIT, build_fixture_project
from hold_support import held_items, host
from pending_baseline import pending_baseline
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import EditDecision, load_project, save_project
from podcast_mcp.models.actor import without_actor
from podcast_mcp.models.agent_policy import AgentReview
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document import EditService
from podcast_mcp.services.document_sync import DocumentSyncService, submit_host_document_command
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.util.coded_error import CodedValueError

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


def test_the_payload_requires_the_pending_edit_baseline(
    cell: Callable[[AgentReview], Path],
) -> None:
    path = cell("required")
    bare = {"id": OWN_EDIT, "start": 1.0, "end": 1.4, "snap": False}
    with pytest.raises(CodedValueError) as raised:
        validate_payload("UpdatePendingEdit", bare)
    assert raised.value.code == "invalid_payload"
    assert "expected" in str(raised.value)
    assert validate_payload(
        "UpdatePendingEdit", {**bare, "expected": pending_baseline(load_project(path), MINE)}
    )["expected"]


def test_a_host_command_without_the_baseline_is_refused_and_changes_nothing(
    cell: Callable[[AgentReview], Path],
) -> None:
    path = cell("required")
    before = path.read_bytes()
    with pytest.raises(CodedValueError) as raised:
        submit_host_document_command(
            path,
            "UpdatePendingEdit",
            {"id": OWN_EDIT, "start": 1.0, "end": 1.4, "snap": False},
            command_id="no-baseline",
        )
    assert raised.value.code == "invalid_payload"
    assert "expected" in str(raised.value)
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
    expected = pending_baseline(load_project(path), MINE)
    result = await _tool(path, start=12.1, end=12.3, expected=expected)
    assert result.is_error is not True, result
    assert json.loads(result.content[0].text)["operation"] == "update_pending_edit"


@pytest.mark.asyncio
async def test_a_stale_baseline_changes_nothing(cell: Callable[[AgentReview], Path]) -> None:
    path = cell("off")
    stale = {**pending_baseline(load_project(path), MINE), "end": 99.0}
    before = path.read_bytes()
    result = await _tool(path, start=1.0, end=1.4, expected=stale)
    assert result.is_error is True
    assert "pending_edit_changed" in json.dumps(result.structured_content)
    assert path.read_bytes() == before


def test_a_held_update_saved_without_a_baseline_stays_with_a_reason(
    cell: Callable[[AgentReview], Path],
) -> None:
    svc = DocumentSyncService.open(cell("required"))
    with write_grant(WriteGrantKind.DISPATCHER):
        held = EditService(svc.ws).propose_command(
            command_type="UpdatePendingEdit",
            payload={"id": MINE, "start": 12.1, "end": 12.3, "snap": False},
            proposed_command_id="legacy-update",
            summary="Held UpdatePendingEdit saved without a baseline",
            overrides_audio_checks=False,
            span=None,
            track_ids=[],
            author="agent:claude-code",
        )
    approved = host(svc, "ApproveEdits", ids=[held.id])
    assert approved["held"][0]["code"] == "invalid_payload"
    assert "expected" in approved["held"][0]["reason"]
    assert [e.id for e in held_items(svc)] == [held.id]
    rejected = host(svc, "RejectEdits", ids=[held.id])
    assert rejected["count"] == 1
    assert held_items(svc) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("review", ["required", "off"])
async def test_the_tool_names_the_missing_baseline_keys(
    cell: Callable[[AgentReview], Path], review: AgentReview
) -> None:
    result = await _tool(
        cell(review),
        start=1.0,
        end=1.4,
        expected={"track_id": "c", "type": "remove", "start": 1.0, "end": 2.0},
    )
    assert result.is_error is True
    assert "expected.timebase" in result.content[0].text
