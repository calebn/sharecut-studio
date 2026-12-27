"""The active review version, approval clears and recording tracks wait for the host."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.types import Implementation

from aligned_share_world import build_aligned_share_world
from fixtures.command_samples import REVIEW_VERSION, build_fixture_project
from hold_support import held_items, host, open_cell
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools.document import submit_document_command_tool
from podcast_mcp.models import EpisodeProject, ReviewMixVersion, load_project, save_project
from podcast_mcp.models.actor import without_actor
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    LiveApprovalService,
    capabilities_for_role,
)
from podcast_mcp.services.collaboration.guest_scope import HOST_ONLY_COMMANDS
from podcast_mcp.services.collaboration.live_approval_store import open_approval_store
from podcast_mcp.services.collaboration.share_sanitize import (
    sanitize_guest_document_event,
    sanitize_guest_project_view,
)
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.record.control import RecordControlService
from podcast_mcp.services.session_sync import get_hub
from podcast_mcp.util.coded_error import CodedValueError
from test_record_returning_people import INSERT, _room, _seed, _tracks

CLAUDE = Implementation(name="claude-code", version="1")


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_fixture_project(tmp_path_factory.mktemp("heldreview") / "template")


@pytest.fixture
def svc(template: Path, tmp_path: Path) -> DocumentSyncService:
    service = open_cell(template, tmp_path)
    _edit(Path(service.ws.path), lambda p: p.review.versions.append(_version("v2")))
    return service


def _version(version_id: str) -> ReviewMixVersion:
    return ReviewMixVersion(
        id=version_id,
        label=f"Mix {version_id}",
        created_at="2026-01-02T00:00:00Z",
        audio_relpath=f"artifacts/review/{version_id}.wav",
    )


def _edit(path: Path, change: Callable[[EpisodeProject], object]) -> None:
    project = load_project(path)
    change(project)
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project)


def _approve_as(path: Path, share_id: str, name: str, at: str = "2026-01-01T00:00:00Z") -> None:
    store = open_approval_store(load_project(path))
    assert store is not None
    store.upsert(
        share_id=share_id,
        reviewer_label=name,
        reviewer_role="commenter",
        approved_edit_head_id="h",
        approved_audio_digest="d",
        approved_at=at,
    )


def _approvers(path: Path) -> list[str]:
    ws = ProjectWorkspace.open(path)
    return sorted(row["reviewer"] for row in LiveApprovalService.active_approvals(ws))


async def _call(path: Path, tool: str, **arguments: Any) -> dict[str, Any]:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            reply = await client.call_tool(tool, {"project_path": str(path), **arguments})
    assert not reply.is_error, reply.content
    return json.loads(reply.content[0].text)


def _state(path: Path) -> tuple[str | None, list[str]]:
    return load_project(path).review.active_version_id, _approvers(path)


def _steps(path: Path) -> int:
    return len(load_project(path).history.entries)


TOOLS = {
    "version": ("set_active_review_version_tool", {"version_id": "v2"}),
    "approval": ("clear_review_approval_tool", {}),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(TOOLS))
async def test_an_agent_call_waits_and_approval_applies_it_once_without_a_history_step(
    svc: DocumentSyncService, name: str
) -> None:
    path = Path(svc.ws.path)
    _approve_as(path, "sh_dana", "Dana")
    before = _state(path)
    tool, arguments = TOOLS[name]

    reply = await _call(path, tool, **arguments)

    assert reply["status"] == "pending_host_approval"
    (item_id,) = reply["proposal_ids"]
    assert _state(path) == before
    steps = _steps(path)
    svc.ws.reload()
    host(svc, "ApproveEdits", ids=[item_id])
    assert _state(path) == (("v2", ["Dana"]) if name == "version" else (REVIEW_VERSION, []))
    assert _steps(path) == steps
    svc.ws.reload()
    assert held_items(svc) == []
    (record,) = svc.ws.project.editorial.edit_log
    assert record.params["author"] == "agent:claude-code"


@pytest.mark.asyncio
async def test_with_agent_review_off_both_apply_at_once_with_the_same_reply_keys(
    svc: DocumentSyncService,
) -> None:
    path = Path(svc.ws.path)
    _edit(path, lambda p: setattr(p.meta, "agent_review", "off"))
    _approve_as(path, "sh_dana", "Dana")
    steps = _steps(path)

    version = await _call(path, "set_active_review_version_tool", version_id="v2")
    cleared = await _call(path, "clear_review_approval_tool")

    assert version == {"active_version_id": "v2"}
    assert cleared["cleared"] == 1
    assert set(cleared) == {
        *LiveApprovalService.host_status(ProjectWorkspace.open(path)),
        "cleared",
    }
    assert _state(path) == ("v2", [])
    assert _steps(path) == steps


@pytest.mark.asyncio
async def test_calls_that_would_change_nothing_queue_nothing(svc: DocumentSyncService) -> None:
    path = Path(svc.ws.path)

    version = await _call(path, "set_active_review_version_tool", version_id=REVIEW_VERSION)
    cleared = await _call(path, "clear_review_approval_tool", share_id="sh_nobody")

    assert version == {"active_version_id": REVIEW_VERSION}
    assert cleared["cleared"] == 0
    svc.ws.reload()
    assert held_items(svc) == []


@pytest.mark.parametrize(
    ("arguments", "change"),
    [
        ({"version_id": "v2"}, lambda p: setattr(p.review, "active_version_id", None)),
        ({"version_id": None}, lambda p: p.review.versions.append(_version("v3"))),
    ],
    ids=["active-choice-moved", "newest-moved"],
)
@pytest.mark.asyncio
async def test_a_version_item_is_refused_once_what_links_play_changed(
    svc: DocumentSyncService,
    arguments: dict[str, Any],
    change: Callable[[EpisodeProject], object],
) -> None:
    path = Path(svc.ws.path)
    (item_id,) = (await _call(path, "set_active_review_version_tool", **arguments))["proposal_ids"]
    _edit(path, change)
    before = _state(path)
    svc.ws.reload()

    result = host(svc, "ApproveEdits", ids=[item_id])

    assert [h["code"] for h in result["held"]] == ["review_version_changed"]
    assert _state(path) == before
    svc.ws.reload()
    assert [item.id for item in held_items(svc)] == [item_id]


@pytest.mark.asyncio
async def test_a_reviewer_approving_again_keeps_every_approval(svc: DocumentSyncService) -> None:
    path = Path(svc.ws.path)
    _approve_as(path, "sh_dana", "Dana")
    _approve_as(path, "sh_sam", "Sam")
    (item_id,) = (await _call(path, "clear_review_approval_tool"))["proposal_ids"]
    _approve_as(path, "sh_sam", "Sam", at="2026-01-03T00:00:00Z")
    svc.ws.reload()

    result = host(svc, "ApproveEdits", ids=[item_id])

    assert [h["code"] for h in result["held"]] == ["review_approval_changed"]
    assert _approvers(path) == ["Dana", "Sam"]


@pytest.mark.asyncio
async def test_an_approval_given_after_the_hold_survives_the_clear(
    svc: DocumentSyncService,
) -> None:
    path = Path(svc.ws.path)
    _approve_as(path, "sh_dana", "Dana")
    (item_id,) = (await _call(path, "clear_review_approval_tool"))["proposal_ids"]
    _approve_as(path, "sh_sam", "Sam")
    svc.ws.reload()

    host(svc, "ApproveEdits", ids=[item_id])

    assert _approvers(path) == ["Sam"]


@pytest.mark.asyncio
async def test_undo_leaves_the_chosen_version_alone(svc: DocumentSyncService) -> None:
    path = Path(svc.ws.path)
    (item_id,) = (await _call(path, "set_active_review_version_tool", version_id="v2"))[
        "proposal_ids"
    ]
    svc.ws.reload()
    host(svc, "ApproveEdits", ids=[item_id])
    svc.ws.reload()

    host(svc, "UndoHistory", expected_head_id=svc.ws.project.history.head_id())

    assert load_project(path).review.active_version_id == "v2"


@pytest.mark.asyncio
async def test_the_card_tells_two_versions_with_one_name_apart(svc: DocumentSyncService) -> None:
    path = Path(svc.ws.path)
    _edit(path, lambda p: [setattr(v, "label", "Same") for v in p.review.versions])

    await _call(path, "set_active_review_version_tool", version_id="v2")

    svc.ws.reload()
    (item,) = held_items(svc)
    assert item.reason == (
        'Play another version named "Same" (v2) on review links that follow the latest version '
        '(now "Same")'
    )


@pytest.mark.asyncio
async def test_an_approved_clear_tells_open_studio_tabs(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = Path(svc.ws.path)
    _approve_as(path, "sh_dana", "Dana")
    (item_id,) = (await _call(path, "clear_review_approval_tool"))["proposal_ids"]
    sent: list[object] = []
    monkeypatch.setattr(get_hub(), "publish", lambda _key, event: sent.append(event["type"]))
    svc.ws.reload()

    host(svc, "ApproveEdits", ids=[item_id])

    assert "ReviewApprovalChanged" in sent


def _view_text(value: object) -> str:
    return json.dumps(value)


@pytest.mark.asyncio
async def test_another_reviewer_never_reads_whose_approval_was_cleared(tmp_path: Path) -> None:
    commenter = capabilities_for_role("commenter")
    world = build_aligned_share_world(
        tmp_path,
        {"dana": commenter, "sam": capabilities_for_role("editor", with_mcp=True)},
        unpinned={"sam"},
    )
    approved = world.client.post(
        f"/api/review/{world.tokens['dana']}/approval", json={"reviewer_name": "Dana Quill"}
    )
    assert approved.status_code == 200, approved.text
    (item_id,) = (await _call(world.path, "clear_review_approval_tool"))["proposal_ids"]
    svc = DocumentSyncService.open(world.path)

    host(svc, "ApproveEdits", ids=[item_id])

    view = world.client.get(f"/api/review/{world.tokens['sam']}/daw/project").json()
    listed = world.client.post(
        f"/mcp/{world.tokens['sam']}/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "guest_list_applied_edits", "arguments": {}},
        },
    )
    assert "Edited by host" in _view_text(view["applied_edits"])
    assert "Dana Quill" not in _view_text(view)
    assert "Edited by host" in listed.text
    assert "Dana Quill" not in listed.text
    (record,) = load_project(world.path).editorial.edit_log
    assert "Dana Quill" in str(record.reason)


@pytest.mark.parametrize("command_type", sorted(HOST_ONLY_COMMANDS))
def test_the_generic_tool_cannot_queue_these_with_made_up_names(
    svc: DocumentSyncService, command_type: str
) -> None:
    with pytest.raises(CodedValueError) as refused:
        submit_document_command_tool(str(svc.ws.path), command_type, {})

    assert refused.value.code == "document_command_not_generic"
    assert held_items(svc) == []


@dataclass
class Room:
    path: Path
    pid: str
    ava_track: str


def _ben_room(minimal_project: Path, sample_wav: Path, *, staged: bool) -> Room:
    ws = _seed(minimal_project, sample_wav)
    _room(ws, ["Ava"], land=True)
    _, [pid] = _room(ws, ["Ben"], target=INSERT, land=staged)
    (ava_track,) = [track for track, label in _tracks(ws).items() if label == "Ava"]
    return Room(minimal_project, pid, ava_track)


def _ben(room: Room) -> dict[str, Any]:
    ctrl = RecordControlService(ProjectWorkspace.open(room.path))
    (row,) = [m for m in ctrl.track_service().matches() if m["participant_id"] == room.pid]
    return row


async def _assign(room: Room, track: str) -> dict[str, Any]:
    return await _call(room.path, "record_assign_track_tool", participant_id=room.pid, track=track)


def _host_approves(room: Room, item_id: str) -> dict[str, Any]:
    return host(DocumentSyncService.open(room.path), "ApproveEdits", ids=[item_id])


@pytest.mark.asyncio
@pytest.mark.parametrize("staged", [True, False], ids=["staged", "not-landed"])
async def test_a_track_move_waits_and_steps_history_only_once_takes_are_staged(
    minimal_project: Path, sample_wav: Path, staged: bool
) -> None:
    room = _ben_room(minimal_project, sample_wav, staged=staged)
    before = _ben(room)

    reply = await _assign(room, room.ava_track)

    assert reply["status"] == "pending_host_approval"
    assert _ben(room) == before
    steps = _steps(room.path)
    _host_approves(room, reply["proposal_ids"][0])
    assert _ben(room)["track_id"] == room.ava_track
    assert _steps(room.path) == steps + (1 if staged else 0)
    (record,) = load_project(room.path).editorial.edit_log
    assert record.params["author"] == "agent:claude-code"
    if staged:
        svc = DocumentSyncService.open(room.path)
        host(svc, "UndoHistory", expected_head_id=svc.ws.project.history.head_id())
        assert _ben(room)["track_id"] == before["track_id"]


@pytest.mark.asyncio
async def test_the_card_says_a_returning_person_goes_to_a_new_track(
    minimal_project: Path, sample_wav: Path
) -> None:
    ws = _seed(minimal_project, sample_wav)
    _room(ws, ["Ava"], land=True)
    (ava_track,) = [track for track, label in _tracks(ws).items() if label == "Ava"]
    replace = {"kind": "replace", "from_sec": 0.1, "to_sec": 0.3, "track_ids": [ava_track]}
    _, [pid] = _room(ws, ["Ava"], target=replace, land=True)

    await _assign(Room(minimal_project, pid, ava_track), "new")

    (item,) = held_items(DocumentSyncService.open(minimal_project))
    assert item.reason == (
        'Move Ava\'s recordings from "Ava" to a new track "Ava"; the replace follows'
    )


@pytest.mark.asyncio
async def test_with_agent_review_off_a_move_applies_with_the_match_reply(
    minimal_project: Path, sample_wav: Path
) -> None:
    room = _ben_room(minimal_project, sample_wav, staged=True)
    _edit(room.path, lambda p: setattr(p.meta, "agent_review", "off"))
    steps = _steps(room.path)

    reply = await _assign(room, room.ava_track)

    assert reply == {**_ben(room), "changed": True}
    assert _steps(room.path) == steps + 1


@pytest.mark.asyncio
async def test_keeping_a_track_queues_only_until_the_choice_is_stored(
    minimal_project: Path, sample_wav: Path
) -> None:
    room = _ben_room(minimal_project, sample_wav, staged=False)

    held = await _assign(room, "new")
    _host_approves(room, held["proposal_ids"][0])
    again = await _assign(room, "new")

    assert held["status"] == "pending_host_approval"
    assert again == {**_ben(room), "changed": False}
    assert again["reason"] == "host_choice"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("meanwhile", "code"),
    [("host-moves", "track_assignment_changed"), ("new-room", "record_room_changed")],
)
async def test_a_stale_track_move_stays_pending_and_changes_nothing(
    minimal_project: Path, sample_wav: Path, meanwhile: str, code: str
) -> None:
    room = _ben_room(minimal_project, sample_wav, staged=False)
    (item_id,) = (await _assign(room, room.ava_track))["proposal_ids"]
    ws = ProjectWorkspace.open(room.path)
    if meanwhile == "host-moves":
        RecordControlService(ws).assign_track(room.pid, room.ava_track)
        before = _ben(room)
    else:
        before = None
        _room(ws, ["Cleo"])

    result = _host_approves(room, item_id)

    assert [h["code"] for h in result["held"]] == [code]
    if before is not None:
        assert _ben(room) == before


@pytest.mark.parametrize("command_type", sorted(HOST_ONLY_COMMANDS))
def test_a_guest_reads_an_approved_one_as_a_host_edit(command_type: str) -> None:
    row = {"reason": "Ava and Dana", "params": {"command_type": command_type, "author": "x"}}

    view = sanitize_guest_project_view({"applied_edits": {"records": [row]}})

    assert view["applied_edits"]["records"] == [{"reason": "Edited by host", "params": {}}]
    event = {"type": "Applied", "command": {"type": command_type, "role": "host"}}
    assert sanitize_guest_document_event(event)["command"]["type"] == "ExternalMutate"
