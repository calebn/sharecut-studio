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
    "cut_text_match_tool": {"query": "the show today", "track_id": "a", "use_inaudible_opt": False},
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


async def _send(
    path: Path, tool: str, arguments: dict[str, Any], client_info: Implementation
) -> Any:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=client_info) as client:
            result = await client.call_tool(tool, {"project_path": str(path), **arguments})
    assert result.is_error is not True, result
    return json.loads(result.content[0].text)


async def _call(path: Path, tool: str) -> Any:
    return await _send(path, tool, CALLS[tool], CLAUDE)


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", sorted(CALLS))
async def test_a_cut_tool_says_the_edit_waits_for_the_host_at_required(
    cell: Callable[[AgentReview], Path], tool: str
) -> None:
    path = cell("required")
    reply = await _call(path, tool)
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
    reply = await _call(path, tool)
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
    match = await _call(path, "cut_text_match_tool")
    assert match["edits"] and match["edits"][0]["reason"].startswith("nl:match")
    utterance = await _call(path, "cut_utterance_tool")
    assert {"operation", "utterance_index"} <= set(utterance)


AUDITION = {"track_id": "c", "start": 5.0, "end": 5.4, "use_inaudible_opt": False}
ADJACENT = {"track_id": "c", "start": 5.3, "end": 5.8, "use_inaudible_opt": False}


@pytest.mark.asyncio
@pytest.mark.parametrize("client_info", [CLAUDE, Implementation(name="", version="1")])
async def test_a_cut_that_merges_into_an_audition_item_leaves_it_waiting_at_off(
    cell: Callable[[AgentReview], Path], client_info: Implementation
) -> None:
    path = cell("off")
    staged = await _send(
        path,
        "submit_document_command_tool",
        {
            "command_type": "StageTimeRangeCut",
            "payload": {**AUDITION, "review_required": True},
        },
        client_info,
    )
    (staged_id,) = staged["result"]["edit_ids"]
    reply = await _send(path, "cut_time_range_tool", ADJACENT, client_info)
    assert reply["status"] == "pending_host_approval"
    assert reply["edit_ids"] == [staged_id]
    after = load_project(path)
    (item,) = [e for e in after.edit_decisions if e.id == staged_id]
    assert item.applied is False
    assert not any(staged_id in r.decision_ids for r in after.editorial.edit_log)


@pytest.mark.asyncio
async def test_a_cut_that_absorbs_an_audition_item_does_not_apply_it_at_off(
    cell: Callable[[AgentReview], Path],
) -> None:
    path = cell("off")
    staged = await _send(
        path,
        "submit_document_command_tool",
        {
            "command_type": "StageTimeRangeCut",
            "payload": {
                "track_id": "c",
                "start": 5.3,
                "end": 5.8,
                "use_inaudible_opt": False,
                "review_required": True,
            },
        },
        CLAUDE,
    )
    (staged_id,) = staged["result"]["edit_ids"]
    earlier = {"track_id": "c", "start": 5.0, "end": 5.4, "use_inaudible_opt": False}
    reply = await _send(path, "cut_time_range_tool", earlier, CLAUDE)
    assert reply["status"] == "pending_host_approval"
    after = load_project(path)
    assert not any(e.applied for e in after.edit_decisions)
    assert not after.editorial.edit_log or all(
        staged_id not in r.decision_ids for r in after.editorial.edit_log
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("review", "applied"), [("off", True), ("required", False)])
async def test_text_match_rows_say_whether_each_cut_applied(
    cell: Callable[[AgentReview], Path], review: AgentReview, applied: bool
) -> None:
    reply = await _call(cell(review), "cut_text_match_tool")
    assert reply["edits"][0]["applied"] is applied
    assert reply["status"] == ("applied" if applied else "pending_host_approval")


@pytest.mark.asyncio
@pytest.mark.parametrize("review", ["required", "off"])
async def test_a_text_match_with_no_match_replies_unchanged(
    cell: Callable[[AgentReview], Path], review: AgentReview
) -> None:
    reply = await _send(
        cell(review),
        "cut_text_match_tool",
        {"query": "zzzzqqq", "use_inaudible_opt": False},
        CLAUDE,
    )
    assert reply == {"edits": [], "unchanged": True}


