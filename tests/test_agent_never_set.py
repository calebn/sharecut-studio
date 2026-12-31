"""An episode that never chose an ``agent_review`` applies an assistant's edit at once,
credited and undoable (#3125)."""

from __future__ import annotations

import json
import wave
from pathlib import Path

import pytest
from mcp.client import Client
from mcp.types import Implementation
from typer.testing import CliRunner

from hold_support import host_reply
from podcast_mcp.cli.main import app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import Clip, MediaAsset, Track, load_project, save_project
from podcast_mcp.models.actor import without_actor
from podcast_mcp.services.document_sync import DocumentSyncService

CLAUDE = Implementation(name="claude-code", version="1")


@pytest.fixture
def project(minimal_project: Path) -> Path:
    loaded = load_project(minimal_project)
    loaded.tracks = [Track(id="host", label="host", media=MediaAsset(path="raw/host.wav"))]
    loaded.clips = [Clip(id="c1", track_id="host", source_start=0, source_end=10, timeline_start=0)]
    save_project(loaded)
    # Silence, so the audio check has no cut-through speech to hold the cut for.
    with wave.open(str(minimal_project.parent / "raw" / "host.wav"), "wb") as out:
        out.setparams((1, 2, 48000, 0, "NONE", ""))
        out.writeframes(bytes(48000 * 2 * 10))
    return minimal_project


async def _by_mcp(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    arguments = {"project_path": str(path), "track_id": "host", "start": 2.0, "end": 3.0}
    arguments["use_inaudible_opt"] = False
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            reply = await client.call_tool("cut_time_range_tool", arguments)
    assert not reply.is_error, reply.content


async def _by_cli(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    argv = ["edit", "cut-range", "--project", str(path), "--track", "host"]
    with without_actor():
        result = CliRunner().invoke(
            app, [*argv, "--start", "2", "--end", "3", "--no-review", "--no-inaudible-opt"]
        )
    assert result.exit_code == 0, result.output


@pytest.mark.asyncio
@pytest.mark.parametrize("cut", [_by_mcp, _by_cli])
async def test_a_never_set_episode_applies_an_assistants_cut_the_host_can_undo(
    cut, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "agent_review" not in json.loads(project.read_text("utf-8"))["meta"]
    before = load_project(project).clips

    await cut(project, monkeypatch)

    after = load_project(project)
    assert after.editorial.edit_decisions == []
    (record,) = after.editorial.edit_log
    assert record.applied_by.startswith("agent:")
    assert after.clips != before
    svc = DocumentSyncService.open(project)
    host_reply(svc, "UndoHistory", expected_head_id=after.history.head_id())
    assert load_project(project).clips == before
