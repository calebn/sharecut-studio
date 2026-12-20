from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.types import Implementation

from fixtures.command_samples import build_fixture_project
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.actor import without_actor
from podcast_mcp.models.agent_policy import AgentReview
from podcast_mcp.project.store import WriteGrantKind, write_grant

CLAUDE = Implementation(name="claude-code", version="1")

CALLS: dict[str, dict[str, Any]] = {
    "cut_time_range_tool": {"track_id": "c", "start": 5.0, "end": 5.4, "use_inaudible_opt": False},
    "cut_text_match_tool": {"query": "welcome", "track_id": "a", "use_inaudible_opt": False},
    "cut_utterance_tool": {"utterance_index": 0, "use_inaudible_opt": False},
    "cut_words_tool": {
        "track_id": "a",
        "start_word_index": 2,
        "end_word_index": 3,
        "use_inaudible_opt": False,
    },
}


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_fixture_project(tmp_path_factory.mktemp("cuts") / "template")


@pytest.fixture
def cell(template: Path, tmp_path: Path) -> Callable[[AgentReview], Path]:
    def make(review: AgentReview) -> Path:
        target = tmp_path / "cell"
        shutil.copytree(template.parent, target)
        path = target / template.name
        project = load_project(path)
        project.meta.agent_review = review
        project.transcript_data.per_track = [
            t for t in project.transcript_data.per_track if t.track_id == "a"
        ]
        with write_grant(WriteGrantKind.DISPATCHER):
            save_project(project)
        return path

    return make


async def _call(path: Path, tool: str) -> Any:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            result = await client.call_tool(tool, {"project_path": str(path), **CALLS[tool]})
    assert result.is_error is not True, result
    return json.loads(result.content[0].text)


def _reply(body: Any) -> dict[str, Any]:
    return body if isinstance(body, dict) else {"edits": body}


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", sorted(CALLS))
async def test_a_cut_tool_says_the_edit_waits_for_the_host_at_required(
    cell: Callable[[AgentReview], Path], tool: str
) -> None:
    path = cell("required")
    reply = _reply(await _call(path, tool))
    assert reply["status"] == "pending_host_approval"
    pending = {e.id for e in load_project(path).edit_decisions if not e.applied}
    assert reply["edit_ids"] and set(reply["edit_ids"]) <= pending


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", sorted(CALLS))
async def test_a_cut_tool_says_the_edit_applied_when_the_host_let_assistants_apply(
    cell: Callable[[AgentReview], Path], tool: str
) -> None:
    path = cell("off")
    before = {e.id for e in load_project(path).edit_decisions}
    reply = _reply(await _call(path, tool))
    assert reply["status"] == "applied"
    assert reply["edit_ids"]
    after = load_project(path)
    assert not {e.id for e in after.edit_decisions} - before
    assert after.history.entries[-1].author == "agent:claude-code"


@pytest.mark.asyncio
async def test_the_cut_replies_keep_their_existing_keys(
    cell: Callable[[AgentReview], Path],
) -> None:
    path = cell("required")
    time_range = await _call(path, "cut_time_range_tool")
    assert {"track_id", "start", "end"} <= set(time_range)
    words = await _call(path, "cut_words_tool")
    assert {"operation", "track_id", "start_word_index", "end_word_index"} <= set(words)
    match = _reply(await _call(path, "cut_text_match_tool"))
    assert match["edits"] and match["edits"][0]["reason"].startswith("nl:match")
    utterance = await _call(path, "cut_utterance_tool")
    assert {"operation", "utterance_index"} <= set(utterance)
