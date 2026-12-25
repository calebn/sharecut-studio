"""Lazy export table for :mod:`podcast_mcp.services.media`."""

from __future__ import annotations

MODULE_BY_NAME: dict[str, str] = {
    "StorageModeError": "storage_modes",
    "StorageReport": "storage_summary",
    "StorageFiles": "storage_summary",
    "StorageStatus": "storage_modes",
    "active_features": "storage_modes",
    "ceiling_for": "storage_modes",
    "check_profile": "storage_modes",
    "list_profiles": "storage_modes",
    "parse_mode": "storage_modes",
    "parse_target": "storage_modes",
    "plan_storage": "storage_modes",
    "read_status": "storage_summary",
    "cloud_only_paths": "storage_summary",
    "read_panel": "storage_summary",
    "StoragePanel": "storage_summary",
    "StorageReportWire": "storage_summary",
    "FileProblem": "storage_summary",
    "connect_profile": "storage_connect",
    "remove_profile": "storage_modes",
    "add_profile": "storage_relocate",
    "set_mode": "storage_modes",
    "status_of": "storage_modes",
    "PROFILES_FILENAME": "storage_profiles",
    "SECRETS_FILENAME": "storage_profiles",
    "ByoCredentials": "storage_profiles",
    "ByoProfile": "storage_profiles",
    "ByoProfileError": "storage_profiles",
    "ByoProfileStore": "storage_profiles",
    "CollectResult": "storage_collect",
    "collect_media": "storage_collect",
    "ReleaseResult": "storage_release",
    "release_local": "storage_release",
    "RestoreResult": "storage_restore",
    "restore_local": "storage_restore",
    "RestoreUnderLockError": "restore_on_demand",
    "restore_freed": "restore_on_demand",
    "run_restore_job": "restore_on_demand",
    "announcing_restores": "storage_restore",
    "released_paths": "storage_record",
    "SourceRestoringError": "restore_on_demand",
    "StorageSyncError": "storage_sync",
    "SyncResult": "storage_sync",
    "SyncStep": "storage_sync",
    "sync_project": "storage_sync",
    "export_reaper_session": "daw_session",
    "daw_format_blocker": "daw_session",
    "export_daw_archive": "daw_session",
    "export_aaf_session": "daw_session",
    "export_audition_session": "daw_session",
    "WaveformStatusResult": "results",
    "WaveformLevel": "results",
    "WaveformEntry": "results",
    "UnavailableWaveformEntry": "results",
    "ReadyWaveformEntry": "results",
    "GeneratingWaveformEntry": "results",
    "accepted_proxy_chunk_path": "proxy_variants",
    "original_proxy_chunk_path": "proxy_original",
    "original_proxy_manifest": "proxy_original",
    "ensure_proxy_manifest": "proxy_variants",
    "project_basis": "proxy_variants",
    "proxy_manifest_payload": "proxy_variants",
    "BounceRequest": "bounce",
    "BounceService": "bounce",
    "ABORT_MPU_DAYS": "bucket_setup",
    "ADMIN_FILENAME": "bucket_setup",
    "EXPIRE_REC_UPLOADS_RULE_ID": "bucket_setup",
    "REC_UPLOADS_EXPIRE_DAYS": "bucket_setup",
    "REC_UPLOADS_PREFIX": "bucket_setup",
    "AdminCredentials": "bucket_setup",
    "BucketCorsResult": "bucket_setup",
    "BucketLifecycleResult": "bucket_setup",
    "BucketSetupError": "bucket_setup",
    "admin_config_path": "bucket_setup",
    "check_bucket_cors": "bucket_setup",
    "check_bucket_lifecycle": "bucket_setup",
    "guest_check": "bucket_setup",
    "load_admin_credentials": "bucket_setup",
    "make_admin_client": "bucket_setup",
    "part_checksum_support": "bucket_setup",
    "setup_bucket_cors": "bucket_setup",
    "setup_bucket_lifecycle": "bucket_setup",
    "IngestService": "ingest",
    "import_folder_report_to_dict": "ingest",
    "suggest_alignment_for_manifest": "ingest",
    "suggest_result_to_dict": "ingest",
    "verify_result_to_dict": "ingest",
    "write_alignment_report": "ingest",
    "ensure_audio_in_workspace": "media_store",
    "gui_media_chunk_max_bytes": "media_store",
    "gui_media_max_bytes": "media_store",
    "write_upload_chunk": "media_store",
    "UploadChunkDone": "media_store_results",
    "UploadChunkPending": "media_store_results",
    "UploadChunkStaged": "media_store_results",
    "UploadedFile": "media_store_results",
    "PublishedStagedMedia": "import_staging",
    "StagedMediaItem": "import_staging",
    "cancel_staged_batch": "import_staging",
    "cleanup_staged_batch_best_effort": "import_staging",
    "load_staged_item": "import_staging",
    "parse_stage_id": "import_staging",
    "publish_staged_items": "import_staging",
    "validate_batch_id": "import_staging",
    "record_raw_path": "media_store",
    "reserved_raw_paths": "media_store",
    "is_reserved_raw_path": "media_store",
    "cached_guest_cors": "object_store_cors",
    "cached_guest_put_cors": "object_store_cors",
    "CorsStatus": "object_store_cors",
    "cors_blocked_message": "object_store_cors",
    "cors_rule": "object_store_cors",
    "probe_guest_put_cors": "object_store_cors",
    "ensure_and_upload_all_proxies": "proxy_media",
    "delete_all_proxies_if_unused": "proxy_media",
    "ensure_track_proxy": "proxy_media",
    "presigned_proxy_urls": "proxy_media",
    "local_proxy_chunk_path": "proxy_media",
    "media_type_for_path": "review_media",
    "delete_object_store_object_if_unused": "review_media",
    "review_guest_audio_path": "review_media",
    "render_range_audio": "range_audio",
    "upload_review_version_to_object_store": "review_media",
    "presigned_review_audio_url": "review_media",
    "GlossaryAddResult": "glossary_learn_results",
    "GlossaryApplyResult": "glossary_learn_results",
    "GlossaryApplyTranscript": "glossary_learn_results",
    "GlossaryConflictError": "glossary_learn",
    "GlossaryEntryView": "glossary_learn_results",
    "GlossaryFullError": "glossary_learn",
    "GlossaryLearnService": "glossary_learn",
    "GlossaryListView": "glossary_learn_results",
    "GlossaryNotLearnableError": "glossary_learn",
    "WordListPlanStaleError": "glossary_learn",
    "GlossaryRemoveResult": "glossary_learn_results",
    "GlossarySuggestion": "glossary_learn_results",
    "SpeakerService": "speaker",
    "coerce_enrollment": "speaker",
    "PLAN_COMMAND": "speaker_plans",
    "SPLIT_COMMAND": "speaker_plans",
    "PlanKind": "speaker_plans",
    "SpeakerPlanService": "speaker_plans",
    "applied_report": "speaker_plans",
    "preview_report": "speaker_plans",
    "TranscriptContextBusyError": "transcript_precorrect",
    "TranscriptPrecorrectService": "transcript_precorrect",
    "VocabularyConflictError": "transcript_precorrect",
    "TranscriptChangedSinceReviewError": "transcript_refine",
    "TranscriptGateMovedError": "transcript_refine",
    "TranscriptRefineService": "transcript_refine",
    "StaleWaveformKeyError": "waveform",
    "WaveformBusyError": "waveform",
    "pcm_block": "waveform",
    "tile_bytes": "waveform",
    "waveform_status": "waveform",
    "schedule_track_waveforms": "waveform",
    "schedule_stem_waveforms": "waveform",
    "live_key": "waveform",
    "media_index": "waveform",
    "DownloadBusy": "streamed_download",
    "DownloadCancelled": "streamed_download",
    "DownloadHashMismatch": "streamed_download",
    "DownloadObjectChanged": "streamed_download",
    "DownloadObjectRejected": "streamed_download",
    "DownloadPaused": "streamed_download",
    "DownloadRangeFailed": "streamed_download",
    "DownloadResult": "streamed_download",
    "download_object_to_file": "streamed_download",
    "PINNED_OPENH264_DIGESTS": "openh264",
    "OpenH264HttpResponse": "openh264",
    "OpenH264PinnedDigest": "openh264",
    "OpenH264Service": "openh264",
    "OpenH264ServiceMutation": "openh264",
    "OpenH264ServiceStatus": "openh264",
    "OpenH264Transport": "openh264",
    "detect_openh264_platform": "openh264",
}

