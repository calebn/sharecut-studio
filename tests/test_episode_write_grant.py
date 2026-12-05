"""Episode track CRUD/mix MCP tools submit through the document dispatcher (#3115)."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.server import MCPServer

from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import agent_notify
from podcast_mcp.mcp.tools import episode as episode_tools
from podcast_mcp.models import MediaAsset, Track, TrackRole, load_project, save_project
from podcast_mcp.project.store import (
    WriteGrantKind,
    reset_write_counts_for_tests,
    write_counts,
    write_grant,
    write_guard_mode,
)
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.util.coded_error import CodedValueError

EPISODE_TOOLS_PATH = Path(__file__).resolve().parents[1] / "src/podcast_mcp/mcp/tools/episode.py"


def _registered_tools(registrar: Any) -> dict[str, Any]:
    server = MCPServer("check")
    registrar(server)
    return {tool.name: tool.fn for tool in server._tool_manager.list_tools()}


def _wrapper_chain(fn: Any) -> list[Any]:
    chain = [fn]
    while hasattr(fn, "__wrapped__"):
        fn = fn.__wrapped__
        chain.append(fn)
    return chain


def _journal_rows(project_path: str | Path) -> list[dict[str, Any]]:
    return DocumentSyncService.open(project_path).store.commands_after(0)


@pytest.fixture
def seeded_project(tmp_path: Path) -> str:
    with write_grant(WriteGrantKind.DISPATCHER):
        path = mcp_server.episode_create(str(tmp_path / "ws"))
    project = load_project(Path(path))
    for tid, speaker in (("host", "Host"), ("guest", "Guest")):
        raw = project.workspace_path() / "raw" / f"{tid}.wav"
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_bytes(b"\x00" * 100)
        project.tracks.append(
            Track(
                id=tid,
                label=speaker,
                role=TrackRole.DIALOGUE,
                speaker=speaker,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=10.0),
            )
        )
    save_project(project, Path(path))
    reset_write_counts_for_tests()
    return path


def test_the_guard_is_strict_here() -> None:
    assert write_guard_mode() == "strict"


def test_only_track_add_and_track_set_media_remain_in_episode_mutating() -> None:
    tree = ast.parse(EPISODE_TOOLS_PATH.read_text(encoding="utf-8"))
    mutating_sets = [
        {elt.id for elt in node.value.elts if isinstance(elt, ast.Name)}
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "mutating" for t in node.targets)
        and isinstance(node.value, ast.Set)
    ]
    assert mutating_sets == [{"track_add", "track_set_media_tool"}]
    assert len(mutating_sets[0]) == 2

    tools = _registered_tools(episode_tools.register)
    notify_code = agent_notify.notify_after_mutation(lambda: None).__code__
    live = {tool.name: tool.fn for tool in mcp_server.mcp._tool_manager.list_tools()}
    notify_wrapped = {
        name
        for name in tools
        if any(getattr(fn, "__code__", None) is notify_code for fn in _wrapper_chain(live[name]))
    }
    assert notify_wrapped == {"track_add", "track_set_media_tool"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "extra_args", "expected_command"),
    [
        (
            "track_add_empty_tool",
            {"track_id": "music", "role": "music", "label": "Music"},
            "AddTrack",
        ),
        (
            "track_set_meta_tool",
            {"track_id": "host", "label": "Host Renamed", "speaker": "Alice"},
            "SetTrackMeta",
        ),
        ("track_set_volume_tool", {"track_id": "host", "fader_db": -6.5}, "SetTrackFader"),
        ("track_set_mute_tool", {"track_id": "guest", "muted": True}, "SetTrackMute"),
        ("track_reorder_tool", {"track_id": "guest", "index": 0}, "ReorderTrack"),
        ("track_remove_tool", {"track_id": "guest"}, "RemoveTrack"),
    ],
)
async def test_migrated_episode_tools_take_dispatcher_grant_and_journal_typed_command(
    seeded_project: str,
    tool_name: str,
    extra_args: dict[str, Any],
    expected_command: str,
) -> None:
    async with Client(mcp_server.mcp) as client:
        result = await client.call_tool(tool_name, {"project_path": seeded_project, **extra_args})

    assert not result.is_error, result.content
    assert write_counts() == {WriteGrantKind.DISPATCHER.value: 1}
    rows = _journal_rows(seeded_project)
    assert [row["type"] for row in rows] == [expected_command]
    assert rows[0]["client_id"] == "mcp-agent"
    assert rows[0]["role"] == "agent"


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_db", [-60.5, 12.5])
async def test_track_set_volume_out_of_range_returns_coded_mcp_error(
    seeded_project: str, bad_db: float
) -> None:
    async with Client(mcp_server.mcp) as client:
        result = await client.call_tool(
            "track_set_volume_tool",
            {"project_path": seeded_project, "track_id": "host", "fader_db": bad_db},
        )

    assert result.is_error
    text = result.content[0].text
    assert not text.startswith("Error executing tool")
    assert result.structured_content is not None
    assert result.structured_content["ok"] is False
    assert result.structured_content["error_code"] == "out_of_range"
    assert result.structured_content["error"] == text
    assert write_counts() == {}
    assert _journal_rows(seeded_project) == []


@pytest.mark.parametrize("bad_db", [-60.5, 12.5, float("nan"), float("inf")])
def test_track_set_volume_nonfinite_and_bounds_raise_coded_out_of_range(
    seeded_project: str, bad_db: float
) -> None:
    with pytest.raises(CodedValueError) as exc_info:
        mcp_server.track_set_volume_tool(seeded_project, "host", bad_db)

    assert exc_info.value.code == "out_of_range"
    assert write_counts() == {}
    assert _journal_rows(seeded_project) == []
