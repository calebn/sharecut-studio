from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.types import Implementation

from aligned_share_world import AlignedShareWorld, build_aligned_share_world
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import pipeline as pipeline_tools
from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.actor import without_actor
from podcast_mcp.models.agent_policy import AgentReview
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services import jobs as jobs_module
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    ShareService,
    capabilities_for_role,
    effective_review_version_id,
)
from podcast_mcp.services.jobs.job import Job
from podcast_mcp.services.record import RecordControlService
from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.services.record.service import RecordSessionService, next_record_client_seq
from test_deliver_listen_pin import _record_current_export, _seed_dialogue

CLAUDE = Implementation(name="claude-code", version="1")
BOTH: tuple[AgentReview, ...] = ("required", "off")


def _review(path: Path, review: AgentReview) -> None:
    project = load_project(path)
    project.meta.agent_review = review
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project)


async def _call(path: Path, tool: str, arguments: dict[str, Any]) -> Any:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            return await client.call_tool(tool, {"project_path": str(path), **arguments})


async def _refused(path: Path, tool: str, **arguments: Any) -> None:
    reply = await _call(path, tool, arguments)
    text = reply.content[0].text
    assert reply.is_error, text
    assert reply.structured_content["error_code"] == "actor_not_permitted", text
    assert "Studio" in text and "podcast " not in text


async def _ok(path: Path, tool: str, **arguments: Any) -> None:
    reply = await _call(path, tool, arguments)
    assert not reply.is_error, reply.content[0].text


def _shares(path: Path) -> list[dict[str, Any]]:
    return ShareService(ProjectWorkspace.open(path)).list()


def _ctrl(path: Path) -> RecordControlService:
    return RecordControlService(ProjectWorkspace.open(path))


def _room(path: Path) -> dict[str, Any]:
    snap = _ctrl(path).snapshot()
    keys = ("state", "takes", "room_tone", "guests_see_notes")
    return {k: snap[k] for k in keys}


@pytest.fixture
def room(minimal_project: Path) -> Path:
    ws = ProjectWorkspace.open(minimal_project)
    session_id = ShareService(ws).create_record_room()["session_id"]
    RecordSessionService(ws.project, session_id=session_id).submit(
        RecordCommand.parse(
            command_type="Join",
            payload={"display_name": "Host"},
            client_id="c-p_host",
            role="host",
            participant_id="p_host",
            client_seq=next_record_client_seq(),
        ),
        now_wall_ms=0,
    )
    return minimal_project


@pytest.fixture
def world(tmp_path: Path, tmp_workspace: Path) -> AlignedShareWorld:
    return build_aligned_share_world(
        tmp_path, {"live": capabilities_for_role("viewer")}, unpinned={"live"}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("review", BOTH)
async def test_an_agent_cannot_make_or_end_links(room: Path, review: AgentReview) -> None:
    _review(room, review)
    before = _shares(room)
    session_id = before[0]["session_id"]
    await _refused(room, "create_review_share_tool")
    await _refused(room, "create_review_share_tool", listen=True)
    await _refused(room, "create_record_room_tool")
    await _refused(room, "create_record_room_tool", land_first=True)
    await _refused(room, "revoke_record_room_tool", session_id=session_id)
    assert _shares(room) == before
    assert len(before) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("review", BOTH)
async def test_an_agent_can_pause_a_link_but_not_resume_it(
    world: AlignedShareWorld, review: AgentReview
) -> None:
    _review(world.path, review)
    token = world.tokens["live"]
    await _ok(world.path, "set_review_share_paused_tool", token=token)
    await _refused(world.path, "set_review_share_paused_tool", token=token, paused=False)
    assert [row["paused"] for row in _shares(world.path)] == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("record_start_tool", {}),
        ("record_start_tool", {"quiet_please": True}),
        ("record_start_tool", {"without": ["p_guest"]}),
        ("record_room_tone_tool", {}),
    ],
)
async def test_an_agent_cannot_capture_from_the_lobby_by_default(
    room: Path, tool: str, arguments: dict[str, Any]
) -> None:
    before = _room(room)
    await _refused(room, tool, **arguments)
    assert _room(room) == before


@pytest.mark.asyncio
async def test_an_agent_cannot_resume_a_paused_take_by_default(room: Path) -> None:
    _ctrl(room).start()
    _ctrl(room).pause()
    before = _room(room)
    await _refused(room, "record_resume_tool")
    assert _room(room) == before


@pytest.mark.asyncio
async def test_an_agent_can_mark_pause_and_stop_the_hosts_take(room: Path) -> None:
    await _ok(room, "record_pre_roll_tool", enabled=False)
    _ctrl(room).start()
    await _ok(room, "record_marker_tool")
    await _ok(room, "record_pause_tool")
    assert _room(room)["state"] == "paused"
    await _ok(room, "record_stop_tool")
    assert _room(room)["state"] == "stopped"


