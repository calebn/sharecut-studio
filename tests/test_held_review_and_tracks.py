"""Choosing the active review version and clearing approvals wait for the host."""

from __future__ import annotations

import json
from collections.abc import Callable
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
from podcast_mcp.services.collaboration import LiveApprovalService, capabilities_for_role
from podcast_mcp.services.collaboration.live_approval_store import open_approval_store
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.util.coded_error import CodedValueError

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


@pytest.mark.parametrize("command_type", ["SetActiveReviewVersion", "ClearReviewApproval"])
def test_the_generic_tool_cannot_queue_these_with_made_up_names(
    svc: DocumentSyncService, command_type: str
) -> None:
    with pytest.raises(CodedValueError) as refused:
        submit_document_command_tool(str(svc.ws.path), command_type, {})

    assert refused.value.code == "document_command_not_generic"
    assert held_items(svc) == []
