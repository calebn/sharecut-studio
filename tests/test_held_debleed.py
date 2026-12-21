from __future__ import annotations

import json
import shutil
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.types import Implementation

from hold_support import head_seq, held_items, hold, host, journal
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.actor import without_actor
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document_sync import DocumentSyncService, proposals, render_locks
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.services.document_sync.registry import COMMANDS
from podcast_mcp.util.project_state import RenderBusyError, render_lock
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


async def _raw(svc: DocumentSyncService, tool: str, arguments: dict[str, Any]) -> Any:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            return await client.call_tool(tool, {"project_path": str(svc.ws.path), **arguments})


async def _call(svc: DocumentSyncService, tool: str, **arguments: Any) -> dict[str, Any]:
    reply = await _raw(svc, tool, arguments)
    assert not reply.is_error, reply.content
    return json.loads(reply.content[0].text)


async def _call_error(svc: DocumentSyncService, tool: str, **arguments: Any) -> str:
    reply = await _raw(svc, tool, arguments)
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
async def test_a_hold_the_approving_service_has_not_read_stays_pending_to_approve_again(
    svc: DocumentSyncService,
) -> None:
    reply = await _call(svc, "debleed_tracks_tool", force=False)
    steps = len(load_project(Path(svc.ws.path)).history.entries)
    result = _approve(svc, reply["proposal_ids"])
    assert result["held"] == [
        {
            "id": reply["proposal_ids"][0],
            "label": "Run bleed removal on the dialogue tracks where it is turned on",
            "reason": proposals.REAPPROVE_REASON,
            "code": "replay_failed",
        }
    ]
    assert [e.id for e in held_items(svc)] == reply["proposal_ids"]
    assert len(svc.ws.project.history.entries) == steps
    assert not any(has for has, _ in _debleeds(svc).values())
    assert _approve(svc, reply["proposal_ids"])["approved_ids"] == reply["proposal_ids"]


@contextmanager
def _render_running(svc: DocumentSyncService, seconds: float = 60.0) -> Iterator[None]:
    taken, done = threading.Event(), threading.Event()

    def render() -> None:
        with render_lock(svc.ws.project):
            taken.set()
            done.wait(seconds)

    thread = threading.Thread(target=render)
    thread.start()
    taken.wait(5)
    try:
        yield
    finally:
        done.set()
        thread.join()


@pytest.mark.asyncio
async def test_a_running_render_holds_back_only_an_approval_that_names_a_debleed(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(render_locks, "REQUEST_RENDER_LOCK_TIMEOUT_SEC", 0.5)
    reply = await _call(svc, "set_track_debleed_tool", track_id="guest", enabled=False)
    other = hold(svc, "SetExpectedSpeakerCount")
    with _render_running(svc):
        assert _approve(svc, [other])["approved_ids"] == [other]
        with pytest.raises(RenderBusyError):
            _approve(svc, reply["proposal_ids"])
    assert [e.id for e in held_items(svc)] == reply["proposal_ids"]


@pytest.mark.asyncio
async def test_an_approval_waits_for_a_render_that_finishes(svc: DocumentSyncService) -> None:
    reply = await _call(svc, "set_track_debleed_tool", track_id="guest", enabled=False)
    svc.ws.reload()
    with _render_running(svc, seconds=0.5):
        assert _approve(svc, reply["proposal_ids"])["approved_ids"] == reply["proposal_ids"]


@pytest.mark.asyncio
async def test_force_reruns_a_current_debleed(svc: DocumentSyncService) -> None:
    _set_review(svc, "off")
    first = await _call(svc, "debleed_tracks_tool", force=False)
    assert first["applied_count"] >= 1
    again = await _call(svc, "debleed_tracks_tool", force=True)
    assert again["cached_count"] == 0
    assert again["applied_count"] == first["applied_count"]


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
        "Run bleed removal on the dialogue tracks where it is turned on"
    )
    assert COMMANDS["DebleedTracks"].describe({"force": True}).text == (
        "Run bleed removal on the dialogue tracks where it is turned on again, "
        "even where the result is current"
    )
    assert COMMANDS["SetTrackDebleed"].describe({"track_id": "a", "enabled": False}).text == (
        "Turn off bleed removal on track a"
    )
    assert COMMANDS["SetTrackDebleed"].describe({"track_id": "a", "enabled": True}).text == (
        "Turn on bleed removal on track a"
    )
