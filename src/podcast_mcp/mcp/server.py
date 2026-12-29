from __future__ import annotations

import argparse
import sys

from mcp.server import MCPServer

from podcast_mcp import __version__
from podcast_mcp.mcp.actor_boundary import install_actor_boundary
from podcast_mcp.mcp.args import install_free_text_args
from podcast_mcp.mcp.project_default import install_project_default
from podcast_mcp.mcp.request_cancel import install_request_cancel
from podcast_mcp.mcp.tool_errors import install_tool_errors
from podcast_mcp.mcp.tools import register_all
from podcast_mcp.mcp.tools.bleed import (
    debleed_tracks_tool as debleed_tracks_tool,
)
from podcast_mcp.mcp.tools.bleed import (
    diagnose_bleed_tool as diagnose_bleed_tool,
)
from podcast_mcp.mcp.tools.bleed import (
    set_clip_auto_reduction_tool as set_clip_auto_reduction_tool,
)
from podcast_mcp.mcp.tools.bleed import (
    set_track_debleed_tool as set_track_debleed_tool,
)
from podcast_mcp.mcp.tools.bleed import (
    track_topology_tool as track_topology_tool,
)
from podcast_mcp.util.mcp_profiles import (
    DEFAULT_MCP_PROFILE,
    MCP_PROFILE_NAMES,
    default_profile_from_env,
    normalize_mcp_profile,
)
from podcast_mcp.util.progress import install_mcp_progress


def create_mcp_server(*, profile: str | None = None) -> MCPServer:
    """Create a configured ``podcast-mcp`` server instance scoped to *profile*."""
    resolved = normalize_mcp_profile(profile)
    server = MCPServer("podcast-mcp", version=__version__)
    install_mcp_progress(server)
    install_project_default(server)
    install_tool_errors(server)
    install_actor_boundary(server)
    install_free_text_args(server)
    install_request_cancel(server)
    register_all(server, profile=resolved)
    return server


mcp = create_mcp_server()

_PROFILES_LIST = ", ".join(MCP_PROFILE_NAMES)

_HELP_TEXT = f"""podcast-mcp {__version__}

ShareCut Studio MCP server. Runs on stdio by default so any MCP
harness (Claude Code, Claude Desktop, Cursor, Cline, Windsurf, ...)
can launch it with zero configuration:

    {{\"mcpServers\": {{\"podcast\": {{\"command\": \"podcast-mcp\"}}}}}}

Options:
  -h, --help          Show this help and exit.
  -V, --version       Print the version and exit.
  --profile <name>    Restrict exposed tools to a named profile
                      ({_PROFILES_LIST}; default: {DEFAULT_MCP_PROFILE},
                      env: PODCAST_MCP_PROFILE).

For co-editing with the DAW open, the GUI also serves MCP over
Streamable HTTP at http://127.0.0.1:8765/mcp (Menu > Connect agent...)
and accepts ?profile=<name>.
Docs: https://docs.sharecut.studio/#/mcp-setup"""

