"""Lazy export map for ``podcast_mcp.services.collaboration``."""

from __future__ import annotations

MODULE_BY_NAME = {
    "DEFAULT_TRANSCRIPT_EXPORT_FORMATS": "guest_requests",
    "GUEST_ENROLLMENT_SECONDS_PER_SPEAKER": "guest_requests",
    "GUEST_ENROLLMENT_SECONDS_TOTAL": "guest_requests",
    "GUEST_ENROLLMENT_SPANS_MAX": "guest_requests",
    "GUEST_ID_MAX_CHARS": "guest_requests",
    "GUEST_MAX_SPEAKERS": "guest_requests",
    "GUEST_NOTE_MAX_CHARS": "guest_requests",
    "GUEST_SEARCH_MAX_CHARS": "guest_requests",
    "GUEST_SEARCH_MAX_WORDS": "guest_requests",
    "GUEST_SPEAKER_NAME_MAX_CHARS": "guest_requests",
    "GUEST_STEP_NAME_MAX_CHARS": "guest_requests",
    "EnrollmentSpans": "guest_requests",
    "FeedGuestEditRequest": "guest_requests",
    "GuestEditImpactRequest": "guest_requests",
    "GuestExpectedTimingWord": "guest_requests",
    "GuestExportRequest": "guest_requests",
    "GuestJobRequest": "guest_requests",
    "GuestNote": "guest_requests",
    "GuestPipelineRunRequest": "guest_requests",
    "GuestRefineDoneRequest": "guest_requests",
    "GuestRefineWaiveRequest": "guest_requests",
    "GuestReplacementPreviewRequest": "guest_requests",
    "GuestRequest": "guest_requests",
    "GuestRunnableStepName": "guest_requests",
    "GuestSocialClipsRequest": "guest_requests",
    "GuestSpeakerMoveLaneSpanRequest": "guest_requests",
    "GuestSpeakerSplitRequest": "guest_requests",
    "GuestStepName": "guest_requests",
    "GuestTranscriptExportRequest": "guest_requests",
    "GuestVocabularyPutRequest": "guest_requests",
    "GuestWordTimingContextRequest": "guest_requests",
    "GuestWordTimingTarget": "guest_requests",
    "ShareActionDoneRequest": "guest_requests",
    "ShareCommentRequest": "guest_requests",
    "ShareReplyRequest": "guest_requests",
    "SpeakerName": "guest_requests",
    "TranscriptFormat": "guest_requests",
    "VocabularyEntry": "guest_requests",
    "GuestEditImpactResult": "guest_results",
    "GuestEditImpactView": "guest_results",
    "GuestEditSegment": "guest_results",
    "GuestExportArchiveInfo": "guest_results",
    "GuestExportedFileRow": "guest_results",
    "GuestExportFileEntry": "guest_results",
    "GuestExportFilesResult": "guest_results",
    "GuestExportFilesRevisionView": "guest_results",
    "GuestExportFilesView": "guest_results",
    "GuestExportTranscriptView": "guest_results",
    "GuestJobEnvelope": "guest_results",
    "GuestLaneMuteRegion": "guest_results",
    "GuestMarkdownView": "guest_results",
    "GuestMoveLaneSpanResult": "guest_results",
    "GuestRefineView": "guest_results",
    "GuestSocialClipCandidate": "guest_results",
    "GuestSocialClipsView": "guest_results",
    "GuestTranscriptPreviewTurn": "guest_results",
    "GuestVocabularyView": "guest_results",
    "guest_word_timing_context": "guest_transcript_ops",
    "guest_vocabulary": "guest_transcript_ops",
    "guest_save_vocabulary": "guest_transcript_ops",
    "guest_replacement_preview": "guest_transcript_ops",
    "guest_refine_waive": "guest_transcript_ops",
    "guest_refine_status": "guest_transcript_ops",
    "guest_refine_done": "guest_transcript_ops",
    "guest_export_transcript": "guest_transcript_ops",
    "export_slot": "guest_transcript_ops",
    "guest_deliver_status_view": "guest_insight_ops",
    "drop_private_comments": "guest_scope",
    "hidden_edit_ids": "guest_scope",
    "guest_edit_impact_view": "guest_insight_ops",
    "unlink_edits": "guest_scope",
    "refuse_unseen_comment": "guest_scope",
    "host_only_comment_ids": "guest_scope",
    "private_comment_ids": "guest_scope",
    "unlink_hidden_in_event": "guest_scope",
    "guest_social_clip_view": "guest_insight_ops",
    "GuestRefusal": "guest_project_ops",
    "frozen_guest_event": "frozen_view",
    "frozen_snapshot_for": "frozen_view",
    "ShareFrozenState": "frozen_view",
    "guest_cancel_job": "guest_project_ops",
    "guest_export_files_view": "guest_project_ops",
    "guest_job_status_view": "guest_project_ops",
    "guest_move_lane_span": "guest_project_ops",
    "guest_only_keys": "guest_project_ops",
    "guest_projected_job": "guest_project_ops",
    "guest_start_export": "guest_project_ops",
    "guest_start_pipeline_run": "guest_project_ops",
    "guest_start_render_preview": "guest_project_ops",
    "guest_start_speaker_split": "guest_project_ops",
    "lookup_guest_job": "guest_project_ops",
    "follow_moved_episode": "moved_shares",
    "create_listen_link": "listen_link",
    "get_or_publish_listen_version": "listen_link",
    "undo_listen_link_update": "listen_link",
    "update_listen_link": "listen_link",
    "validate_listen_create_options": "listen_link",
    "ListenUndoOutcome": "listen_link",
    "ListenUpdateOutcome": "listen_link",
    "ListenConflictsError": "share_registry_listen",
    "NotListenLinkError": "share_registry_listen",
    "PausedViewUnavailableError": "share_pause",
    "SharePausedError": "share_pause",
    "SharePauseNotLiveError": "share_pause",
    "set_share_paused": "share_pause",
    "snapshot_for_share": "share_pause",
    "ReviewService": "review",
    "SessionControlService": "session_control",
    "ShareService": "share",
    "ShareSource": "share_capabilities",
    "FailureKind": "tunnel_failure",
    "TunnelError": "tunnel_failure",
    "TunnelPhase": "tunnel_status",
    "TunnelState": "tunnel_status",
    "TunnelSupervisor": "tunnel_supervisor",
    "build_share_head_tags": "share_page",
    "GUEST_OWNER_ROUTES": "guest_routes",
    "GuestRoute": "guest_routes",
    "guest_owner_route": "guest_routes",
    "guest_progress_hub": "guest_progress",
    "guest_ws_progress_sink": "guest_progress",
    "inject_share_document_head": "share_page",
    "refuse_frozen_command": "frozen_view",
    "refuse_if_frozen": "frozen_view",
    "record_bootstrap": "record_share",
    "record_ice_servers_for_host": "record_share",
    "record_ice_servers_for_share": "record_share",
    "IceProviderFetcher": "ice_config",
    "IceServerDict": "ice_config",
    "RecordIceServersBundle": "record_share",
    "resolve_ice_servers": "ice_config",
    "sanitize_ice_scope": "ice_config",
    "validate_ice_url": "ice_config",
    "render_record_spa_html": "share_page",
    "render_share_spa_html": "share_page",
    "read_tunnel_status": "tunnel_status",
    "reset_guest_progress_hub": "guest_progress",
    "run_tunnel_sync": "tunnel",
    "word_recordings": "transcript_words",
    "words_op": "transcript_words",
    "scrub_guest_progress_text": "guest_progress",
    "episode_peaks": "review_peaks",
    "review_peaks_target": "review_peaks",
    "share_cancel_staged_media": "share_media",
    "share_public_origin": "share_page",
    "share_upload_media": "share_media",
    "GuestFileSignature": "share_results",
    "GuestHistoryState": "share_results",
    "GuestNewerVersion": "share_results",
    "GuestReviewMeta": "share_results",
    "GuestReviewVersion": "share_results",
    "PresentedShare": "share_results",
    "PresentedShareWithInvites": "share_results",
    "RecordBootstrapBuild": "share_results",
    "RecordBootstrapEpisode": "share_results",
    "RecordBootstrapLivePayload": "share_results",
    "RecordBootstrapPayload": "share_results",
    "RecordBootstrapRecoveryPayload": "share_results",
    "RecordBootstrapRoomCaps": "share_results",
    "RecordRecoveryBootstrapTake": "share_results",
    "RecordRecoveryUploadStatus": "share_results",
    "RecordRoomCreated": "share_results",
    "ReviewActiveResult": "share_results",
    "ReviewVersionResult": "share_results",
    "ReviewVersionView": "share_results",
    "RevokedRoom": "share_results",
    "RevokedShare": "share_results",
    "ShareDawMeta": "share_results",
    "ShareInviteRevoked": "share_results",
    "SharePendingPreviewInfo": "share_results",
    "ShareProjectView": "share_results",
    "ShareRegistryRow": "share_results",
    "ShareWarning": "share_results",
    "TunnelStatusRecord": "share_results",
    "SHARE_KIND_RECORD": "share_registry",
    "RecordRoomConflictError": "share_registry",
    "RestoreWindowClosedError": "share_registry",
    "ShareExpiredError": "share_registry",
    "SHARE_KIND_REVIEW": "share_registry",
    "SqliteShareRegistry": "share_registry",
    "backup_share_registry": "share_registry",
    "default_share_registry_db_path": "share_registry",
    "get_share_registry": "share_registry",
    "share_is_usable": "share_registry",
    "LiveApprovalService": "live_approval",
    "effective_review_version_id": "review_shares",
    "list_shares": "review_shares",
    "list_usable_shares": "review_shares",
    "share_holds_media": "review_shares",
    "MixUnavailableError": "review_versions",
    "encode_version_mp3": "review_versions",
    "get_version": "review_versions",
    "version_audio_path": "review_versions",
    "version_mp3_path": "review_versions",
    "ALL_CAPABILITIES": "share_capabilities",
    "CAP_ACTION": "share_capabilities",
    "CAP_COMMENT": "share_capabilities",
    "CAP_EDIT": "share_capabilities",
    "CAP_JOIN": "share_capabilities",
    "CAP_MCP": "share_capabilities",
    "CAP_MONITOR": "share_capabilities",
    "CAP_PLAY": "share_capabilities",
    "CAP_RECOVER": "share_capabilities",
    "CAP_REPLY": "share_capabilities",
    "CAP_SUGGEST": "share_capabilities",
    "CAP_VIDEO": "share_capabilities",
    "CAP_VIEW": "share_capabilities",
    "DEFAULT_CAPABILITIES": "share_capabilities",
    "GuestView": "share_capabilities",
    "GuestWords": "share_capabilities",
    "ReviewRole": "share_capabilities",
    "RECORD_ROLE_PRESETS": "share_capabilities",
    "RECORD_ROLE_RECOVERY": "share_capabilities",
    "REVIEW_ROLE_CAPABILITIES": "share_capabilities",
    "capabilities_for_role": "share_capabilities",
    "has_capability": "share_capabilities",
    "is_live_record_role": "share_capabilities",
    "is_recovery_record_role": "share_capabilities",
    "review_role_for_capabilities": "share_capabilities",
    "share_author": "share_capabilities",
    "share_id_of": "share_capabilities",
    "SHARE_ACTOR_PREFIX": "share_capabilities",
    "share_review_source": "share_capabilities",
}


