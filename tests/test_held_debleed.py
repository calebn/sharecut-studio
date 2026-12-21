from __future__ import annotations

import json
import shutil
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.types import Implementation

from hold_support import head_seq, held_items, host, journal
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.actor import without_actor
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document_sync import DocumentSyncService, proposals
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.services.document_sync.registry import COMMANDS
from podcast_mcp.util.tracks import existing_stem_path
from test_debleed_pipeline import _make_lab_bleed_workspace

CLAUDE = Implementation(name="claude-code", version="1")
DEBLEED = ("DebleedTracks", "SetTrackDebleed")


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    project_file = _make_lab_bleed_workspace(tmp_path_factory.mktemp("dbl"))
    ws = DocumentSyncService.open(project_file).ws
    for track in ws.project.tracks:
        stem = ws.project.artifacts_dir() / "tracks" / f"{track.id}.wav"
        stem.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ws.project.workspace_path() / "raw" / f"{track.id}.wav", stem)
    return project_file


@pytest.fixture
def svc(template: Path, tmp_path: Path) -> DocumentSyncService:
    target = tmp_path / "cell"
    shutil.copytree(template.parent, target)
    return DocumentSyncService.open(target / template.name)


def _set_review(svc: DocumentSyncService, review: str) -> None:
    project = load_project(Path(svc.ws.path))
    project.meta.agent_review = review  # type: ignore[assignment]
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project)
    svc.ws.reload()


async def _call(svc: DocumentSyncService, tool: str, **arguments: Any) -> dict[str, Any]:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            reply = await client.call_tool(tool, {"project_path": str(svc.ws.path), **arguments})
    assert not reply.is_error, reply.content
    return json.loads(reply.content[0].text)


async def _call_error(svc: DocumentSyncService, tool: str, **arguments: Any) -> str:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            reply = await client.call_tool(tool, {"project_path": str(svc.ws.path), **arguments})
    assert reply.is_error is True
    return str(reply.content[0].text)


def _debleeds(svc: DocumentSyncService) -> dict[str, Any]:
    svc.ws.reload()
    return {t.id: (t.debleed is not None, t.debleed_disabled) for t in svc.ws.project.tracks}


def _approve(svc: DocumentSyncService, ids: list[str]) -> dict[str, Any]:
    result = host(svc, "ApproveEdits", ids=ids)
    svc.ws.reload()
    return result


def _rows(svc: DocumentSyncService, command_type: str, after: int = 0) -> list[dict[str, Any]]:
    return [r for r in journal(svc, after) if r["type"] == command_type]


