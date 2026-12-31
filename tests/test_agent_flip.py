from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from mcp.client import Client
from mcp.types import Implementation
from typer.testing import CliRunner

from actors import HOST_AGENT, HOST_PERSON, HTTP_AGENT, NAMED_AGENT
from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.edits.range_target import build_range_target
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import storage as storage_tools
from podcast_mcp.models import Clip, MediaAsset, Track, load_project, save_project
from podcast_mcp.models.actor import acting_as, without_actor
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.models.storage import ProjectStorage
from podcast_mcp.services.document_sync import (
    DocumentCommand,
    DocumentSyncService,
    HeldForHost,
    submit_host_command_result,
    submit_host_document_command,
)
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.util.coded_error import CodedValueError

pytestmark = pytest.mark.agent_review_required

CLAUDE = Implementation(name="claude-code", version="1")


@pytest.fixture
def project(minimal_project: Path) -> Path:
    loaded = load_project(minimal_project)
    loaded.tracks = [Track(id="host", label="host", media=MediaAsset(path="raw/host.wav"))]
    loaded.clips = [
        Clip(id="c1", track_id="host", source_start=0, source_end=5, timeline_start=0),
        Clip(id="c2", track_id="host", source_start=5, source_end=10, timeline_start=5),
    ]
    save_project(loaded)
    return minimal_project


@pytest.fixture
def as_agent() -> Iterator[None]:
    with acting_as(NAMED_AGENT):
        yield


def _command(command_type: str, command_id: str | None = None, **payload: Any) -> DocumentCommand:
    extra = {"command_id": command_id} if command_id else {}
    return DocumentCommand(
        type=command_type,  # type: ignore[arg-type]
        payload=dict(validate_payload(command_type, payload)),
        client_id="agent",
        client_seq=None,
        role="agent",
        **extra,
    )


def _starts(path: Path) -> dict[str, float]:
    return {c.id: c.timeline_start for c in load_project(path).clips}


def _journal(path: Path) -> list[str]:
    return [r["type"] for r in DocumentSyncService.open(path).store.commands_after(0)]


def test_review_required_false_from_agent_still_pends(project: Path, as_agent: None) -> None:
    clips = load_project(project).clips
    submit_host_command_result(
        str(project),
        "StageTimeRangeCut",
        {"track_id": "host", "start": 1.0, "end": 1.5, "review_required": False},
    )
    (edit,) = load_project(project).edit_decisions
    assert (edit.review_required, edit.applied, edit.author) == (True, False, "agent:test")
    assert load_project(project).clips == clips


def test_an_edit_plan_entry_cannot_apply_or_skip_review_for_an_agent(
    project: Path, as_agent: None
) -> None:
    clips = load_project(project).clips
    submit_host_command_result(
        str(project),
        "ApplyEditPlan",
        {
            "edits": [
                {
                    "track_id": "host",
                    "start": 1.0,
                    "end": 1.5,
                    "applied": True,
                    "review_required": False,
                }
            ],
            "review_required": False,
        },
    )
    (edit,) = load_project(project).edit_decisions
    assert (edit.review_required, edit.applied, edit.author) == (True, False, "agent:test")
    assert load_project(project).clips == clips


def test_a_host_person_keeps_the_review_choice(project: Path) -> None:
    submit_host_command_result(
        str(project),
        "StageTimeRangeCut",
        {"track_id": "host", "start": 1.0, "end": 1.5, "review_required": False},
    )
    edits = load_project(project).edit_decisions
    assert all(e.author is None for e in edits)


@pytest.mark.parametrize("command_type", ["ApproveEdits", "ApplySuggestedActions"])
def test_agent_cannot_approve(project: Path, as_agent: None, command_type: str) -> None:
    submit_host_command_result(
        str(project), "StageTimeRangeCut", {"track_id": "host", "start": 1.0, "end": 1.5}
    )
    (edit,) = load_project(project).edit_decisions
    rows = _journal(project)
    with pytest.raises(PermissionError) as raised:
        submit_host_command_result(str(project), command_type, {"ids": [edit.id]})
    assert raised.value.code == "actor_not_permitted"
    assert _journal(project) == rows
    assert [e.id for e in load_project(project).edit_decisions] == [edit.id]


def test_an_agent_naming_a_held_id_in_an_approve_is_refused_loudly(
    project: Path, as_agent: None
) -> None:
    with pytest.raises(HeldForHost) as held:
        submit_host_command_result(
            str(project),
            "MoveClips",
            {"clips": [{"clip_id": "c1", "timeline_start": 2.0, "track_id": "host"}]},
        )
    (held_id,) = held.value.envelope["proposal_ids"]
    with pytest.raises(PermissionError) as raised:
        submit_host_command_result(str(project), "ApproveEdits", {"ids": [held_id]})
    assert raised.value.code == "actor_not_permitted"
    assert [e.id for e in load_project(project).edit_decisions] == [held_id]
    assert _starts(project)["c1"] == 0.0