_SHARE_EXPORTS = {
    "assistant_link": (
        "REFUSING_RULES Rule assistant_link_refusal hidden_from_caller "
        "refuse_on_assistant_link rule_for_request rule_for_tool"
    ),
    "delegated_sharing": (
        "DEFAULT_SCOPED_APPROVAL_TTL_HOURS DelegatedSharingAction DelegatedSharingDecision "
        "DelegatedSharingSurface DelegatedSharingVerdict authorize_delegated_sharing "
        "current_host_approval_causation default_scoped_approval_expiry "
        "grant_delegated_sharing_approval host_approved_replay launch_scope_key "
        "launch_scope_keys launch_viewer_for_sharing list_delegated_sharing_activity "
        "list_delegated_sharing_approvals normalize_bind_host record_delegated_sharing_activity "
        "require_delegated_sharing_allowed revoke_delegated_sharing_approval"
    ),
    "delegated_sharing_store": (
        "DelegatedSharingActivityRow DelegatedSharingActivityWire DelegatedSharingGrant "
        "DelegatedSharingGrantWire DelegatedSharingStore PriorGrantState SharingApprovalLookup "
        "open_delegated_sharing_store parse_utc_timestamp"
    ),
    "record_delivery": (
        "KeyResolverFn RecordInviteDeliveryRequest RecordInviteDeliveryResult deliver_record_invite"
    ),
    "record_invite_keys": (
        "HANDOFF_RECORD_INVITE_KEYS_PATH HostInviteKeyBroker RecordInviteKeyMaterial "
        "attach_e2ee_fragment get_host_invite_key_broker request_studio_host_invite_keys "
        "resolve_live_record_invite_keys validate_invite_key_material workspace_broker_key"
    ),
    "relay_cli": "RelayCliService RelayCliView",
    "share_access": (
        "admitted_share_workspace lookup_share open_resolved_share_workspace open_share_workspace "
        "require_share_cap require_share_edit share_allows_mcp share_episode_name"
    ),
    "share_cli_flows": (
        "CliShareCreateOutcome CliShareCreateRequest RecordRoomCreateOutcome "
        "RecordTokenCreateOutcome ReviewShareCreateOutcome ShareCliUsageError "
        "ShareInviteNotFoundError create_cli_share invite_share_acl revoke_project_share "
        "revoke_share_acl"
    ),
    "share_comments": "share_add_comment share_add_reply share_set_action_done",
    "share_delivery": (
        "LanLaunchSummary ProbeFn ProbeOutcome RelayCapacityReport ReviewShareDeliveryRequest "
        "ShareDeliveryCheck ShareDeliveryResult ShareQrResult assess_share_delivery "
        "deliver_review_share relay_capacity_report share_qr_for_host"
    ),
    "share_playback": (
        "resolve_share_audio_redirect share_audio_path share_daw_audio_path "
        "share_daw_waveform_snap share_daw_waveform_status share_daw_waveform_tiles "
        "share_proxy_chunk_path share_proxy_chunk_url share_proxy_manifest share_selected_range_audio"
    ),
    "share_preview": (
        "share_audition_context_cached share_audition_context_image "
        "share_audition_context_image_cached share_audition_context_info "
        "share_pending_preview_image share_pending_preview_image_cached "
        "share_pending_preview_info share_pending_preview_span share_pending_preview_wav "
        "share_pending_preview_wav_cached"
    ),
    "share_record_mint": "RecordStaleLinksError",
    "share_sanitize": (
        "drop_absolute_path_strings guest_words sanitize_guest_document_event "
        "sanitize_guest_project_view sanitize_guest_session_event "
        "sanitize_guest_session_snapshot"
    ),
    "share_service_base": "sweep_all_pending",
    "share_views": (
        "frozen_guest_document_state share_daw_meta share_daw_project_view share_project_view"
    ),
}
MODULE_BY_NAME |= {name: mod for mod, names in _SHARE_EXPORTS.items() for name in names.split()}
