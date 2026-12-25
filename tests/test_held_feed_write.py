"""An assistant's feed file write waits for the host, and its audio export writes no feed."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.types import Implementation

from feed_helpers import complete_show
from hold_support import held_items, host
from podcast_mcp.export.names import sanitize_export_stem
from podcast_mcp.feed import writer
from podcast_mcp.feed.show_store import ShowStore, default_directory
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import EpisodeProject, load_project, save_project
from podcast_mcp.models.actor import without_actor
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import FeedService
from podcast_mcp.services.document.pending_mapper import map_pending_edits_to_timeline
from podcast_mcp.services.document_sync import DocumentSyncService

CLAUDE = Implementation(name="claude-code", version="1")
SHOW = "the-long-river"


def _make_show(name: str) -> str:
    store = ShowStore(default_directory())
    full = complete_show()
    show_id = store.create(name).id
    store.update(
        show_id,
        lambda show: (
            show.pins.update({k: v for k, v in full.pins.items() if k != "channel.title"}),
            setattr(show, "media_url", full.media_url),
        ),
    )
    return show_id


@pytest.fixture
def project(minimal_project: Path) -> Path:
    """An episode with one complete show and an exported MP3, so nothing blocks the feed."""
    _make_show("The Long River")
    episode = load_project(minimal_project)
    episode.export_dir().mkdir(parents=True, exist_ok=True)
    (episode.export_dir() / f"{sanitize_export_stem(episode.name)}.mp3").write_bytes(b"x" * 100)
    return minimal_project


def _edit(path: Path, change: Any) -> None:
    episode: EpisodeProject = load_project(path)
    change(episode)
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(episode)


def _feed(path: Path) -> Path:
    episode = load_project(path)
    return episode.export_dir() / f"{sanitize_export_stem(episode.name)}.feed.xml"


def _host_writes(path: Path) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        FeedService(ProjectWorkspace.open(path)).write()


def _ledger() -> dict[str, int]:
    return ShowStore(default_directory()).profile(SHOW).ledger


async def _call(path: Path, tool: str = "feed_write", **arguments: Any) -> Any:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            reply = await client.call_tool(tool, {"project_path": str(path), **arguments})
    return reply


async def _ask(path: Path) -> dict[str, Any]:
    reply = await _call(path)
    assert not reply.is_error, reply.content
    return json.loads(reply.content[0].text)


def _approve(path: Path, item_id: str) -> dict[str, Any]:
    return host(DocumentSyncService.open(path), "ApproveEdits", ids=[item_id])


def _pending(path: Path) -> list[Any]:
    return held_items(DocumentSyncService.open(path))


@pytest.mark.asyncio
async def test_an_agent_write_waits_and_approval_writes_the_file(project: Path) -> None:
    reply = await _ask(project)

    assert reply["status"] == "pending_host_approval"
    assert not _feed(project).exists()
    assert load_project(project).feed.guid is None
    assert _ledger() == {}
    (item,) = _pending(project)
    assert item.reason == 'Write the feed file for "The Long River"'
    held = load_project(project)
    (card,) = [
        row
        for row in map_pending_edits_to_timeline(held, held.edit_decisions)
        if row["id"] == item.id
    ]
    assert card["details"] == [
        f"New file: {_feed(project).name}.",
        "Gives the episode its permanent ID and number if it has none.",
        "Uploads nothing.",
    ]

    steps = len(load_project(project).history.entries)

    result = _approve(project, reply["proposal_ids"][0])

    assert result["held"] == []
    assert len(load_project(project).history.entries) == steps
    assert _pending(project) == []
    guid = load_project(project).feed.guid
    assert guid and guid in _feed(project).read_text(encoding="utf-8")
    assert _ledger() == {guid: 1}


@pytest.mark.asyncio
async def test_a_current_feed_answers_at_once_and_a_stale_one_waits(project: Path) -> None:
    _approve(project, (await _ask(project))["proposal_ids"][0])
    before = _feed(project).read_bytes()

    current = await _ask(project)

    assert current == {"path": str(_feed(project)), "written": [], "file": "current"}
    assert _pending(project) == []
    _feed(project).write_text("edited", encoding="utf-8")
    again = await _ask(project)
    assert again["status"] == "pending_host_approval"
    assert _feed(project).read_text(encoding="utf-8") == "edited"
    (item,) = _pending(project)
    assert item.id == again["proposal_ids"][0]
    _approve(project, item.id)
    assert _feed(project).read_bytes() == before


@pytest.mark.asyncio
async def test_approval_settles_even_when_the_file_is_already_current(project: Path) -> None:
    item_id = (await _ask(project))["proposal_ids"][0]
    _host_writes(project)

    result = _approve(project, item_id)

    assert result["held"] == []
    assert _pending(project) == []


@pytest.mark.asyncio
async def test_a_blocker_refuses_before_anything_waits(minimal_project: Path) -> None:
    reply = await _call(minimal_project)

    assert reply.is_error
    assert "The feed cannot be written yet" in reply.content[0].text
    assert _pending(minimal_project) == []


@pytest.mark.asyncio
async def test_a_failed_first_write_keeps_the_item_and_the_retry_keeps_the_identity(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    item_id = (await _ask(project))["proposal_ids"][0]

    def full_disk(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(writer, "render_atomic_all", full_disk)
        result = _approve(project, item_id)

    assert [h["code"] for h in result["held"]] == ["feed_write_failed"]
    assert [item.id for item in _pending(project)] == [item_id]
    assert not _feed(project).exists()
    guid, ledger = load_project(project).feed.guid, _ledger()
    assert guid and ledger == {guid: 1}

    _approve(project, item_id)

    assert _pending(project) == []
    assert load_project(project).feed.guid == guid
    assert _ledger() == ledger
    assert _feed(project).is_file()


@pytest.mark.asyncio
async def test_a_write_asked_for_another_show_stays_pending(project: Path) -> None:
    other = _make_show("Other Show")
    _edit(project, lambda p: setattr(p.feed, "show_id", SHOW))
    item_id = (await _ask(project))["proposal_ids"][0]
    _edit(project, lambda p: setattr(p.feed, "show_id", other))

    result = _approve(project, item_id)

    assert [h["code"] for h in result["held"]] == ["feed_show_changed"]
    assert [item.id for item in _pending(project)] == [item_id]
    assert not _feed(project).exists()


@pytest.mark.asyncio
async def test_a_blocker_that_appears_later_keeps_the_item(project: Path) -> None:
    item_id = (await _ask(project))["proposal_ids"][0]
    episode = load_project(project)
    (episode.export_dir() / f"{sanitize_export_stem(episode.name)}.mp3").unlink()

    result = _approve(project, item_id)

    assert [h["code"] for h in result["held"]] == ["feed_blocked"]
    assert [item.id for item in _pending(project)] == [item_id]


@pytest.mark.asyncio
async def test_at_off_the_agents_write_runs_directly(project: Path) -> None:
    _host_writes(project)
    _feed(project).unlink()
    _edit(project, lambda p: setattr(p.meta, "agent_review", "off"))

    reply = await _ask(project)

    assert reply["file"] == "current"
    assert _feed(project).is_file()
    assert _pending(project) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("review", ["required", "off"])
@pytest.mark.parametrize("tool", ["export_audio_tool", "render_final"])
async def test_a_held_agents_export_writes_no_feed_and_takes_no_number(
    project: Path, sample_wav: Path, tool: str, review: str
) -> None:
    episode = load_project(project)
    artifacts = episode.artifacts_dir()
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / "premix.wav").write_bytes(sample_wav.read_bytes())
    (artifacts / "mastered.wav").write_bytes(sample_wav.read_bytes())
    _edit(project, lambda p: setattr(p.meta, "agent_review", review))

    reply = await _call(project, tool)

    assert not reply.is_error, reply.content
    held = review == "required"
    assert ("Feed not written. Call feed_write." in reply.content[0].text) is held
    assert _feed(project).exists() is not held
    assert bool(_ledger()) is not held
    assert (load_project(project).feed.guid is None) is held