for _mod, _syms in (
    (
        "video_export",
        "VideoExportReadinessResult VideoHandoffExportResult ProjectChunkExportPlanResult "
        "SocialVideoClipPlanResult check_video_export_readiness export_video_handoff "
        "plan_project_video_export plan_project_social_clip",
    ),
    (
        "video_ingest",
        "ImportedCameraMediaResult CAMERA_FILE_TYPES ImportVideoCameraResult RelinkVideoMediaResult "
        "VideoImportOptions import_video_camera relink_camera_media",
    ),
    ("camera_batch_import", "CamerasImportResult CameraToImport RefusedCamera import_cameras"),
    ("camera_sync", "SyncCameraResult SyncEvidence camera_file_name sync_camera_to_track"),
    ("camera_remove", "RemoveCameraResult remove_camera"),
    ("camera_sound_sync", "CameraSoundSyncResult sync_cameras_from_sound"),
    ("_video_import_plan", "CameraImportPlan PlannedCameraFile plan_camera_import"),
    ("_video_piece_cache", "clear_pieces piece_storage"),
    (
        "_video_ingest_folder",
        "VendorChapterGroupView VendorFolderDiscoveryResult VendorPersonCandidate "
        "plan_vendor_video_folder",
    ),
    (
        "video_overlay_files",
        "KeptOverlayFile OverlayFile OverlayMediaKind keep_overlay_file overlay_file_types "
        "read_overlay_file",
    ),
    (
        "video_overlays",
        "OverlayEditOutcome OverlayPlanOptions OverlayEntryView OverlayListResult "
        "OverlayLayoutItemView OverlayLayoutPlanResult apply_add_overlay apply_move_overlay "
        "apply_remove_overlay apply_update_overlay list_project_overlays "
        "plan_project_overlay_layout",
    ),
    (
        "video_clip_previews",
        "ClipFile preview_file_seconds project_clip_files project_clip_quick_fps "
        "project_preview_quick_fps project_preview_sources resolve_preview_source",
    ),
    ("camera_timeline", "CameraTimeline camera_file_seconds camera_timelines picture_rows"),
    (
        "video_prepare",
        "CameraPrepareStatus PrepareState VideoPrepareQueue video_prepare_queue",
    ),
    (
        "video_proxies",
        "CacheEvictionResult CameraVideoSource ProxyBuildResult ProxyJobOutcome "
        "StillExtractResult VideoProxyService VideoProxyStorageStatus project_camera_quick_fps "
        "project_camera_sources project_has_cameras resolve_project_camera_source",
    ),
    ("review_picture_plan", "PicturePlan plan_review_picture"),
    ("shown_frame", "draw_shown_frame"),
    ("video_caption_pictures", "ProgramCaptionCue draw_caption_picture program_caption_timing"),
    ("video_overlay_pictures", "draw_overlay_picture"),
    (
        "video_program",
        "ProgramEditOutcome ProgramMode apply_director_params apply_pin_edit apply_program_mode "
        "apply_shot_framing",
    ),
    (
        "video_reframe",
        "AutoFraming AutoReframeResult FaceDetection FaceLandmarks Point2D ReframeConfig "
        "RenderedCaptionsResult SampledFrameDetections apply_camera_framing apply_captions "
        "apply_colors apply_font apply_outputs auto_reframe_camera find_auto_framing "
        "render_project_captions",
    ),
    (
        "video_render",
        "SocialClipRenderOptions SocialClipRenderResult VideoRenderOptions "
        "VideoRenderResult render_project_social_clip render_project_video",
    ),
    (
        "video_export_job",
        "SocialClipRequest VideoExportRequest check_video_export render_video_export "
        "social_clip_request",
    ),
    (
        "video_segment_landing",
        "CameraContinuityAuditResult LandVideoSegmentResult SegmentContinuitySpanResult "
        "SegmentLedgerAnchor SegmentReclaimEvaluationResult SegmentReclaimRequest "
        "SegmentTransportResult VideoSegmentSpec audit_camera_segment_continuity "
        "evaluate_segment_reclaim find_landed_segment land_video_segment "
        "segment_media_take_id select_segment_landing_transport",
    ),
    (
        "video_multipart",
        "BucketEvaluationRequest BucketLifecycleRuleSummary BucketPartLimits "
        "CompleteMultipartPartResult DownloadPauseSnapshotResult MultipartPartPlanResult "
        "MultipartRecordingKeySpec MultipartSessionQuotaResult MultipartUploadRequest "
        "RangeChunkFetcher RangeChunkResponse RecordingBucketEvaluationResult "
        "RecordingMultipartPlanResult StreamedDownloadServiceResult StreamedDownloadSpec "
        "UploadedPartRecord evaluate_recording_bucket plan_recording_multipart_upload "
        "verify_and_assemble_streamed_download",
    ),
    (
        "video_native_capture",
        "DEFAULT_PRESIGN_REFRESH_LEAD_SEC DEFAULT_PRESIGN_TTL_SEC BackgroundUploadStepResult "
        "IdleTimerDecisionResult IosPrivacyAuditResult IosPrivacyAuditSpec "
        "NativeCaptureBackendResult NativeCaptureSessionDecision NativeCaptureSessionRequest "
        "ThermalPolicyDecisionResult audit_ios_privacy_manifest "
        "evaluate_native_capture_session inspect_native_capture_backend",
    ),
):
    for _sym in _syms.split():
        MODULE_BY_NAME[_sym] = _mod
