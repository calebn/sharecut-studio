from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.types import Implementation

from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import Clip, MediaAsset, Track, load_project, save_project
from podcast_mcp.models.actor import without_actor

CLAUDE = Implementation(name="claude-code", version="1")
JOURNALED_PREFIXES = ("episode.sharecut", "history/", "artifacts/session", "artifacts/studio-")
SWEEP_SKIPPED_PREFIXES = ("play_", "open_gui", "set_session_", "seek_session", "stop_session")

AGENT_REFUSED_TOOLS = (
    "resolve_triage_item_tool",
    "track_add",
    "track_set_media_tool",
    "decide_grounded_copy_tool",
    "feed_set",
    "feed_unset",
    "kit_apply_tool",
)

AGENT_UNGATED_TOOLS = {
    **dict.fromkeys(
        (
            "debleed_tracks_tool",
            "set_track_debleed_tool",
            "speaker_gate_track_tool",
            "speaker_attribute_tool",
            "speaker_split_tool",
            "speaker_move_lane_span_tool",
            "set_transcript_vocabulary_tool",
            "transcript_refine_done_tool",
            "transcript_refine_waive_tool",
            "align_done_tool",
            "align_waive_tool",
            "speaker_set_count_tool",
            "speaker_enroll_tool",
            "propose_grounded_copy_tool",
            "precorrect_transcript_tool",
        ),
        8,
    ),
    **dict.fromkeys(
        (
            "pipeline_run",
            "render_final",
            "render_preview",
            "export_audio_tool",
            "bounce_audio_tool",
            "transcribe_track",
            "ingest_import_folder_tool",
            "episode_create",
            "model_download",
            "pipeline_set_config_tool",
            "feed_write",
            "export_social_clips_tool",
            "kit_save_tool",
            "segment_save_tool",
            "create_review_share_tool",
            "create_record_room_tool",
            "revoke_record_room_tool",
            "update_listen_link_tool",
            "set_review_share_paused_tool",
            "set_active_review_version_tool",
            "publish_review_version_tool",
            "clear_review_approval_tool",
            "record_start_tool",
            "record_pause_tool",
            "record_resume_tool",
            "record_stop_tool",
            "record_room_tone_tool",
            "record_pre_roll_tool",
            "record_guests_see_notes_tool",
            "record_target_tool",
            "record_marker_tool",
            "record_land_tool",
            "record_discard_take_tool",
            "record_assign_track_tool",
        ),
        9,
    ),
}

DOCS = Path(__file__).resolve().parents[1] / "docs" / "share-tokens.md"


def _decision_text() -> str:
    text = DOCS.read_text(encoding="utf-8")
    start = text.index("### Decision: Host agent edits wait for the host")
    return text[start : text.index("### Login policy", start)]


def test_the_two_lists_do_not_overlap() -> None:
    assert not set(AGENT_REFUSED_TOOLS) & set(AGENT_UNGATED_TOOLS)


@pytest.mark.asyncio
async def test_every_pinned_tool_is_registered_and_named_in_the_decision() -> None:
    server = mcp_server.create_mcp_server(profile="full")
    registered = {t.name for t in server._tool_manager.list_tools()}
    pinned = {*AGENT_REFUSED_TOOLS, *AGENT_UNGATED_TOOLS}
    assert pinned <= registered, sorted(pinned - registered)
    decision = _decision_text()
    missing = [name for name in AGENT_UNGATED_TOOLS if f"`{name}`" not in decision]
    assert missing == []


def _fill(schema: dict[str, Any]) -> Any:
    if "enum" in schema:
        return schema["enum"][0]
    for key in ("anyOf", "oneOf"):
        for option in schema.get(key, ()):
            if option.get("type") != "null":
                return _fill(option)
    return {
        "string": "x",
        "integer": 1,
        "number": 1.0,
        "boolean": False,
        "array": [],
        "object": {},
    }.get(schema.get("type"), "x")


def _tree(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and ".lock" not in p.name
    }


@pytest.mark.asyncio
async def test_no_unlisted_tool_writes_for_an_agent(minimal_project: Path) -> None:
    project = load_project(minimal_project)
    project.tracks = [Track(id="host", label="host", media=MediaAsset(path="raw/host.wav"))]
    project.clips = [Clip(id="c1", track_id="host", source_start=0, source_end=5, timeline_start=0)]
    save_project(project)
    pinned = {*AGENT_REFUSED_TOOLS, *AGENT_UNGATED_TOOLS}
    root = minimal_project.parent
    writers: dict[str, list[str]] = {}
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            for tool in sorted((await client.list_tools()).tools, key=lambda t: t.name):
                if tool.name in pinned or tool.name.startswith(SWEEP_SKIPPED_PREFIXES):
                    continue
                props = tool.input_schema.get("properties", {})
                args = {k: _fill(props[k]) for k in tool.input_schema.get("required", [])}
                args["project_path"] = str(minimal_project)
                before = _tree(root)
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(client.call_tool(tool.name, args), 60)
                after = _tree(root)
                changed = sorted(
                    k for k in before.keys() | after.keys() if before.get(k) != after.get(k)
                )
                writers[tool.name] = [c for c in changed if not c.startswith(JOURNALED_PREFIXES)]
    assert {k: v for k, v in writers.items() if v} == {}