_HOLDS = [
    ("debleed_tracks_tool", {"force": False}),
    ("set_track_debleed_tool", {"track_id": "guest", "enabled": False}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool", "arguments"), _HOLDS)
async def test_an_agent_debleed_call_is_held_at_required_and_changes_nothing(
    svc: DocumentSyncService, tool: str, arguments: dict[str, Any]
) -> None:
    before = _debleeds(svc)
    reply = await _call(svc, tool, **arguments)
    assert reply["status"] == "pending_host_approval"
    assert len(reply["proposal_ids"]) == 1
    assert _debleeds(svc) == before
    assert not (svc.ws.project.artifacts_dir() / "debleed").exists()
    assert [e.id for e in held_items(svc)] == reply["proposal_ids"]


@pytest.mark.asyncio
async def test_approving_a_held_debleed_runs_with_stems_in_one_history_step(
    svc: DocumentSyncService,
) -> None:
    assert existing_stem_path(svc.ws.project, "host") is not None
    reply = await _call(svc, "debleed_tracks_tool", force=False)
    svc.ws.reload()
    steps = len(svc.ws.project.history.entries)
    seq0 = head_seq(svc)
    result = _approve(svc, reply["proposal_ids"])
    assert result["held"] == []
    assert result["approved_ids"] == reply["proposal_ids"]
    assert any(has for has, _ in _debleeds(svc).values())
    assert len(svc.ws.project.history.entries) == steps + 1
    assert held_items(svc) == []
    assert svc.ws.project.history.entries[-1].author == "agent:claude-code"
    assert len(_rows(svc, "DebleedTracks", seq0)) == 1


@pytest.mark.asyncio
async def test_a_debleed_call_at_off_applies_at_once_and_one_undo_reverses_it(
    svc: DocumentSyncService,
) -> None:
    _set_review(svc, "off")
    steps = len(svc.ws.project.history.entries)
    seq0 = head_seq(svc)
    reply = await _call(svc, "debleed_tracks_tool", force=False)
    assert reply["applied_count"] >= 1
    assert "pending_host_approval" not in json.dumps(reply)
    assert held_items(svc) == []
    svc.ws.reload()
    added = svc.ws.project.history.entries[steps:]
    assert [e.label for e in added] == ["before debleed tracks", "after debleed tracks"]
    assert {e.author for e in added[1:]} == {"agent:claude-code"}
    assert any(has for has, _ in _debleeds(svc).values())
    (row,) = _rows(svc, "DebleedTracks", seq0)
    assert row["audit"]["actor_author"] == "agent:claude-code"
    with write_grant(WriteGrantKind.DISPATCHER):
        svc.ws.undo()
    assert not any(has for has, _ in _debleeds(svc).values())


@pytest.mark.asyncio
async def test_a_track_switch_applies_when_approved_and_at_off(svc: DocumentSyncService) -> None:
    reply = await _call(svc, "set_track_debleed_tool", speaker="Guest", enabled=False)
    assert _debleeds(svc)["guest"] == (False, False)
    steps = len(svc.ws.project.history.entries)
    assert _approve(svc, reply["proposal_ids"])["held"] == []
    assert _debleeds(svc)["guest"] == (False, True)
    assert len(svc.ws.project.history.entries) == steps + 1
    _set_review(svc, "off")
    again = await _call(svc, "set_track_debleed_tool", track_id="guest", enabled=True)
    assert again["enabled"] is True
    assert _debleeds(svc)["guest"][1] is False


@pytest.mark.asyncio
async def test_a_missed_pre_scan_leaves_the_item_pending_as_replay_failed(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    reply = await _call(svc, "debleed_tracks_tool", force=False)
    svc.ws.reload()
    steps = len(svc.ws.project.history.entries)
    monkeypatch.setattr(proposals, "held_render_lock", lambda *_: nullcontext())
    result = _approve(svc, reply["proposal_ids"])
    assert [h["code"] for h in result["held"]] == ["replay_failed"]
    assert "render_lock" in result["held"][0]["reason"]
    assert result["approved_ids"] == []
    assert [e.id for e in held_items(svc)] == reply["proposal_ids"]
    assert len(svc.ws.project.history.entries) == steps
    assert not any(has for has, _ in _debleeds(svc).values())
    monkeypatch.undo()
    assert _approve(svc, reply["proposal_ids"])["approved_ids"] == reply["proposal_ids"]


@pytest.mark.asyncio
async def test_an_unknown_track_or_speaker_is_refused_before_holding(
    svc: DocumentSyncService,
) -> None:
    assert "unknown track_id" in await _call_error(
        svc, "set_track_debleed_tool", track_id="nobody", enabled=False
    )
    assert "no track for speaker" in await _call_error(
        svc, "set_track_debleed_tool", speaker="Nobody", enabled=False
    )
    assert held_items(svc) == []


@pytest.mark.asyncio
async def test_a_speaker_is_pinned_to_its_track_id_when_held(svc: DocumentSyncService) -> None:
    reply = await _call(svc, "set_track_debleed_tool", speaker="Guest", enabled=False)
    svc.ws.reload()
    (item,) = held_items(svc)
    assert item.command_proposal.payload == {"track_id": "guest", "enabled": False}
    track = svc.ws.project.track_by_id("guest")
    assert track is not None
    host(svc, "SetTrackMeta", track_id="guest", speaker="Host")
    svc.ws.reload()
    assert _approve(svc, reply["proposal_ids"])["held"] == []
    assert _debleeds(svc)["guest"][1] is True
    assert _debleeds(svc)["host"][1] is False


@pytest.mark.asyncio
async def test_a_track_removed_after_the_hold_keeps_the_item_pending(
    svc: DocumentSyncService,
) -> None:
    reply = await _call(svc, "set_track_debleed_tool", track_id="guest", enabled=False)
    host(svc, "RemoveTrack", track_id="guest")
    svc.ws.reload()
    result = _approve(svc, reply["proposal_ids"])
    assert [h["code"] for h in result["held"]] == ["track_not_found"]
    assert [e.id for e in held_items(svc)] == reply["proposal_ids"]


def test_only_the_debleed_commands_take_the_render_lock_and_both_hold_for_an_agent() -> None:
    assert {t for t, spec in COMMANDS.items() if spec.render_lock} == set(DEBLEED)
    for command_type in DEBLEED:
        assert verdict("host_agent", command_type) is Verdict.HOLD
        assert verdict("host_agent", command_type, agent_review="off") is Verdict.ALLOW
        for role in ("guest_viewer", "guest_commenter", "guest_editor"):
            assert verdict(role, command_type) is Verdict.REFUSE
        assert COMMANDS[command_type].agent_off is None


def test_the_held_labels_lead_with_the_effect() -> None:
    assert COMMANDS["DebleedTracks"].describe({"force": False}).text == (
        "Remove bleed from every dialogue track"
    )
    assert COMMANDS["DebleedTracks"].describe({"force": True}).text == (
        "Remove bleed from every dialogue track again, even where the result is current"
    )
    assert COMMANDS["SetTrackDebleed"].describe({"track_id": "a", "enabled": False}).text == (
        "Turn off bleed removal on track a"
    )
