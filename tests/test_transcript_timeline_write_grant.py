"""Transcript and timeline MCP tools submit through the document dispatcher without notify_after_mutation (#3115)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from mcp.client import Client
from mcp.server import MCPServer

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.transcribe import TranscriptionEngine
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import agent_notify
from podcast_mcp.mcp.tools import timeline as timeline_tools
from podcast_mcp.mcp.tools import transcript as transcript_tools
from podcast_mcp.models import (
    Clip,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.project.store import (
    WriteGrantKind,
    reset_write_counts_for_tests,
    write_counts,
    write_grant,
)
from podcast_mcp.services.document_sync import DocumentSyncService
from test_bleed_suppress import _GUEST_TO_HOST_MEASURED, _fake_rms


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


def _journal_types(project_path: str | Path) -> list[str]:
    return [row["type"] for row in DocumentSyncService.open(project_path).store.commands_after(0)]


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
        project.clips.append(
            Clip(
                id=f"c-{tid}",
                track_id=tid,
                source_start=0.0,
                source_end=10.0,
                timeline_start=0.0,
            )
        )
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.0, end=0.5, confidence=0.9),
                TranscriptWord(
                    text="bleed",
                    start=1.0,
                    end=1.5,
                    confidence=0.9,
                    audibility_status="bleed",
                    dominant_track="guest",
                ),
            ],
        ),
        Transcript(
            track_id="guest",
            words=[TranscriptWord(text="bleed", start=1.0, end=1.5, confidence=0.9)],
        ),
    ]
    project.combined_transcript = TranscriptionEngine(defaults=load_defaults()).merge_transcripts(
        project
    )
    save_project(project, Path(path))
    reset_write_counts_for_tests()
    return path


@pytest.mark.parametrize(
    ("registrar", "expected_count"),
    [
        (transcript_tools.register, 34),
        (timeline_tools.register, 45),
    ],
)
def test_no_registered_transcript_or_timeline_tool_uses_notify_after_mutation(
    registrar: Any, expected_count: int
) -> None:
    tools = _registered_tools(registrar)
    assert len(tools) == expected_count
    wrapped = {name for name, fn in tools.items() if hasattr(fn, "__wrapped__")}
    assert wrapped == set()
    notify_code = agent_notify.notify_after_mutation(lambda: None).__code__
    live = {tool.name: tool.fn for tool in mcp_server.mcp._tool_manager.list_tools()}
    notify_wrapped = {
        name
        for name in tools
        if any(getattr(fn, "__code__", None) is notify_code for fn in _wrapper_chain(live[name]))
    }
    assert notify_wrapped == set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "extra_args", "expected_command"),
    [
        ("add_chapter_tool", {"at_time": 1.0, "title": "Intro"}, "AddChapter"),
        ("add_effect_tool", {"track_id": "host", "effect": "agate"}, "AddEffect"),
        (
            "correct_transcript_tool",
            {"track_id": "host", "word_index": 0, "new_text": "hi"},
            "CorrectTranscriptWord",
        ),
        (
            "set_word_suppressed_tool",
            {"track_id": "host", "word_index": 0, "suppressed": True},
            "SetTranscriptWordSuppressed",
        ),
    ],
)
async def test_registered_mutating_tools_take_dispatcher_grant_without_external_mutate(
    seeded_project: str,
    tool_name: str,
    extra_args: dict[str, Any],
    expected_command: str,
) -> None:
    async with Client(mcp_server.mcp) as client:
        result = await client.call_tool(tool_name, {"project_path": seeded_project, **extra_args})

    assert not result.is_error, result.content
    assert write_counts() == {WriteGrantKind.DISPATCHER.value: 1}
    assert _journal_types(seeded_project) == [expected_command]


@pytest.mark.asyncio
@_GUEST_TO_HOST_MEASURED
async def test_registered_reconcile_dry_run_is_read_only_and_writes_no_journal_row(
    seeded_project: str,
) -> None:
    with patch("podcast_mcp.engines.audio_audit._rms_for_track_at_timeline", side_effect=_fake_rms):
        async with Client(mcp_server.mcp) as client:
            result = await client.call_tool(
                "reconcile_transcript_tool",
                {"project_path": seeded_project, "track_id": "host", "dry_run": True},
            )

    assert not result.is_error, result.content
    assert write_counts() == {}
    assert _journal_types(seeded_project) == []


@pytest.mark.asyncio
@_GUEST_TO_HOST_MEASURED
async def test_registered_bleed_suppression_dry_run_is_read_only_and_writes_no_journal_row(
    seeded_project: str,
) -> None:
    async with Client(mcp_server.mcp) as client:
        result = await client.call_tool(
            "apply_bleed_suppression_tool",
            {"project_path": seeded_project, "track_id": "host", "dry_run": True},
        )

    assert not result.is_error, result.content
    assert write_counts() == {}
    assert _journal_types(seeded_project) == []