def test_a_held_call_raises_the_envelope_and_changes_nothing_else(
    project: Path, as_agent: None
) -> None:
    before = _starts(project)
    with pytest.raises(HeldForHost) as held:
        submit_host_command_result(
            str(project),
            "MoveClips",
            {"clips": [{"clip_id": "c1", "timeline_start": 2.0, "track_id": "host"}]},
        )
    envelope = held.value.envelope
    assert envelope["status"] == "pending_host_approval"
    assert len(envelope["proposal_ids"]) == 1
    assert "Nothing changed" in envelope["message"]
    assert _starts(project) == before
    (item,) = load_project(project).edit_decisions
    assert (item.type.value, item.author) == ("command", "agent:test")


def test_the_same_hold_on_a_new_command_id_adds_no_second_item(
    project: Path, as_agent: None
) -> None:
    svc = DocumentSyncService.open(project)
    payload = {"clips": [{"clip_id": "c1", "timeline_start": 2.0, "track_id": "host"}]}
    first = svc.submit(_command("MoveClips", "move-1", **payload), actor=NAMED_AGENT)
    again = svc.submit(_command("MoveClips", "move-2", **payload), actor=NAMED_AGENT)
    assert first["outcome"] == again["outcome"] == "held"
    assert first["proposal_ids"] == again["proposal_ids"]
    assert len(load_project(project).edit_decisions) == 1
    other = svc.submit(
        _command(
            "MoveClips",
            "move-3",
            clips=[{"clip_id": "c1", "timeline_start": 3.0, "track_id": "host"}],
        ),
        actor=NAMED_AGENT,
    )
    assert other["proposal_ids"] != first["proposal_ids"]
    assert len(load_project(project).edit_decisions) == 2


@pytest.mark.parametrize(
    ("command_type", "payload"),
    [
        ("EditSelectedRange", {}),
        ("DeleteClip", {"clip_ids": ["c1"]}),
    ],
)
def test_an_agent_override_of_the_audio_checks_is_refused_on_a_proposal(
    project: Path, as_agent: None, command_type: str, payload: dict[str, Any]
) -> None:
    command = DocumentCommand(
        type=command_type,  # type: ignore[arg-type]
        payload={**payload, "override_audio_checks": True},
        client_id="agent",
        client_seq=None,
        role="agent",
    )
    rows = _journal(project)
    with pytest.raises(PermissionError) as raised:
        DocumentSyncService.open(project).submit(command, actor=NAMED_AGENT)
    assert raised.value.code == "actor_not_permitted"
    assert _journal(project) == rows


def test_an_agent_cannot_withdraw_a_proposal_another_agent_made(project: Path) -> None:
    with acting_as(NAMED_AGENT):
        submit_host_command_result(
            str(project), "StageTimeRangeCut", {"track_id": "host", "start": 1.0, "end": 1.5}
        )
    (edit,) = load_project(project).edit_decisions
    with acting_as(HOST_AGENT), pytest.raises(PermissionError) as unnamed:
        submit_host_command_result(str(project), "RejectEdits", {"ids": [edit.id]})
    assert unnamed.value.code == "actor_not_permitted"
    with acting_as(HTTP_AGENT), pytest.raises(PermissionError):
        submit_host_command_result(str(project), "RejectEdits", {"ids": [edit.id]})
    with acting_as(NAMED_AGENT):
        submit_host_command_result(str(project), "RejectEdits", {"ids": [edit.id]})
    assert load_project(project).edit_decisions == []


def _tool_payload(result: Any) -> dict[str, Any]:
    return json.loads(result.content[0].text)


@pytest.mark.asyncio
async def test_move_clips_over_mcp_waits_for_a_studio_approve(project: Path) -> None:
    before = _starts(project)
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            reply = await client.call_tool(
                "move_clips_tool",
                {
                    "project_path": str(project),
                    "clips": [{"clip_id": "c1", "timeline_start": 2.0, "track_id": "host"}],
                },
            )
    assert reply.is_error is not True
    envelope = _tool_payload(reply)
    assert envelope["status"] == "pending_host_approval"
    assert reply.structured_content == {"result": reply.content[0].text}
    assert _starts(project) == before
    (held_id,) = envelope["proposal_ids"]
    assert [e.id for e in load_project(project).edit_decisions] == [held_id]

    url = f"/api/document/command?path={quote(str(project))}"
    with TestClient(create_app()) as studio:
        approved = studio.post(
            url,
            json={
                "type": "ApproveEdits",
                "payload": {"ids": [held_id]},
                "client_id": "studio-tab",
                "client_seq": 1,
            },
        )
    assert approved.status_code == 200, approved.text
    assert _starts(project)["c1"] == 2.0
    assert load_project(project).edit_decisions == []
    assert load_project(project).history.entries[-1].author == "agent:claude-code"


