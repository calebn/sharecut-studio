from typing import TYPE_CHECKING

from podcast_mcp.util.lazy_exports import resolve_export

if TYPE_CHECKING:
    from podcast_mcp.services.document.align_accept import AlignAcceptService
    from podcast_mcp.services.document.analysis import AnalysisService
    from podcast_mcp.services.document.analysis_edit_results import (
        DebleedTracksResult,
        ReconcileTranscriptPreview,
        ReconcileTranscriptResult,
        SetTrackDebleedResult,
        SuggestHandoffCut,
    )
    from podcast_mcp.services.document.analysis_report_results import (
        AudioDiagnosticsReport,
        CleanupAnalysisReport,
        GateOverreach,
        ReconciliationStatus,
    )
    from podcast_mcp.services.document.approval_warm import (
        drain_approval_warm,
        queue_room_tone_pools,
        warm_in_background,
    )
    from podcast_mcp.services.document.audio_clip import (
        DEFAULT_AUDIO_CLIP_SR,
        MAX_AUDIO_CLIP_BYTES,
        MAX_AUDIO_CLIP_SEC,
        MAX_BOOST_DB,
        MIN_BOOST_DB,
        AudioClipSummary,
        BoundedAudioClip,
        encode_bounded_audio_clip,
        extract_bounded_audio_clip,
        to_mcp_audio_content,
    )
    from podcast_mcp.services.document.bleed_diagnose import (
        BleedDiagnoseBundle,
        BleedDiagnoseReport,
        BleedDiagnoseService,
        BleedPairDiagnosisWire,
        ResidualBleedWindowWire,
    )
    from podcast_mcp.services.document.bleed_inspection import ClipBleedInspection
    from podcast_mcp.services.document.boundary import (
        BoundaryAudition,
        BoundaryContext,
        BoundaryEdit,
        BoundaryTarget,
        ClipGeometry,
        RollBoundaryTarget,
        TrimBoundaryTarget,
    )
    from podcast_mcp.services.document.chapter_results import DeletedChapter, RemovedChapter
    from podcast_mcp.services.document.clip import ClipService
    from podcast_mcp.services.document.clip_fade_results import SetClipFadeResult
    from podcast_mcp.services.document.clipboard_results import (
        ClipboardExtract,
        ClipboardResult,
    )
    from podcast_mcp.services.document.comment import CommentService, PostOrigin
    from podcast_mcp.services.document.comment_results import (
        CommentActionItemResult,
        CommentDeletedResult,
        CommentReplyResult,
    )
    from podcast_mcp.services.document.cross_process_sync import (
        cross_process_bridge,
        cross_process_lease,
    )
    from podcast_mcp.services.document.debleed_prepare import (
        DebleedCommand,
        authored_inputs,
        debleed_switch,
        idle_debleed,
        prepare_debleed,
    )
    from podcast_mcp.services.document.deliver import (
        DeliverService,
        apply_deliver_skip,
        deliver_outputs_empty,
        parse_deliver_skip_output,
    )
    from podcast_mcp.services.document.deliver_results import (
        DeliverOutputId,
        DeliverOutputRowView,
        DeliverStatusView,
        SetDeliverSkipResult,
    )
    from podcast_mcp.services.document.edit import EditService, with_audio_check
    from podcast_mcp.services.document.edit_wire_results import (
        AppliedEditsWithRestore,
        EditImpactReport,
        RenderStatusReport,
        RevertConflict,
        RevertPlanned,
        RevertRestored,
        SuggestedEdit,
    )
    from podcast_mcp.services.document.effects import EffectTrackListResult
    from podcast_mcp.services.document.episode import EpisodeService
    from podcast_mcp.services.document.export_files import (
        CLIPS_DIRNAME,
        ArchivePlan,
        ExportCopyInExportDirError,
        ExportedFile,
        ExportedFileKind,
        ExportFilesService,
        ListedFiles,
        ServedFile,
        plan_archive,
    )
    from podcast_mcp.services.document.fade_recommendation_results import (
        AppliedFadeRecommendations,
        AppliedFadeUpdates,
    )
    from podcast_mcp.services.document.feed import (
        FEED_NOT_WRITTEN,
        SHOW_KEY,
        ClipCopyProposal,
        FeedEdit,
        FeedService,
        FeedView,
        FeedViewKind,
        LinkCalloutHit,
        ProposalStatus,
        PublishedFeedService,
        SetEdit,
        ShowNoteBulletProposal,
        describe_fields,
        feed_path,
        grounded_copy_path,
        guest_pinnable,
        is_local_art,
        pin_row,
    )
    from podcast_mcp.services.document.feed_cli import (
        FeedEditWire,
        FeedFactEditWire,
        FeedShowEditWire,
        FeedShowMode,
        FeedShowResponse,
        build_feed_show_response,
        check_grounded_copy_for_project,
        decide_grounded_copy_for_project,
        feed_edit_wire,
        format_feed_fields,
        format_feed_report,
        list_grounded_copy_for_project,
        load_grounded_copy_proposal_file,
        parse_proposal_status,
        propose_grounded_copy_from_file,
        read_feed_text_value,
        set_feed_field_for_person,
        unset_feed_field_for_person,
        write_feed_for_project,
    )
    from podcast_mcp.services.document.feed_results import FeedFieldPinResult
    from podcast_mcp.services.document.fill_room_tone_results import (
        FillRoomToneApplied,
        FillRoomToneUnchanged,
    )
    from podcast_mcp.services.document.golden_ear import (
        DEFAULT_LIMIT,
        LISTEN_DIRNAME,
        build_golden_ear,
        score_golden_ear,
    )
    from podcast_mcp.services.document.grounded_copy import GroundedCopyService
    from podcast_mcp.services.document.heard_words import (
        boundary_word_index,
        heard_project,
        is_off_record,
    )
    from podcast_mcp.services.document.history import (
        HISTORY_RERENDER_ERRORS,
        HistoryService,
    )
    from podcast_mcp.services.document.history_results import (
        EmptyHistoryDiffResult,
        HistoryDiffResult,
        HistoryListResult,
        HistoryMoveRerenderedResult,
        HistoryMoveResult,
        HistoryPreviewResult,
        PopulatedHistoryDiffResult,
    )
    from podcast_mcp.services.document.inaudible_snap_results import (
        InaudibleCutPreview,
        WaveformSnapWindow,
    )
    from podcast_mcp.services.document.join_fade_results import (
        CrossfadeJoinsResult,
        FadeJoinsResult,
    )
    from podcast_mcp.services.document.join_mode_results import (
        SetClipJoinResult,
        SetJoinModeResult,
    )
    from podcast_mcp.services.document.join_quality_results import (
        JoinDetectorRow,
        JoinQualityReport,
        JoinQualityRow,
        JoinQualitySweep,
        JoinRankerVerdict,
    )
    from podcast_mcp.services.document.join_results import (
        JoinLabelResult,
        JoinTrainResult,
    )
    from podcast_mcp.services.document.kit_apply import (
        KitApplyReport,
        submit_kit_apply,
        submit_offered_kit_apply,
    )
    from podcast_mcp.services.document.kit_offer import report_kit_offer
    from podcast_mcp.services.document.lane_recordings import LaneRecording, LaneRecordings
    from podcast_mcp.services.document.media_import import (
        plan_media_import_batch,
        refuse_reserved_name,
        rollback_uncommitted_raw_files,
    )
    from podcast_mcp.services.document.overlap_results import OverlapDuplicateReport
    from podcast_mcp.services.document.pending_mapper import (
        PendingEditTimelineRow,
        map_pending_edits_to_timeline,
    )
    from podcast_mcp.services.document.play import PlayRequest, PlayService, TransportPath
    from podcast_mcp.services.document.play_compose_results import (
        AuditionContextReport,
        ProsodyOverlayReport,
    )
    from podcast_mcp.services.document.play_pending import (
        PENDING_PREVIEW_PAD_DEFAULT_SEC,
        PENDING_PREVIEW_PAD_MAX_SEC,
        PENDING_PREVIEW_PAD_MIN_SEC,
        PendingPreviewSpan,
    )
    from podcast_mcp.services.document.profile_warm import (
        ProfileRate,
        ProfileWarmCancelResult,
        ProfileWarmResult,
        cancel_level_profile,
        warm_level_profile,
    )
    from podcast_mcp.services.document.retake_census import (
        RETAKE_ANSWERS_FILENAME,
        RETAKE_CLASSES,
        score_retake_census,
    )
    from podcast_mcp.services.document.review_triage import (
        MAX_TRIAGE_AUDIO_CLIPS,
        ReviewTriageService,
    )
    from podcast_mcp.services.document.roll_join_results import (
        RollAppliedResult,
        RollUnchangedResult,
    )
    from podcast_mcp.services.document.room_tone_bed import RoomToneBedReply, RoomToneBedService
    from podcast_mcp.services.document.room_tone_wait import (
        APPROVE_POOL_WAIT_SEC,
        MEASURING_RETRY_AFTER_SEC,
        POOL_WAIT_SEC,
        PREVIEW_POOL_WAIT_SEC,
        RoomToneMeasuringError,
        await_room_tone_pools,
        require_approval_room_tone,
        require_room_tone_pools,
    )
    from podcast_mcp.services.document.segment_capture import parse_range, save_segment
    from podcast_mcp.services.document.segment_drift import report_segment_drift
    from podcast_mcp.services.document.segment_insert import (
        insert_saved_segment,
        preview_segment_insert,
        preview_segment_insert_on,
    )
    from podcast_mcp.services.document.segment_insert_results import (
        SegmentInsertApplied,
        SegmentInsertPreview,
    )
    from podcast_mcp.services.document.segment_library import (
        KIT_KIND,
        MAX_BUNDLE_BYTES,
        AddResult,
        AddStatus,
        BundlePreview,
        DriftState,
        ImportStaging,
        KitAddResult,
        KitAddStatus,
        KitEntry,
        KitImportIncomplete,
        KitImportResult,
        KitOffer,
        KitPreview,
        KitStore,
        SegmentFile,
        SegmentKind,
        SegmentStore,
        Upload,
        bundle_too_large,
        conflict_policy,
        damaged_fix,
        entry_from_mapping,
        export_kit,
        export_segments,
        import_bundle,
        import_kit_bundle,
        kit_rows,
        library_rows,
        make_entry,
        os_write_code,
        parse_entry_spec,
        parse_placement,
        preview_kit_bundle,
        preview_segment_bundle,
        save_kit,
        segment_kind,
        show_kit,
        show_segment,
    )
    from podcast_mcp.services.document.segment_update import (
        SegmentUpdateApplied,
        SegmentUpdatePreview,
        preview_segment_update,
        update_saved_segment,
    )
    from podcast_mcp.services.document.session_hear_results import (
        SESSION_HEAR_PUBLIC_EXCLUDE,
        SessionHearCurrentSide,
        SessionHearResult,
        SessionHearSuggestedSide,
    )
    from podcast_mcp.services.document.session_suggestion import SessionSuggestionService
    from podcast_mcp.services.document.session_suggestion_results import (
        AcceptHeldWire,
        AcceptInsertedWire,
        AcceptReplacedWire,
        AcceptResult,
        SelectTakeWire,
        SessionSuggestionWire,
        SessionTakesWire,
    )
    from podcast_mcp.services.document.shorten_word_gaps_results import (
        ShortenWordGapsApplied,
        ShortenWordGapsHeld,
        ShortenWordGapsUnchanged,
    )
    from podcast_mcp.services.document.split_results import (
        ProposeSplitResult,
        SplitAtTimeResult,
        SplitClipResult,
    )
    from podcast_mcp.services.document.strip_silence_results import StripSilenceResult
    from podcast_mcp.services.document.suppress_results import (
        SuppressBleedApplied,
        SuppressBleedPreview,
        SuppressLowAudibilityResult,
    )
    from podcast_mcp.services.document.timeline import TimelineService
    from podcast_mcp.services.document.timeline_move_results import (
        InsertGapResult,
        MoveClipsResult,
        MoveSegmentResult,
    )
    from podcast_mcp.services.document.timeline_segment_results import (
        DuplicateSegmentResult,
        PasteSegmentResult,
    )
    from podcast_mcp.services.document.track_topology import (
        TrackTopologyReport,
        TrackTopologyService,
    )
    from podcast_mcp.services.document.transcript import (
        ExportBusyError,
        TranscriptEmptyError,
        TranscriptReplacementMatch,
        TranscriptReplacementPreview,
        TranscriptService,
        TranscriptTimingChangedError,
        WordTimingChange,
        WordTimingContext,
        WordTimingTarget,
    )
    from podcast_mcp.services.document.transcript_flag_results import (
        WordAutomaticResult,
        WordsIgnoredResult,
        WordSuppressedResult,
    )
    from podcast_mcp.services.document.trim_edge_results import (
        TrimAppliedResult,
        TrimHeldResult,
        TrimUnchangedResult,
    )
    from podcast_mcp.services.document.update_chapter import chapter_update_for
    from podcast_mcp.services.document.video_probe import (
        CameraFrameProbe,
        ProgramCameraView,
        ProgramOverlayView,
        ProgramShotView,
        ProgramView,
        camera_frame_probe,
        program_show,
        program_view,
    )
    from podcast_mcp.services.document.warm_preview_results import WarmPreviewResult