async def _refused(path: Path, tool: str, arguments: dict[str, Any]) -> tuple[str, str]:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            result = await client.call_tool(tool, {"project_path": str(path), **arguments})
    assert result.is_error is True, result
    return result.structured_content["error_code"], result.structured_content["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("review", ["required", "off"])
@pytest.mark.parametrize("tool", ["cut_utterance_tool", "cut_words_tool"])
async def test_a_cut_by_index_is_refused_when_other_words_are_there_now(
    cell: Callable[[AgentReview], Path], tool: str, review: AgentReview
) -> None:
    path = cell(review)
    before = path.read_bytes()
    code, _ = await _refused(path, tool, {**CALLS[tool], "expected_text": "other words"})
    assert code == "transcript_changed"
    assert path.read_bytes() == before
    text = (await _call(path, tool))["text"]
    assert text
    path.write_bytes(before)
    again = await _send(path, tool, {**CALLS[tool], "expected_text": text}, CLAUDE)
    assert again["text"] == text


@pytest.mark.asyncio
async def test_a_reject_names_the_ids_it_could_not_reject(
    cell: Callable[[AgentReview], Path],
) -> None:
    path = cell("required")
    theirs = [e.id for e in load_project(path).edit_decisions][:1]
    mine = (await _call(path, "cut_time_range_tool"))["edit_ids"]
    assert theirs
    code, message = await _refused(path, "reject_edits_tool", {"ids": [*mine, *theirs]})
    assert (code, theirs[0] in message, mine[0] in message) == ("actor_not_permitted", True, False)
    code, message = await _refused(path, "reject_edits_tool", {"ids": ["zzz"]})
    assert (code, "zzz" in message) == ("edit_not_found", True)
    reply = await _send(path, "reject_edits_tool", {"ids": [*mine, "zzz"]}, CLAUDE)
    assert reply["rejected_count"] == 1
    assert (reply["rejected_ids"], reply["unknown_ids"]) == (mine, ["zzz"])


@pytest.mark.asyncio
async def test_a_plan_names_the_entry_that_cannot_be_cut(
    cell: Callable[[AgentReview], Path],
) -> None:
    path = cell("required")
    before = path.read_bytes()
    good = {"track_id": "c", "start": 5.0, "end": 5.4}
    for bad, code, why in (
        ({**good, "track_id": "nope"}, "track_not_found", "unknown track_id: 'nope'"),
        ({**good, "start": 9000, "end": 9001}, "range_outside_recording", "9000 to 9001 is not"),
    ):
        got, message = await _refused(path, "apply_edit_plan_tool", {"edits": [good, bad]})
        assert got == code
        assert message.startswith("Entry 2 of 2 (") and why in message
    assert path.read_bytes() == before
    overlap = {"edits": [good, {**good, "start": 5.2, "end": 5.6}], "use_inaudible_opt": False}
    reply = await _send(path, "apply_edit_plan_tool", overlap, CLAUDE)
    assert (reply["entries_added"], len(reply["edit_ids"])) == (1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "corrections", "named"),
    [
        (
            "apply_transcript_cleanup_tool",
            {"word": [{"word_index": 1, "text": "x"}]},
            "words, phrases or both",
        ),
        ("apply_transcript_cleanup_tool", {}, "words, phrases or both"),
        ("apply_transcript_cleanup_tool", {"words": [{"word_index": 1}]}, "words.0.text"),
        ("verify_transcript_tool", [{"word_index": 1, "txt": "x"}], "corrections.0.text"),
        (
            "verify_transcript_tool",
            [{"word_index": 1, "text": "x", "source": "take2"}],
            "corrections.0.source",
        ),
    ],
)
async def test_corrections_in_the_wrong_shape_say_what_is_wrong(
    cell: Callable[[AgentReview], Path], tool: str, corrections: Any, named: str
) -> None:
    arguments = {"track_id": "a", "corrections": corrections}
    code, message = await _refused(cell("required"), tool, arguments)
    assert code == "invalid_payload"
    assert named in message
