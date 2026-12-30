"""Fields of the models a source cut reaches through sections ``_cut_copy`` shares.

Each is read-only on the cut path (tests/test_cut_copy_write_scope.py hashes the input around
every shape of cut). Listing a new field here says the same; a field a cut writes needs a
copy in ``SECTION_COPIES`` instead.
"""

from __future__ import annotations

SHARED_FIELDS: dict[str, str] = {
    "Camera": ("follows_track_id framing id label media wide"),
    "CameraMedia": ("id kind label left_sync source_id sync"),
    "CameraSync": (
        "confidence confirmed drift_ppm id lead_source_id lip_offset_ms method offset_sec steps"
    ),
    "CaptionSettings": ("enabled max_lines style_id"),
    "Director": (
        "enabled interjection_sec lead_in_sec max_shot_sec min_shot_sec recut_window_sec ruleset"
    ),
    "FrameBox": ("aspect cx cy whole zoom"),
    "MediaStorage": ("bookmark mode quick_fp remote sha256 size_bytes"),
    "Overlay": ("align end framing id kind name ref sound source_start start subtitle z"),
    "OverlaySound": ("fade_in_ms fade_out_ms gain_db moved_clips ref volume_set"),
    "Program": ("captions colors director font outputs overlays shots"),
    "ProgramOutput": ("aspect fps_den fps_num framing_default id preset social_candidate_id"),
    "RemoteCopy": ("key profile released sha256 size_bytes verified_at"),
    "Shot": ("also cam end framing id reason reviewed source start"),
    "SyncStep": ("at_sec delta_sec"),
    "VideoColors": ("box highlight text"),
    "VideoStreamInfo": (
        "codec color duration_sec fps_den fps_num frame_count hdr height pix_fmt rotation sar_den sar_num start_pts_sec timecode vfr width"
    ),
    "AppliedEditRecord": (
        "applied_at applied_by boundary_mode crossfade_ms cut_confidence decision_ids id inverse operation "
        "params reason source_end source_start timeline_end timeline_start track_ids "
        "triage_rationale triage_source"
    ),
    "AnchorBefore": (
        "chapter comment end id index kind overlay post_end post_start shot social_clip source start "
        "track_id"
    ),
    "BalanceBasis": ("digest measured_lufs speech_gated"),
    "ClearExtractedBed": ("kind tracks"),
    "EdgeFade": ("fade_ms join_in_mode side source_id source_sec track_id"),
    "ExtractedBedEntry": ("file_sha256 path track_id"),
    "GateFill": (
        "audio_stream fade_ms filled_sec holes level_db media_mtime_ns media_size noise_db path "
        "source"
    ),
    "GateFillBefore": ("applied_gate_fill prev_gate_fill track_id"),
    "ProjectStorage": ("byo_profile mode target workspace_id"),
    "ReinsertClips": ("anchors duration_sec edges kind levels pad still_curves tracks"),
    "ReinsertPad": ("clip_ids kind offset_from_seam sec"),
    "RejoinSplit": ("kind pairs"),
    "RestoreGateFill": ("kind tracks"),
    "RestoreTrackLevels": ("kind tracks"),
    "SeamLevels": ("after decision_id first last level_in level_out parameter points track_id"),
    "SourceEdge": ("sec source_id"),
    "SplitClipPair": (
        "expected_gap_sec left_clip_id original_clip_id original_timing right_clip_id "
        "source_id split_source_sec track_id"
    ),
    "TrackLevelBefore": (
        "applied_balance_basis applied_gain_db prev_balance_basis prev_gain_db track_id"
    ),
    "TrackSeam": ("post pre removed track_id"),
    "UnmuteSource": ("kind spans"),
    "UnmuteSpan": ("end source_id start track_id"),
    "ArchivedTranscriptWord": ("ordinal word"),
    "AutomationEnvelope": ("parameter points track_id"),
    "AutomationPoint": ("id time value"),
    "BoundPad": ("geometry lanes"),
    "BoundPadLane": (
        "bed_failure bed_rejected_checks digest end file_sec kind near_sec near_source_id "
        "rel_path request_sec rms_db seed_sec source_id speech_prob start"
    ),
    "ChapterMarker": ("image_url time title"),
    "ChapterProposal": ("end time title url"),
    "Clip": (
        "auto_reduction bleed_restore fade_in_curve fade_in_ms fade_out_curve fade_out_ms "
        "gain_db id join_in_mode mute_regions segment_ref source_end source_id source_start "
        "timeline_start timing track_id"
    ),
    "ClipBleedRestore": ("regions source_sha256"),
    "ClipMuteRegion": ("end_s fade_in_ms fade_out_ms fill gain_db start_s"),
    "ClipTiming": ("drift_ppm evidence kind method steps"),
    "CombinedTranscript": ("utterances"),
    "CombinedUtterance": ("end source_id speaker start text track_id"),
    "CommandProposal": (
        "base_head_id command_type overrides_audio_checks payload proposed_command_id summary"
    ),
    "CommentActionItem": ("completed_at completed_by done id text"),
    "CommentReply": ("author body created_at id"),
    "CommentSourceAnchor": ("source_end source_id source_start track_id"),
    "CommentTimeMention": (
        "audio_removed char_end char_start original_text reply_id source_anchors timeline_sec"
    ),
    "CutSpeech": ("spans tracks"),
    "CutSpeechTrack": ("sound_spans speaker track_id words"),
    "CutSpeechWord": ("text timeline_end timeline_start"),
    "DebleedBefore": ("applied_debleed prev_debleed track_id"),
    "DebleedSpan": ("depth_db end_s start_s"),
    "DocumentSyncSection": "last_command guest_post_receipts",  # Source cuts write neither.
    "DuckingProposal": (
        "attack_sec depth_db dialogue_track_ids expected_plan_token expected_points "
        "hold_sec min_gap_sec min_speech_sec plan_token point_count region_count "
        "release_sec resolved_depth_db target_track_ids track_ids"
    ),
    "EnvelopePoint": ("id time value"),
    "EnvelopeProposal": ("expected_points point_count points track_id"),
    "FeedSection": ("first_exported_at guid pins show_id"),
    "Pin": ("basis by value"),
    "ExactRangeTarget": ("clips intervals kind media_seals track_ids"),
    "HistoryEntry": ("author created_at id label operation params snapshot_file undone_by"),
    "InsertAnchor": ("at_sec kind offset_s side source_id source_sec track_id"),
    "MixSection": ("automation_envelopes processing_chains"),
    "PipelineRun": ("id started_at steps"),
    "PipelineStepLog": ("finished_at message started_at status step"),
    "ProcessingChain": ("effects track_id"),
    "ProcessingEffect": ("bypass effect params"),
    "ProjectHistory": ("cursor entries snapshots"),
    "ProxyClipBasis": (
        "origin_track_id source_end source_id source_start timeline_end timeline_start track_id"
    ),
    "ProxyManifestGeneration": ("artifacts occurrences project_basis revision tracks"),
    "ProxyOccurrenceBinding": ("artifact_id bakes_mutes output_track_id"),
    "ProxyProjectBasis": ("clips history_head_id render_hashes"),
    "ProxyPublishedArtifact": (
        "bitrate_kbps chunk_count chunk_sec chunk_sha256 codec context_track_id duration_sec "
        "hash input_hash object_store_prefix object_store_uploaded_at overlap_ms"
    ),
    "QuietSpan": ("end_s start_s"),
    "RangeInterval": ("end start"),
    "RecordSessionRecord": ("name number session_id target_kind"),
    "RenderArtifacts": ("mastered premix"),
    "RenderInvalidation": ("at id reason timeline_end timeline_start track_ids"),
    "RenderSection": (
        "artifacts invalidations last_completed_step last_reconciliation_hash pipeline_runs "
        "proxy_manifests reconciliation_stale"
    ),
    "RestoreDebleed": ("kind tracks"),
    "ReviewMixVersion": (
        "audio_relpath created_at duration_sec edit_head_id id label mp3_relpath object_store_key "
        "object_store_uploaded_at sha256 source"
    ),
    "RoomToneFill": ("end_s source_id start_s"),
    "SavedDocumentCommand": (
        "base_server_seq causation_id client_id client_seq command_id payload role type"
    ),
    "TimingStep": ("at delta_sec quiet"),
    "SavedSnapshot": ("author created_at deleted_at entry_id id name snapshot_file"),
    "ContextLeaf": ("over value"),
    "EpisodeSetup": ("context sign_offs"),
    "SignOff": ("accepted_drift accepted_plan_digest fingerprint notes source status updated_at"),
    "SegmentRef": ("content_sha256 segment_id version"),
    "SessionSuggestion": (
        "anchor at_sec end_anchor from_sec id kind room_tone selected_take session_id session_number "
        "status takes to_sec track_follows track_ids"
    ),
    "SocialClipCandidate": (
        "approved author caption_suggestion end exported_path id reasons review_required score "
        "speaker start title_suggestion track_id transcript_excerpt"
    ),
    "SocialSection": ("clip_candidates"),
    "SoundActionRecord": ("action end_s source_id start_s track_id"),
    "SourceClippingRegion": ("end_s start_s"),
    "SourceRecording": (
        "channels clipping_regions clipping_truncated duration_sec id label offset_sec path "
        "sample_rate speaker storage video"
    ),
    "SourceSpan": ("end_s start_s"),
    "SpeakerIngestAlignment": ("align_method content_align_sec session_start_in_file_sec"),
    "SpeakerSplit": ("backend crosstalk_lane crosstalk_mode id lanes media_path method turns"),
    "SpeakerTurnRecord": ("confidence end_s speakers start_s"),
    "StagedComment": ("author body id recording_ms timeline_offset_s"),
    "StagedRoomTone": ("channels duration_s path sample_rate source_id track_id track_label"),
    "StagedTake": (
        "comments duration_s offset_s segment_index source_id take_index track_id track_label"
    ),
    "TimelineComment": (
        "action_items anchored_revision audio_removed author body created_at edit_decision_id "
        "id replies resolved resolved_at resolved_by review_version_id source_anchors "
        "time_mentions timeline_end timeline_spans timeline_start track_ids updated_at"
    ),
    "TrackDebleed": ("config_hash path reduction_db regime source_sha256 spans"),
    "Transcript": (
        "alignment_score_method archived_words asr_language audio_mtime_ns audio_sha256 audio_size "
        "language silence_filter_fingerprint source_id track_id user_edited "
        "vocabulary_revision word_aligner words"
    ),
    "TranscriptWord": (
        "alignment_score audibility_locked audibility_status confidence dominant_track end "
        "ignored overlong segment_avg_logprob segment_compression_ratio segment_no_speech_prob "
        "snapped_from speaker_match_score speaker_match_track start "
        "suppressed suspect_hallucination text text_source timing_edited trimmed_from"
    ),
}