# Re-export handlers for tests and direct invocation
from podcast_mcp.mcp.tools.align import (  # noqa: E402, F401
    align_brief_tool,
    align_done_tool,
    align_status_tool,
    align_waive_tool,
)
from podcast_mcp.mcp.tools.clips import (  # noqa: E402, F401
    approve_social_clips_tool,
    export_social_clips_tool,
    list_social_clips_tool,
    propose_social_clips_tool,
    reject_social_clips_tool,
    social_clip_report_tool,
)
from podcast_mcp.mcp.tools.comments import (  # noqa: E402, F401
    add_comment_action_tool,
    add_comment_reply_tool,
    add_comment_tool,
    delete_comment_tool,
    get_comment_tool,
    list_comments_tool,
    resolve_comment_tool,
    set_comment_action_done_tool,
    update_comment_tool,
)
from podcast_mcp.mcp.tools.edits import (  # noqa: E402, F401
    apply_edit_plan_tool,
    apply_edits,
    build_edit_context,
    cut_text_match_tool,
    cut_time_range_tool,
    cut_utterance_tool,
    cut_words_tool,
    edit_impact_report_tool,
    join_label_tool,
    join_qa_sweep_tool,
    join_quality_tool,
    list_edit_decisions_tool,
    preview_inaudible_cut_tool,
    propose_edits,
    propose_range_mute_tool,
    reject_edits_tool,
    resolve_triage_item_tool,
    revert_applied_edit_tool,
    search_transcript_tool,
    suggest_handoff_cut_tool,
    triage_review_queue_tool,
    update_pending_edit_tool,
)
from podcast_mcp.mcp.tools.episode import (  # noqa: E402, F401
    episode_create,
    track_add,
    track_add_empty_tool,
    track_remove_tool,
    track_reorder_tool,
    track_set_media_tool,
    track_set_meta_tool,
    track_set_mute_tool,
    track_set_volume_tool,
)
from podcast_mcp.mcp.tools.gui import open_gui_tool  # noqa: E402, F401
from podcast_mcp.mcp.tools.history import (  # noqa: E402, F401
    history_diff_tool,
    history_list,
    history_redo,
    history_restore_tool,
    history_snapshot_delete_tool,
    history_snapshot_rename_tool,
    history_snapshot_save_tool,
    history_snapshot_undelete_tool,
    history_status_tool,
    history_undo,
)
from podcast_mcp.mcp.tools.ingest import (  # noqa: E402, F401
    ingest_import_folder_tool,
    ingest_suggest_alignment_tool,
    ingest_verify_alignment_tool,
    play_compare_tool,
)
from podcast_mcp.mcp.tools.kits import (  # noqa: E402, F401
    kit_apply_tool,
    kit_list_tool,
    kit_offer_tool,
    kit_save_tool,
    kit_show_tool,
)
from podcast_mcp.mcp.tools.pipeline import (  # noqa: E402, F401
    apply_ducking_tool,
    bounce_audio_tool,
    cancel_export_tool,
    export_audio_tool,
    pipeline_analyze_tool,
    pipeline_get_config_tool,
    pipeline_run,
    pipeline_set_config_tool,
    render_final,
    render_preview,
    set_envelope,
)
from podcast_mcp.mcp.tools.play import (  # noqa: E402, F401
    audition_context_tool,
    play_ab_tool,
    play_ab_wavs_tool,
    play_audio_tool,
    play_compose_tool,
    play_pending_preview_tool,
    play_transcript_query_tool,
)
from podcast_mcp.mcp.tools.record import (  # noqa: E402, F401
    record_assign_track_tool,
    record_discard_take_tool,
    record_guests_see_notes_tool,
    record_land_tool,
    record_marker_tool,
    record_pause_tool,
    record_pre_roll_tool,
    record_refuse_removed_audio_tool,
    record_resume_tool,
    record_room_tone_tool,
    record_start_tool,
    record_state_tool,
    record_stop_tool,
    record_target_tool,
    record_tracks_tool,
    record_video_add_tool,
    record_video_delete_tool,
    record_video_tool,
)
from podcast_mcp.mcp.tools.review import (  # noqa: E402, F401
    accept_session_suggestion_tool,
    clear_review_approval_tool,
    create_record_room_tool,
    create_review_share_tool,
    deliver_record_invite_tool,
    deliver_review_share_tool,
    hear_session_suggestion_tool,
    list_review_versions_tool,
    list_session_suggestions_tool,
    list_session_takes_tool,
    publish_review_version_tool,
    review_approval_status_tool,
    revoke_record_room_tool,
    select_session_take_tool,
    set_active_review_version_tool,
    set_review_share_paused_tool,
    skip_session_suggestion_tool,
    update_listen_link_tool,
)
from podcast_mcp.mcp.tools.segments import (  # noqa: E402, F401
    segment_drift_tool,
    segment_insert_tool,
    segment_list_tool,
    segment_save_tool,
    segment_show_tool,
    segment_update_tool,
)
from podcast_mcp.mcp.tools.session import (  # noqa: E402, F401
    get_session_presence_tool,
    get_session_state_tool,
    seek_session_tool,
    set_session_mode_tool,
    set_session_playing_tool,
    set_session_region_tool,
    set_session_selection_tool,
    stop_session_tool,
)
from podcast_mcp.mcp.tools.timeline import (  # noqa: E402, F401
    add_chapter_tool,
    add_effect_tool,
    analyze_cleanup_tool,
    apply_fade_recommendations_tool,
    audio_diagnostics_tool,
    check_loudness_tool,
    clear_extracted_room_tone_bed_tool,
    crossfade_joins_tool,
    duplicate_segment_tool,
    extract_room_tone_bed_tool,
    fade_joins_tool,
    fill_with_room_tone_tool,
    insert_gap_tool,
    keep_room_tone_bed_tool,
    list_applied_edits_tool,
    list_chapters_tool,
    list_clips_tool,
    list_effects_tool,
    move_by_text_tool,
    move_clips_tool,
    move_segment_tool,
    recommend_fades_tool,
    remove_chapter_tool,
    remove_effect_tool,
    render_status_tool,
    replace_room_tone_bed_tool,
    ripple_delete_text_tool,
    ripple_delete_tool,
    set_clip_fade_tool,
    set_clip_gain_tool,
    set_clip_join_tool,
    set_clips_fade_tool,
    set_clips_gain_tool,
    set_effect_bypass_tool,
    set_join_fade_limit_tool,
    set_join_mode_tool,
    shorten_gaps_tool,
    split_clip_tool,
    strip_silence_tool,
    trim_clip_edge_tool,
    update_chapter_tool,
)
from podcast_mcp.mcp.tools.transcript import (  # noqa: E402, F401
    add_glossary_entry_tool,
    apply_glossary_entries_tool,
    apply_low_audibility_suppression_tool,
    apply_transcript_cleanup_tool,
    correct_transcript_phrase_tool,
    correct_transcript_tool,
    export_transcript,
    gate_overreach_tool,
    get_transcript,
    get_transcript_vocabulary_tool,
    list_exported_transcripts,
    list_glossary_entries_tool,
    low_audibility_words_tool,
    low_confidence_words_tool,
    precorrect_report_tool,
    precorrect_transcript_tool,
    remove_glossary_entry_tool,
    set_transcript_vocabulary_tool,
    set_word_automatic_tool,
    set_word_suppressed_tool,
    set_words_ignored_tool,
    suggest_glossary_entry_tool,
    transcribe_track,
    transcript_refine_brief_tool,
    transcript_refine_done_tool,
    transcript_refine_status_tool,
    transcript_refine_waive_tool,
    verify_transcript_tool,
)


def _parse_cli_args(argv: list[str] | None = None) -> tuple[bool, bool, str]:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("-h", "--help", action="store_true")
    parser.add_argument("-V", "--version", action="store_true")
    parser.add_argument("--profile", default=None)
    args, unknown = parser.parse_known_args(argv if argv is not None else sys.argv[1:])
    if unknown and not args.help and not args.version:
        raise SystemExit(f"unrecognized arguments: {' '.join(unknown)}")
    if args.help or args.version:
        return bool(args.help), bool(args.version), DEFAULT_MCP_PROFILE
    try:
        resolved = (
            normalize_mcp_profile(args.profile)
            if args.profile is not None
            else default_profile_from_env()
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    return False, False, resolved


def main(argv: list[str] | None = None) -> None:
    show_help, show_version, profile = _parse_cli_args(argv)
    if show_help:
        print(_HELP_TEXT)
        return
    if show_version:
        print(f"podcast-mcp {__version__}")
        return
    from podcast_mcp.mcp.studio_handoff import install_studio_handoff

    server = mcp if profile == DEFAULT_MCP_PROFILE else create_mcp_server(profile=profile)
    install_studio_handoff(server)
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