__all__ = [
    "APPROVE_POOL_WAIT_SEC",
    "CLIPS_DIRNAME",
    "DEFAULT_AUDIO_CLIP_SR",
    "DEFAULT_LIMIT",
    "FEED_NOT_WRITTEN",
    "HISTORY_RERENDER_ERRORS",
    "KIT_KIND",
    "LISTEN_DIRNAME",
    "MAX_AUDIO_CLIP_BYTES",
    "MAX_AUDIO_CLIP_SEC",
    "MAX_BOOST_DB",
    "MAX_BUNDLE_BYTES",
    "MAX_TRIAGE_AUDIO_CLIPS",
    "MEASURING_RETRY_AFTER_SEC",
    "MIN_BOOST_DB",
    "PENDING_PREVIEW_PAD_DEFAULT_SEC",
    "PENDING_PREVIEW_PAD_MAX_SEC",
    "PENDING_PREVIEW_PAD_MIN_SEC",
    "POOL_WAIT_SEC",
    "PREVIEW_POOL_WAIT_SEC",
    "RETAKE_ANSWERS_FILENAME",
    "RETAKE_CLASSES",
    "SESSION_HEAR_PUBLIC_EXCLUDE",
    "SHOW_KEY",
    "AcceptHeldWire",
    "AcceptInsertedWire",
    "AcceptReplacedWire",
    "AcceptResult",
    "AddResult",
    "AddStatus",
    "AlignAcceptService",
    "AnalysisService",
    "AppliedEditsWithRestore",
    "AppliedFadeRecommendations",
    "AppliedFadeUpdates",
    "ArchivePlan",
    "AudioClipSummary",
    "AudioDiagnosticsReport",
    "AuditionContextReport",
    "BleedDiagnoseBundle",
    "BleedDiagnoseReport",
    "BleedDiagnoseService",
    "BleedPairDiagnosisWire",
    "BoundaryAudition",
    "BoundaryContext",
    "BoundaryEdit",
    "BoundaryTarget",
    "BoundedAudioClip",
    "BundlePreview",
    "CameraFrameProbe",
    "CleanupAnalysisReport",
    "ClipBleedInspection",
    "ClipCopyProposal",
    "ClipGeometry",
    "ClipService",
    "ClipboardExtract",
    "ClipboardResult",
    "CommentActionItemResult",
    "CommentDeletedResult",
    "CommentReplyResult",
    "CommentService",
    "CrossfadeJoinsResult",
    "DebleedCommand",
    "DebleedTracksResult",
    "DeletedChapter",
    "DeliverOutputId",
    "DeliverOutputRowView",
    "DeliverService",
    "DeliverStatusView",
    "DriftState",
    "DuplicateSegmentResult",
    "EditImpactReport",
    "EditService",
    "EffectTrackListResult",
    "EmptyHistoryDiffResult",
    "EpisodeService",
    "ExportBusyError",
    "ExportCopyInExportDirError",
    "ExportFilesService",
    "ExportedFile",
    "ExportedFileKind",
    "FadeJoinsResult",
    "FeedEdit",
    "FeedEditWire",
    "FeedFactEditWire",
    "FeedFieldPinResult",
    "FeedService",
    "FeedShowEditWire",
    "FeedShowMode",
    "FeedShowResponse",
    "FeedView",
    "FeedViewKind",
    "FillRoomToneApplied",
    "FillRoomToneUnchanged",
    "GateOverreach",
    "GroundedCopyService",
    "HistoryDiffResult",
    "HistoryListResult",
    "HistoryMoveRerenderedResult",
    "HistoryMoveResult",
    "HistoryPreviewResult",
    "HistoryService",
    "ImportStaging",
    "InaudibleCutPreview",
    "InsertGapResult",
    "JoinDetectorRow",
    "JoinLabelResult",
    "JoinQualityReport",
    "JoinQualityRow",
    "JoinQualitySweep",
    "JoinRankerVerdict",
    "JoinTrainResult",
    "KitAddResult",
    "KitAddStatus",
    "KitApplyReport",
    "KitEntry",
    "KitImportIncomplete",
    "KitImportResult",
    "KitOffer",
    "KitPreview",
    "KitStore",
    "LaneRecording",
    "LaneRecordings",
    "LinkCalloutHit",
    "ListedFiles",
    "MoveClipsResult",
    "MoveSegmentResult",
    "OverlapDuplicateReport",
    "PasteSegmentResult",
    "PendingEditTimelineRow",
    "PendingPreviewSpan",
    "PlayRequest",
    "PlayService",
    "PopulatedHistoryDiffResult",
    "PostOrigin",
    "ProfileRate",
    "ProfileWarmCancelResult",
    "ProfileWarmResult",
    "ProgramCameraView",
    "ProgramOverlayView",
    "ProgramShotView",
    "ProgramView",
    "ProposalStatus",
    "ProposeSplitResult",
    "ProsodyOverlayReport",
    "PublishedFeedService",
    "ReconcileTranscriptPreview",
    "ReconcileTranscriptResult",
    "ReconciliationStatus",
    "RemovedChapter",
    "RenderStatusReport",
    "ResidualBleedWindowWire",
    "RevertConflict",
    "RevertPlanned",
    "RevertRestored",
    "ReviewTriageService",
    "RollAppliedResult",
    "RollBoundaryTarget",
    "RollUnchangedResult",
    "RoomToneBedReply",
    "RoomToneBedService",
    "RoomToneMeasuringError",
    "SegmentFile",
    "SegmentInsertApplied",
    "SegmentInsertPreview",
    "SegmentKind",
    "SegmentStore",
    "SegmentUpdateApplied",
    "SegmentUpdatePreview",
    "SelectTakeWire",
    "ServedFile",
    "SessionHearCurrentSide",
    "SessionHearResult",
    "SessionHearSuggestedSide",
    "SessionSuggestionService",
    "SessionSuggestionWire",
    "SessionTakesWire",
    "SetClipFadeResult",
    "SetClipJoinResult",
    "SetDeliverSkipResult",
    "SetEdit",
    "SetJoinModeResult",
    "SetTrackDebleedResult",
    "ShortenWordGapsApplied",
    "ShortenWordGapsHeld",
    "ShortenWordGapsUnchanged",
    "ShowNoteBulletProposal",
    "SplitAtTimeResult",
    "SplitClipResult",
    "StripSilenceResult",
    "SuggestHandoffCut",
    "SuggestedEdit",
    "SuppressBleedApplied",
    "SuppressBleedPreview",
    "SuppressLowAudibilityResult",
    "TimelineService",
    "TrackTopologyReport",
    "TrackTopologyService",
    "TranscriptEmptyError",
    "TranscriptReplacementMatch",
    "TranscriptReplacementPreview",
    "TranscriptService",
    "TranscriptTimingChangedError",
    "TransportPath",
    "TrimAppliedResult",
    "TrimBoundaryTarget",
    "TrimHeldResult",
    "TrimUnchangedResult",
    "Upload",
    "WarmPreviewResult",
    "WaveformSnapWindow",
    "WordAutomaticResult",
    "WordSuppressedResult",
    "WordTimingChange",
    "WordTimingContext",
    "WordTimingTarget",
    "WordsIgnoredResult",
    "apply_deliver_skip",
    "authored_inputs",
    "await_room_tone_pools",
    "boundary_word_index",
    "build_feed_show_response",
    "build_golden_ear",
    "bundle_too_large",
    "camera_frame_probe",
    "cancel_level_profile",
    "chapter_update_for",
    "check_grounded_copy_for_project",
    "conflict_policy",
    "cross_process_bridge",
    "cross_process_lease",
    "damaged_fix",
    "debleed_switch",
    "decide_grounded_copy_for_project",
    "deliver_outputs_empty",
    "describe_fields",
    "drain_approval_warm",
    "encode_bounded_audio_clip",
    "entry_from_mapping",
    "export_kit",
    "export_segments",
    "extract_bounded_audio_clip",
    "feed_edit_wire",
    "feed_path",
    "format_feed_fields",
    "format_feed_report",
    "grounded_copy_path",
    "guest_pinnable",
    "heard_project",
    "idle_debleed",
    "import_bundle",
    "import_kit_bundle",
    "insert_saved_segment",
    "is_local_art",
    "is_off_record",
    "kit_rows",
    "library_rows",
    "list_grounded_copy_for_project",
    "load_grounded_copy_proposal_file",
    "make_entry",
    "map_pending_edits_to_timeline",
    "os_write_code",
    "parse_deliver_skip_output",
    "parse_entry_spec",
    "parse_placement",
    "parse_proposal_status",
    "parse_range",
    "pin_row",
    "plan_archive",
    "plan_media_import_batch",
    "prepare_debleed",
    "preview_kit_bundle",
    "preview_segment_bundle",
    "preview_segment_insert",
    "preview_segment_insert_on",
    "preview_segment_update",
    "program_show",
    "program_view",
    "propose_grounded_copy_from_file",
    "queue_room_tone_pools",
    "read_feed_text_value",
    "refuse_reserved_name",
    "report_kit_offer",
    "report_segment_drift",
    "require_approval_room_tone",
    "require_room_tone_pools",
    "rollback_uncommitted_raw_files",
    "save_kit",
    "save_segment",
    "score_golden_ear",
    "score_retake_census",
    "segment_kind",
    "set_feed_field_for_person",
    "show_kit",
    "show_segment",
    "submit_kit_apply",
    "submit_offered_kit_apply",
    "to_mcp_audio_content",
    "unset_feed_field_for_person",
    "update_saved_segment",
    "warm_in_background",
    "warm_level_profile",
    "with_audio_check",
    "write_feed_for_project",
]


def __getattr__(name: str) -> object:
    from podcast_mcp.services.document._exports import MODULE_BY_NAME

    return resolve_export(name, package=__name__, namespace=globals(), modules=MODULE_BY_NAME)