@pytest.mark.asyncio
async def test_a_retried_held_mcp_call_returns_the_same_envelope(project: Path) -> None:
    arguments = {
        "project_path": str(project),
        "clips": [{"clip_id": "c1", "timeline_start": 2.0, "track_id": "host"}],
    }
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            first = _tool_payload(await client.call_tool("move_clips_tool", arguments))
            second = _tool_payload(await client.call_tool("move_clips_tool", arguments))
    assert first["proposal_ids"] == second["proposal_ids"]
    assert len(load_project(project).edit_decisions) == 1


@pytest.mark.asyncio
async def test_the_mcp_server_no_longer_offers_the_decide_tools_or_review_flags(
    project: Path,
) -> None:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
    assert "approve_edits_tool" not in tools
    assert "apply_suggested_actions_tool" not in tools
    assert "reject_edits_tool" in tools
    for tool in tools.values():
        properties = tool.input_schema.get("properties", {})
        if tool.name == "list_edit_decisions_tool":
            continue
        assert "review_required" not in properties, tool.name
        assert "structural_mode" not in properties, tool.name


def test_a_cli_agent_gets_the_held_line_and_exit_zero(project: Path) -> None:
    payload = json.dumps({"clips": [{"clip_id": "c1", "timeline_start": 2.0, "track_id": "host"}]})
    result = CliRunner().invoke(
        cli_app,
        ["doc", "submit", "MoveClips", "--project", str(project), "--payload", payload],
        env={"PODCAST_NO_STUDIO_HANDOFF": "1", "PODCAST_ACTOR": "agent:cursor"},
    )
    assert result.exit_code == 0, result.output
    assert result.output.startswith("Held for host review:")
    assert _starts(project)["c1"] == 0.0
    (item,) = load_project(project).edit_decisions
    assert item.author == "agent:cursor"


async def _agent_call(tool: str, arguments: dict[str, Any]) -> Any:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            return await client.call_tool(tool, arguments)


def _stage_cut(project: Path) -> str:
    submit_host_command_result(
        str(project), "StageTimeRangeCut", {"track_id": "host", "start": 1.0, "end": 1.5}
    )
    return load_project(project).edit_decisions[0].id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "extra"),
    [
        (
            "resolve_triage_item_tool",
            {"item_id": "edit:none", "action": "reject", "rationale": "x"},
        ),
        ("track_add", {"track_id": "t2", "file_path": "/nonexistent.wav"}),
        ("track_set_media_tool", {"track_id": "host", "file_path": "/nonexistent.wav"}),
        ("decide_grounded_copy_tool", {"accept_ids": ["x"]}),
        ("feed_set", {"field": "channel.title", "value": "x"}),
        ("feed_unset", {"field": "channel.title"}),
        ("kit_apply_tool", {"kit_id": "none"}),
        (
            "join_label_tool",
            {"track_id": "host", "join_sec": 1.0, "verdict": "pass"},
        ),
        (
            "storage_set_mode_tool",
            {"mode": "hybrid", "target": "byo", "byo_profile": "studio", "apply": True},
        ),
        ("storage_release_tool", {"apply": True}),
        ("storage_collect_tool", {"apply": True}),
    ],
)
async def test_host_only_tools_refuse_an_agent(
    project: Path, tool: str, extra: dict[str, Any]
) -> None:
    bytes_before = project.read_bytes()
    rows = _journal(project)
    reply = await _agent_call(tool, {"project_path": str(project), **extra})
    assert reply.is_error is True
    assert "is the host's to run" in reply.content[0].text
    assert project.read_bytes() == bytes_before
    assert _journal(project) == rows
    assert not list(project.parent.rglob("join_labels.jsonl"))


@pytest.mark.asyncio
async def test_a_join_label_is_refused_with_review_off_too(project: Path) -> None:
    loaded = load_project(project)
    loaded.meta.agent_review = "off"
    save_project(loaded)

    reply = await _agent_call(
        "join_label_tool",
        {"project_path": str(project), "track_id": "host", "join_sec": 1.0, "verdict": "pass"},
    )

    assert reply.is_error is True
    assert "is the host's to run" in reply.content[0].text
    assert not list(project.parent.rglob("join_labels.jsonl"))


