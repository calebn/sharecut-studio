"""Named MCP tool profiles to keep tool lists focused and under client limits.

Many MCP clients enforce strict total-tool caps across enabled servers (notably
Cursor's 40-tool hard limit). Named profiles (``edit``, ``transcript``,
``review``, ``pipeline``, ``full``) let users and share links expose a scoped
<=40-tool slice for a workflow while keeping ``full`` as the default.
"""

from __future__ import annotations

from dataclasses import dataclass

from podcast_mcp import settings
from podcast_mcp.util.coded_error import CodedValueError

MCP_PROFILE_ENV_VAR = "PODCAST_MCP_PROFILE"

#: Lowest hard tool-count limit among major MCP clients (Cursor: 40 tools).
MCP_PROFILE_TOOL_CAP = 40

DEFAULT_MCP_PROFILE = "full"
MCP_PROFILE_NAMES: tuple[str, ...] = ("edit", "transcript", "review", "pipeline", "full")


@dataclass(frozen=True)
class McpProfileSpec:
    """Definition of one named MCP tool profile across host and remote servers."""

    name: str
    description: str
    host_tools: frozenset[str] | None
    remote_tools: frozenset[str] | None


_HOST_EDIT_TOOLS: frozenset[str] = frozenset(
    {
        # NL proposals, queries, and edit context (30 tools matching eval_nl_mcp.LIVE_TOOL_ALLOWLIST)
        "add_chapter_tool",
        "apply_ducking_tool",
        "apply_edit_plan_tool",
        "apply_edits",
        "audition_context_tool",
        "build_edit_context",
        "cut_text_match_tool",
        "cut_time_range_tool",
        "cut_utterance_tool",
        "cut_words_tool",
        "delete_clips_tool",
        "edit_impact_report_tool",
        "get_transcript",
        "list_chapters_tool",
        "list_clips_tool",
        "list_edit_decisions_tool",
        "preview_inaudible_cut_tool",
        "propose_edits",
        "propose_range_cut_tool",
        "remove_chapter_tool",
        "ripple_delete_text_tool",
        "ripple_delete_tool",
        "search_transcript_tool",
        "set_envelope",
        "shorten_gaps_tool",
        "suggest_handoff_cut_tool",
        "track_set_mute_tool",
        "update_pending_edit_tool",
        # Direct edit lifecycle, timeline clip manipulation, undo/redo, and preview audio
        "history_redo",
        "history_undo",
        "move_clips_tool",
        "play_pending_preview_tool",
        "propose_range_mute_tool",
        "reject_edits_tool",
        "revert_applied_edit_tool",
        "split_clip_tool",
        "trim_clip_edge_tool",
    }
)

_HOST_TRANSCRIPT_TOOLS: frozenset[str] = frozenset(
    {
        # ASR, reconcile, precorrect, refine, audition, correct, and transcript export
        "add_glossary_entry_tool",
        "apply_bleed_suppression_tool",
        "apply_low_audibility_suppression_tool",
        "apply_transcript_cleanup_tool",
        "audibility_map_tool",
        "bleed_words_tool",
        "correct_transcript_phrase_tool",
        "correct_transcript_tool",
        "export_transcript",
        "find_replace_transcript_tool",
        "flagged_words_tool",
        "gate_overreach_tool",
        "get_transcript",
        "get_transcript_vocabulary_tool",
        "list_exported_transcripts",
        "low_audibility_words_tool",
        "low_confidence_words_tool",
        "overlap_duplicates_tool",
        "precorrect_report_tool",
        "precorrect_transcript_tool",
        "reconcile_transcript_tool",
        "reconciliation_status_tool",
        "set_transcript_vocabulary_tool",
        "set_word_automatic_tool",
        "set_word_suppressed_tool",
        "set_word_timing_tool",
        "set_words_ignored_tool",
        "transcribe_track",
        "transcript_refine_brief_tool",
        "transcript_refine_done_tool",
        "transcript_refine_status_tool",
        "transcript_refine_waive_tool",
        "verify_transcript_tool",
        # Search, listen-first audition, and speaker attribution/labeling
        "play_audio_tool",
        "play_transcript_query_tool",
        "search_transcript_tool",
        "speaker_attribute_tool",
        "speaker_enroll_tool",
        "speaker_label_tool",
        "speaker_profiles_tool",
    }
)