@pytest.mark.asyncio
async def test_an_agent_runs_the_take_with_agent_review_off(room: Path) -> None:
    _review(room, "off")
    await _ok(room, "record_room_tone_tool")
    await _ok(room, "record_start_tool")
    await _ok(room, "record_pause_tool")
    await _ok(room, "record_resume_tool")
    assert _room(room)["state"] == "recording"
    await _ok(room, "record_stop_tool")


@pytest.mark.asyncio
async def test_an_agent_can_hide_guest_comments_but_not_show_them_by_default(room: Path) -> None:
    await _refused(room, "record_guests_see_notes_tool", enabled=True)
    assert _room(room)["guests_see_notes"] is False
    _ctrl(room).set_guests_see_notes(True)
    await _ok(room, "record_guests_see_notes_tool", enabled=False)
    assert _room(room)["guests_see_notes"] is False
    _review(room, "off")
    await _ok(room, "record_guests_see_notes_tool", enabled=True)
    assert _room(room)["guests_see_notes"] is True


@pytest.mark.asyncio
async def test_an_agent_cancels_the_hosts_export_only_with_agent_review_off(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = jobs_module.JobManager()
    job = Job(
        id="export-1",
        kind="export",
        status="running",
        project_path=str(minimal_project.resolve()),
    )
    manager._catalog._job = job
    monkeypatch.setattr(pipeline_tools, "current_job_manager", lambda: manager)
    await _refused(minimal_project, "cancel_export_tool")
    assert not job.cancel_requested
    _review(minimal_project, "off")
    await _ok(minimal_project, "cancel_export_tool")
    assert job.cancel_requested


@pytest.mark.asyncio
async def test_an_agent_discards_a_take_only_with_agent_review_off(room: Path) -> None:
    await _ok(room, "record_pre_roll_tool", enabled=False)
    _ctrl(room).start()
    _ctrl(room).stop()
    before = _room(room)
    reply = await _call(room, "record_discard_take_tool", {"take_index": 0})
    assert reply.structured_content["error_code"] == "actor_not_permitted"
    assert "command line" in reply.content[0].text
    assert _room(room) == before
    _review(room, "off")
    await _ok(room, "record_discard_take_tool", take_index=0)
    assert _room(room) != before


@pytest.mark.asyncio
async def test_an_agent_repins_a_listen_link_only_with_agent_review_off(
    minimal_project: Path, sample_wav: Path
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    _seed_dialogue(ws, sample_wav)
    _record_current_export(ws, sample_wav)
    token = ShareService(ws).create_for_host(listen=True)["token"]
    _record_current_export(ws, sample_wav, export_id="exp-2", finished_at="10:55", bytes_salt=b"v2")
    before = _shares(minimal_project)
    await _refused(minimal_project, "update_listen_link_tool", token=token)
    assert _shares(minimal_project) == before
    _review(minimal_project, "off")
    await _ok(minimal_project, "update_listen_link_tool", token=token)
    (after,) = _shares(minimal_project)
    assert after["review_version_id"] != before[0]["review_version_id"]


def _versions(path: Path) -> tuple[list[str], str | None]:
    review = load_project(path).review
    return [v.id for v in review.versions], review.active_version_id


def _served(path: Path) -> str:
    return effective_review_version_id(load_project(path), {"follow_latest": True})


def _edit_review(path: Path, **changes: Any) -> None:
    project = load_project(path)
    for name, value in changes.items():
        setattr(project.review, name, value)
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project)


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", [{}, {"set_active": False}], ids=["active", "inactive"])
async def test_an_agent_cannot_publish_what_links_would_play(
    world: AlignedShareWorld, arguments: dict[str, Any]
) -> None:
    if arguments:
        _edit_review(world.path, active_version_id=None)
    before = _versions(world.path)
    await _refused(world.path, "publish_review_version_tool", label="Agent", **arguments)
    assert _versions(world.path) == before
    _review(world.path, "off")
    await _ok(world.path, "publish_review_version_tool", label="Agent", **arguments)
    assert _served(world.path) == _versions(world.path)[0][-1]


@pytest.mark.asyncio
async def test_an_agent_publishes_an_inactive_version_beside_the_active_one(
    world: AlignedShareWorld,
) -> None:
    served = _served(world.path)
    await _ok(world.path, "publish_review_version_tool", label="Agent", set_active=False)
    assert len(_versions(world.path)[0]) == 2
    assert _served(world.path) == served


@pytest.mark.asyncio
async def test_an_agent_publishes_the_first_version_inactive(world: AlignedShareWorld) -> None:
    _edit_review(world.path, versions=[], active_version_id=None)
    await _ok(world.path, "publish_review_version_tool", label="Agent", set_active=False)
    assert len(_versions(world.path)[0]) == 1


@pytest.mark.asyncio
async def test_a_start_with_no_room_is_refused_before_the_room_is_looked_for(
    minimal_project: Path,
) -> None:
    await _refused(minimal_project, "record_start_tool")