def test_a_host_join_label_still_writes(project: Path) -> None:
    from unittest.mock import patch

    import join_quality_fixtures
    from podcast_mcp.services.document.timeline import TimelineService

    with (
        patch.object(TimelineService, "join_quality", return_value=join_quality_fixtures.report()),
        without_actor(),
        acting_as(HOST_PERSON),
    ):
        mcp_server.join_label_tool(str(project), join_sec=1.0, verdict="pass", track_id="host")
    assert list(project.parent.rglob("join_labels.jsonl"))


@pytest.mark.asyncio
async def test_an_agent_storage_dry_run_is_allowed_and_writes_nothing(project: Path) -> None:
    bytes_before = project.read_bytes()
    reply = await _agent_call(
        "storage_set_mode_tool",
        {"project_path": str(project), "mode": "hybrid", "target": "byo", "byo_profile": "studio"},
    )
    assert "is the host's to run" not in reply.content[0].text
    assert project.read_bytes() == bytes_before


def test_a_host_storage_apply_still_changes_the_project(project: Path) -> None:
    loaded = load_project(project)
    loaded.storage = ProjectStorage(mode="hybrid", target="byo", byo_profile="studio")
    save_project(loaded)
    with without_actor(), acting_as(HOST_PERSON):
        storage_tools.storage_set_mode_tool(str(project), "local", apply=True)
    assert load_project(project).storage is None


@pytest.mark.asyncio
async def test_an_agent_storage_release_dry_run_is_allowed_and_writes_nothing(
    project: Path,
) -> None:
    bytes_before = project.read_bytes()
    reply = await _agent_call("storage_release_tool", {"project_path": str(project)})
    assert "is the host's to run" not in reply.content[0].text
    assert project.read_bytes() == bytes_before


@pytest.mark.asyncio
async def test_an_agent_cannot_reject_a_host_item_through_triage(project: Path) -> None:
    edit_id = _stage_cut(project)
    reply = await _agent_call(
        "resolve_triage_item_tool",
        {
            "project_path": str(project),
            "item_id": f"edit:{edit_id}",
            "action": "reject",
            "rationale": "looks fine",
            "source": "human",
        },
    )
    assert reply.is_error is True
    assert "is the host's to run" in reply.content[0].text
    assert [e.id for e in load_project(project).edit_decisions] == [edit_id]


@pytest.mark.asyncio
async def test_an_agent_can_still_pin_an_episode_listing_value(project: Path) -> None:
    reply = await _agent_call(
        "feed_set", {"project_path": str(project), "field": "item.intro", "value": "Hello."}
    )
    assert "is the host's to run" not in reply.content[0].text


def _show_files() -> list[Path]:
    from podcast_mcp.feed.show_store import default_directory

    return sorted(default_directory().glob("*.yaml"))


@pytest.mark.asyncio
async def test_an_agent_cannot_create_a_show_through_feed_set(project: Path) -> None:
    bytes_before = project.read_bytes()
    rows = _journal(project)
    reply = await _agent_call(
        "feed_set", {"project_path": str(project), "field": "show", "value": "Brand New Show"}
    )
    assert reply.is_error is True
    assert "host's to do" in reply.content[0].text
    assert _show_files() == []
    assert project.read_bytes() == bytes_before
    assert _journal(project) == rows


@pytest.mark.asyncio
async def test_an_agent_linking_an_existing_show_is_held(project: Path) -> None:
    from podcast_mcp.feed.show_store import ShowStore, default_directory

    ShowStore(default_directory()).create("The Long River", "person")
    files = _show_files()
    reply = await _agent_call(
        "feed_set", {"project_path": str(project), "field": "show", "value": "The Long River"}
    )
    assert reply.is_error is False
    assert "pending_host_approval" in reply.content[0].text
    assert load_project(project).feed.show_id is None
    assert _show_files() == files


def test_a_host_still_creates_and_links_a_new_show(project: Path) -> None:
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document.feed import FeedService

    FeedService(ProjectWorkspace.open(str(project))).set("show", "Brand New Show", "person")
    assert len(_show_files()) == 1
    assert load_project(project).feed.show_id == "brand-new-show"


