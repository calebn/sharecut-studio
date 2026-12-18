from __future__ import annotations

from pathlib import Path

import pytest

from podcast_mcp.mcp import server as mcp_server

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
        ),
        8,
    ),
    **dict.fromkeys(
        (
            "pipeline_run",
            "render_final",
            "render_preview",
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