_HOST_REVIEW_TOOLS: frozenset[str] = frozenset(
    {
        # Timeline review comments and action items
        "add_comment_action_tool",
        "add_comment_reply_tool",
        "add_comment_tool",
        "delete_comment_tool",
        "get_comment_tool",
        "list_comments_tool",
        "resolve_comment_tool",
        "set_comment_action_done_tool",
        "update_comment_tool",
        # Review shares, versions, live approval, and guest session suggestions
        "accept_session_suggestion_tool",
        "create_review_share_tool",
        "deliver_record_invite_tool",
        "deliver_review_share_tool",
        "hear_session_suggestion_tool",
        "list_review_versions_tool",
        "list_session_suggestions_tool",
        "publish_review_version_tool",
        "review_approval_status_tool",
        "set_active_review_version_tool",
        "skip_session_suggestion_tool",
        # Playback and audition
        "audition_context_tool",
        "play_ab_tool",
        "play_audio_tool",
        "play_compose_tool",
        "play_pending_preview_tool",
        "play_transcript_query_tool",
        # Pending review triage and transcript read
        "build_edit_context",
        "get_transcript",
        "list_edit_decisions_tool",
        "reject_edits_tool",
        "search_transcript_tool",
        # Studio live session sync, document commands, and GUI handoff
        "get_session_presence_tool",
        "get_session_state_tool",
        "open_gui_tool",
        "seek_session_tool",
        "set_session_mode_tool",
        "set_session_playing_tool",
        "set_session_region_tool",
        "stop_session_tool",
        "submit_document_command_tool",
    }
)

_HOST_PIPELINE_TOOLS: frozenset[str] = frozenset(
    {
        # Pipeline configuration, analysis, execution, render, and export
        "apply_ducking_tool",
        "bounce_audio_tool",
        "export_audio_tool",
        "pipeline_analyze_tool",
        "pipeline_get_config_tool",
        "pipeline_run",
        "pipeline_set_config_tool",
        "render_final",
        "render_preview",
        "render_status_tool",
        # Episode tracks and timeline inspection
        "episode_create",
        "list_clips_tool",
        "track_add",
        "track_set_meta_tool",
        "track_set_mute_tool",
        "track_set_volume_tool",
        # Ingest and alignment
        "align_brief_tool",
        "align_done_tool",
        "align_status_tool",
        "align_waive_tool",
        "ingest_import_folder_tool",
        "ingest_suggest_alignment_tool",
        "ingest_verify_alignment_tool",
        "play_compare_tool",
        # Cleanup, FX, bleed, room tone, diagnostics, loudness, and model assets
        "add_effect_tool",
        "change_effect_tool",
        "analyze_cleanup_tool",
        "audio_diagnostics_tool",
        "audition_context_tool",
        "check_loudness_tool",
        "debleed_tracks_tool",
        "diagnose_bleed_tool",
        "extract_room_tone_bed_tool",
        "list_effects_tool",
        "model_download",
        "model_download_status",
        "remove_effect_tool",
        "replace_room_tone_bed_tool",
        "set_effect_bypass_tool",
        "set_track_debleed_tool",
    }
)

_REMOTE_EDIT_TOOLS: frozenset[str] = frozenset(
    {
        "guest_add_comment",
        "guest_add_reply",
        "guest_approve_review",
        "guest_audio_info",
        "guest_audition_context",
        "guest_clear_review_approval",
        "guest_edit_impact",
        "guest_get_project",
        "guest_get_review_approval",
        "guest_get_review_summary",
        "guest_get_session_presence",
        "guest_list_applied_edits",
        "guest_list_clips",
        "guest_list_comments",
        "guest_list_pending_edits",
        "guest_pending_preview",
        "guest_render_preview",
        "guest_render_preview_job",
        "guest_render_status",
        "guest_search_transcript",
        "guest_set_action_done",
        "guest_social_clips",
        "guest_submit_document_command",
        "guest_upload_media",
    }
)

_REMOTE_TRANSCRIPT_TOOLS: frozenset[str] = frozenset(
    {
        "guest_audio_info",
        "guest_audition_context",
        "guest_get_project",
        "guest_list_clips",
        "guest_search_transcript",
        "guest_speaker_job",
        "guest_speaker_job_cancel",
        "guest_speaker_move_lane_span",
        "guest_speaker_split",
        "guest_speaker_status",
        "guest_submit_document_command",
        "guest_transcript_export",
        "guest_transcript_refine_done",
        "guest_transcript_refine_status",
        "guest_transcript_refine_waive",
        "guest_transcript_replacement_preview",
        "guest_transcript_vocabulary_get",
        "guest_transcript_vocabulary_put",
        "guest_transcript_word_timing_context",
    }
)

_REMOTE_REVIEW_TOOLS: frozenset[str] = frozenset(
    {
        "guest_add_comment",
        "guest_add_reply",
        "guest_approve_review",
        "guest_audio_info",
        "guest_audition_context",
        "guest_clear_review_approval",
        "guest_edit_impact",
        "guest_get_project",
        "guest_get_review_approval",
        "guest_get_review_summary",
        "guest_get_session_presence",
        "guest_list_applied_edits",
        "guest_list_clips",
        "guest_list_comments",
        "guest_list_pending_edits",
        "guest_pending_preview",
        "guest_render_status",
        "guest_search_transcript",
        "guest_set_action_done",
        "guest_submit_document_command",
    }
)