def test_an_agent_cannot_delete_a_comment_thread_that_holds_another_partys_reply(
    project: Path, as_agent: None
) -> None:
    def comments() -> list[Any]:
        return load_project(project).comments

    submit_host_command_result(
        str(project),
        "AddComment",
        {"body": "mine", "author": "agent:test", "timeline_start": 1.0, "timeline_end": 2.0},
    )
    submit_host_command_result(
        str(project),
        "AddComment",
        {"body": "mine 2", "author": "agent:test", "timeline_start": 3.0, "timeline_end": 4.0},
    )
    first, second = comments()
    submit_host_command_result(str(project), "DeleteComment", {"comment_id": first.id})
    assert [c.id for c in comments()] == [second.id]
    with acting_as(HOST_PERSON):
        submit_host_command_result(
            str(project), "AddReply", {"comment_id": second.id, "body": "ok", "author": "host"}
        )
    rows = _journal(project)
    with pytest.raises(PermissionError) as raised:
        submit_host_command_result(str(project), "DeleteComment", {"comment_id": second.id})
    assert raised.value.code == "actor_not_permitted"
    assert _journal(project) == rows
    (kept,) = comments()
    assert [r.body for r in kept.replies] == ["ok"]


def _exact_range_payload(project: Path) -> dict[str, Any]:
    target = build_range_target(
        load_project(project), [RangeInterval(start=1.0, end=2.0)], ["host"]
    )
    return {"action": "cut", "targets": [target.model_dump(mode="json")]}


def test_an_agent_withdraws_its_own_exact_range_proposal_but_not_the_hosts(
    project: Path,
) -> None:
    payload = _exact_range_payload(project)
    with acting_as(NAMED_AGENT):
        submit_host_command_result(str(project), "EditSelectedRange", payload)
    (mine,) = load_project(project).edit_decisions
    assert mine.exact_range is not None
    with acting_as(NAMED_AGENT):
        submit_host_command_result(str(project), "RejectEdits", {"ids": [mine.id]})
    assert load_project(project).edit_decisions == []


def test_an_agent_cannot_withdraw_a_host_exact_range_proposal(project: Path) -> None:
    submit_host_command_result(
        str(project), "EditSelectedRange", _exact_range_payload(project), intent="propose"
    )
    (theirs,) = load_project(project).edit_decisions
    with acting_as(NAMED_AGENT), pytest.raises(PermissionError) as raised:
        submit_host_command_result(str(project), "RejectEdits", {"ids": [theirs.id]})
    assert raised.value.code == "actor_not_permitted"


_MOVE = {"clips": [{"clip_id": "c1", "timeline_start": 2.0, "track_id": "host"}]}


def _hold(project: Path, command_type: str, payload: dict[str, Any], **kwargs: Any) -> HeldForHost:
    with pytest.raises(HeldForHost) as held:
        submit_host_document_command(str(project), command_type, payload, **kwargs)  # type: ignore[arg-type]
    return held.value


def test_a_named_agent_is_told_how_to_withdraw_and_an_unnamed_one_is_not(project: Path) -> None:
    with acting_as(NAMED_AGENT):
        named = _hold(project, "MoveClips", _MOVE)
    assert "reject_edits_tool" in named.envelope["message"]
    with acting_as(HOST_AGENT):
        unnamed = _hold(
            project, "MoveClips", {"clips": [{**_MOVE["clips"][0], "timeline_start": 3.0}]}
        )
    assert "reject_edits_tool" not in unnamed.envelope["message"]
    assert "only the host can withdraw" in unnamed.envelope["message"]


def test_a_repeated_hold_says_nothing_new_was_queued(project: Path, as_agent: None) -> None:
    payload = {"at_time": 3.0, "duration_sec": 0.5}
    first = _hold(project, "InsertGap", payload)
    again = _hold(project, "InsertGap", payload)
    (first_id,) = first.envelope["proposal_ids"]
    assert "duplicate_of" not in first.envelope
    assert "Do not retry" in first.envelope["message"]
    assert again.envelope["proposal_ids"] == [first_id]
    assert again.envelope["duplicate_of"] == first_id
    assert "nothing new was queued" in again.envelope["message"]
    assert first_id in again.envelope["message"]
    assert len(load_project(project).edit_decisions) == 1


@pytest.mark.parametrize("verdict", ["RejectEdits", "ApproveEdits"])
def test_a_retry_after_the_host_decided_says_so(
    project: Path, as_agent: None, verdict: str
) -> None:
    first = _hold(project, "MoveClips", _MOVE, command_id="move-1")
    (held_id,) = first.envelope["proposal_ids"]
    with acting_as(HOST_PERSON):
        submit_host_command_result(str(project), verdict, {"ids": [held_id]})
    with pytest.raises(CodedValueError) as raised:
        submit_host_document_command(str(project), "MoveClips", _MOVE, command_id="move-1")
    assert raised.value.code == "proposal_already_decided"