_REMOTE_PIPELINE_TOOLS: frozenset[str] = frozenset(
    {
        "guest_audio_info",
        "guest_audition_context",
        "guest_export_job",
        "guest_export_job_cancel",
        "guest_export_start",
        "guest_export_status",
        "guest_get_project",
        "guest_list_clips",
        "guest_pipeline_job",
        "guest_pipeline_job_cancel",
        "guest_pipeline_run",
        "guest_pipeline_status",
        "guest_render_preview",
        "guest_render_preview_job",
        "guest_render_status",
        "guest_speaker_job",
        "guest_speaker_job_cancel",
        "guest_speaker_move_lane_span",
        "guest_speaker_split",
        "guest_speaker_status",
        "guest_upload_media",
    }
)

MCP_PROFILES: dict[str, McpProfileSpec] = {
    "edit": McpProfileSpec(
        name="edit",
        description=(
            "Dialogue and timeline editing: NL cuts, clip operations, pending edit "
            "reject (an agent's own only), audition preview, and undo/redo (an agent moves only its own head step, and none with review on)."
        ),
        host_tools=_HOST_EDIT_TOOLS,
        remote_tools=_REMOTE_EDIT_TOOLS,
    ),
    "transcript": McpProfileSpec(
        name="transcript",
        description=(
            "Transcript workflow: ASR transcription, reconcile, precorrect, refine, "
            "word fixes, speaker attribution, and transcript exports."
        ),
        host_tools=_HOST_TRANSCRIPT_TOOLS,
        remote_tools=_REMOTE_TRANSCRIPT_TOOLS,
    ),
    "review": McpProfileSpec(
        name="review",
        description=(
            "Collaborative review: shares, review versions, timeline comments/actions, "
            "session suggestions, audition playback, and Studio session sync."
        ),
        host_tools=_HOST_REVIEW_TOOLS,
        remote_tools=_REMOTE_REVIEW_TOOLS,
    ),
    "pipeline": McpProfileSpec(
        name="pipeline",
        description=(
            "Audio pipeline: ingest/alignment, cleanup/FX, bleed reduction, room tone, "
            "diagnostics, loudness check, render, and audio export."
        ),
        host_tools=_HOST_PIPELINE_TOOLS,
        remote_tools=_REMOTE_PIPELINE_TOOLS,
    ),
    "full": McpProfileSpec(
        name="full",
        description="All registered MCP tools (default).",
        host_tools=None,
        remote_tools=None,
    ),
}


def normalize_mcp_profile(profile: str | None) -> str:
    """Validate and normalize a profile name (empty/None resolves to ``full``)."""
    if profile is None:
        return DEFAULT_MCP_PROFILE
    cleaned = str(profile).strip().lower()
    if not cleaned:
        return DEFAULT_MCP_PROFILE
    if cleaned not in MCP_PROFILES:
        supported = ", ".join(MCP_PROFILE_NAMES)
        raise CodedValueError(
            f"unknown MCP profile {profile!r}. Choose one of: {supported}.",
            code="mcp_profile_unknown",
        )
    return cleaned


def default_profile_from_env() -> str:
    """Return the validated default profile from ``PODCAST_MCP_PROFILE`` (or ``full``)."""
    raw = settings.value(MCP_PROFILE_ENV_VAR)
    return normalize_mcp_profile(raw)


def host_profile_tools(profile: str | None) -> frozenset[str] | None:
    """Return the host-server tool allowlist for *profile*, or ``None`` for ``full``."""
    return MCP_PROFILES[normalize_mcp_profile(profile)].host_tools


def remote_profile_tools(profile: str | None) -> frozenset[str] | None:
    """Return the remote guest MCP tool allowlist for *profile*, or ``None`` for ``full``."""
    return MCP_PROFILES[normalize_mcp_profile(profile)].remote_tools


def filter_guest_tools_for_profile(
    allowed: frozenset[str],
    profile: str | None,
) -> frozenset[str]:
    """Narrow a capability-allowed guest tool set by *profile* (never widens)."""
    scoped = remote_profile_tools(profile)
    if scoped is None:
        return allowed
    return allowed & scoped


def mcp_url_query_suffix(profile: object) -> str:
    """Return ``?profile=<name>`` for scoped profiles, or ``""`` for ``full``/unset."""
    if not isinstance(profile, str):
        return ""
    cleaned = profile.strip().lower()
    if not cleaned or cleaned == DEFAULT_MCP_PROFILE:
        return ""
    return f"?profile={cleaned}"
