"""Characterization of the document command tables: payload model, handler and guest role per type.

The snapshot was taken before the tables derived from the registry and must keep passing
unchanged.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, get_args

import pytest
from pydantic import BaseModel

from podcast_mcp.models.agent_policy import (
    AgentRule,
    Allow,
    AllowOwn,
    Hold,
    HoldIf,
    Propose,
    Refuse,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import ReviewRole
from podcast_mcp.services.document_sync import capabilities as caps
from podcast_mcp.services.document_sync import registry
from podcast_mcp.services.document_sync.command_spec import HOLD
from podcast_mcp.services.document_sync.commands import DocumentCommandType
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.services.document_sync.registry import (
    COMMANDS,
    GUI_SENT,
    NO_GUI_SENDER,
    CommandSpec,
    Exempt,
    Gap,
    Named,
    apply_command,
    edit_surface_commands,
    exempt,
    gap,
    named,
)
from podcast_mcp.util.coded_error import CodedValueError
from script_loader import load_script

# type: (payload model, handler as module.function, guest access)
# guest access: host (host-only), comment (comment path, in no role set), commenter (proposes
# only), commenter+apply (proposes as Commenter, applies as Editor), editor (Editor applies).
SNAPSHOT: dict[str, tuple[str, str, str, str]] = {
    "AddComment": ("AddCommentPayload", "comments.add_comment", "comment", "allow"),
    "UpdateComment": ("UpdateCommentPayload", "comments.update_comment", "comment", "allow_own"),
    "ResolveComment": ("ResolveCommentPayload", "comments.resolve_comment", "comment", "hold"),
    "DeleteComment": ("DeleteCommentPayload", "comments.delete_comment", "comment", "allow_own"),
    "AddReply": ("AddReplyPayload", "comments.add_reply", "comment", "allow"),
    "SetActionDone": ("SetActionDonePayload", "comments.set_action_done", "comment", "hold"),
    "AddAction": ("AddActionPayload", "comments.add_action", "comment", "allow"),
    "UndoHistory": ("UndoHistoryPayload", "history.undo_history", "editor", "refuse/allow_own"),
    "RedoHistory": ("RedoHistoryPayload", "history.redo_history", "editor", "refuse/allow_own"),
    "RestoreHistory": ("RestoreHistoryPayload", "history.restore_history", "host", "refuse"),
    "ProposeCommand": ("ProposeCommandPayload", "proposals.propose_command", "host", "refuse"),
    "SaveSnapshot": ("SaveSnapshotPayload", "history.save_snapshot", "host", "allow"),
    "RenameSnapshot": (
        "RenameSnapshotPayload",
        "history.rename_snapshot",
        "host",
        "hold/allow_own",
    ),
    "DeleteSnapshot": (
        "DeleteSnapshotPayload",
        "history.delete_snapshot",
        "host",
        "hold/allow_own",
    ),
    "UndeleteSnapshot": ("UndeleteSnapshotPayload", "history.undelete_snapshot", "host", "hold"),
    "ApproveEdits": ("ApproveEditsPayload", "edits.approve_edits", "editor", "refuse/allow_own"),
    "RejectEdits": ("RejectEditsPayload", "edits.reject_edits", "editor", "allow_own"),
    "ApplySuggestedActions": (
        "ApplySuggestedActionsPayload",
        "edits.apply_suggested_actions",
        "editor",
        "refuse",
    ),
    "UpdatePendingEdit": (
        "UpdatePendingEditPayload",
        "edits.update_pending_edit",
        "commenter+apply",
        "hold/allow_own",
    ),
    "RestoreAppliedEdit": (
        "RestoreAppliedEditPayload",
        "edits.restore_applied_edit",
        "editor",
        "hold/allow_own",
    ),
    "RestoreClipBleed": (
        "RestoreClipBleedPayload",
        "edits.restore_clip_bleed",
        "editor",
        "hold/allow_own",
    ),
    "SetClipFade": ("SetClipFadePayload", "edits.set_clip_fade", "editor", "hold"),
    "SetClipsFade": ("SetClipsFadePayload", "edits.set_clips_fade", "editor", "hold"),
    "SetClipGain": ("SetClipGainPayload", "edits.set_clip_gain", "editor", "hold"),
    "SetClipsGain": ("SetClipsGainPayload", "edits.set_clips_gain", "editor", "hold"),
    "SetClipAutoReduction": (
        "SetClipAutoReductionPayload",
        "edits.set_clip_auto_reduction",
        "editor",
        "hold",
    ),
    "SetJoinFadeLimit": ("SetJoinFadeLimitPayload", "edits.set_join_fade_limit", "editor", "hold"),
    "TrimClipEdge": ("TrimClipEdgePayload", "edits.trim_clip_edge", "editor", "hold"),
    "RollClipJoin": ("RollClipJoinPayload", "edits.roll_clip_join", "editor", "hold"),
    "SetJoinMode": ("SetJoinModePayload", "edits.set_join_mode", "editor", "hold"),
    "SetClipJoin": ("SetClipJoinPayload", "edits.set_clip_join", "editor", "hold"),
    "ApplyFadeRecommendations": (
        "ApplyFadeRecommendationsPayload",
        "edits.apply_fade_recommendations",
        "editor",
        "hold",
    ),
    "ApplyFadeRecommendationList": (
        "ApplyFadeRecommendationListPayload",
        "edits.apply_fade_recommendation_list",
        "editor",
        "hold",
    ),
    "SetEffectBypass": ("SetEffectBypassPayload", "edits.set_effect_bypass", "editor", "hold"),
    "AddEffect": ("AddEffectPayload", "edits.add_effect", "editor", "hold"),
    "ChangeEffect": ("ChangeEffectPayload", "effects.change_effect", "editor", "hold"),
    "ReconcileTranscript": (
        "ReconcileTranscriptPayload",
        "edits.reconcile_transcript",
        "editor",
        "hold",
    ),
    "SuppressBleed": ("SuppressBleedPayload", "edits.suppress_bleed", "editor", "hold"),
    "SuppressLowAudibility": (
        "SuppressLowAudibilityPayload",
        "edits.suppress_low_audibility",
        "editor",
        "hold",
    ),
    "RemoveEffect": ("RemoveEffectPayload", "edits.remove_effect", "editor", "hold"),
    "ReplaceTranscriptMatches": (
        "ReplaceTranscriptMatchesPayload",
        "transcript.replace_transcript_matches",
        "editor",
        "hold",
    ),
    "CorrectTranscriptWord": (
        "CorrectTranscriptWordPayload",
        "transcript.correct_transcript_word",
        "editor",
        "hold",
    ),
    "ApplyTranscriptCleanup": (
        "ApplyTranscriptCleanupPayload",
        "transcript.apply_transcript_cleanup",
        "editor",
        "hold",
    ),
    "VerifyTranscript": (
        "VerifyTranscriptPayload",
        "transcript.verify_transcript",
        "editor",
        "hold",
    ),
    "CorrectTranscriptPhrase": (
        "CorrectTranscriptPhrasePayload",
        "transcript.correct_transcript_phrase",
        "editor",
        "hold",
    ),
    "SetTranscriptWordSuppressed": (
        "SetTranscriptWordSuppressedPayload",
        "transcript.set_transcript_word_suppressed",
        "editor",
        "hold",
    ),
    "SetTranscriptWordAutomatic": (
        "SetTranscriptWordAutomaticPayload",
        "transcript.set_transcript_word_automatic",
        "editor",
        "hold",
    ),
    "SetTranscriptWordsIgnored": (
        "SetTranscriptWordsIgnoredPayload",
        "transcript.set_transcript_words_ignored",
        "editor",
        "hold",
    ),
    "SetTranscriptWordTiming": (
        "SetTranscriptWordTimingPayload",
        "transcript.set_transcript_word_timing",
        "editor",
        "hold",
    ),
    "LabelSpeakerWindow": (
        "LabelSpeakerWindowPayload",
        "speaker.label_speaker_window",
        "host",
        "hold",
    ),
    "AddChapter": ("AddChapterPayload", "markers.add_chapter", "editor", "hold"),
    "ProposeChapter": (
        "ProposeChapterPayload",
        "markers.handle_propose_chapter",
        "commenter",
        "allow",
    ),
    "UpdateChapter": ("UpdateChapterPayload", "markers.update_chapter", "editor", "hold"),
    "DeleteChapter": ("DeleteChapterPayload", "markers.delete_chapter", "editor", "hold"),
    "SetFeedField": ("SetFeedFieldPayload", "feed.set_feed_field", "editor", "hold"),
    "ClearFeedField": ("ClearFeedFieldPayload", "feed.clear_feed_field", "editor", "hold"),
    "SetFeedShow": ("SetFeedShowPayload", "feed.set_feed_show", "host", "hold"),
    "SetDeliverSkip": ("SetDeliverSkipPayload", "deliver.set_deliver_skip", "editor", "hold"),
    "ApplyWordList": ("ApplyWordListPayload", "transcript.apply_word_list", "host", "hold"),
    "PrecorrectTranscript": (
        "PrecorrectTranscriptPayload",
        "transcript.precorrect_transcript",
        "host",
        "hold",
    ),
    "AddSocialClip": ("AddSocialClipPayload", "markers.add_social_clip", "editor", "allow"),
    "UpdateSocialClip": (
        "UpdateSocialClipPayload",
        "markers.update_social_clip",
        "editor",
        "hold/allow_own",
    ),
    "ProposeSocialClips": (
        "ProposeSocialClipsPayload",
        "markers.propose_social_clips",
        "host",
        "hold_if:replaces_social_clips",
    ),
    "ApproveSocialClips": (
        "ApproveSocialClipsPayload",
        "markers.approve_social_clips",
        "host",
        "refuse",
    ),
    "RejectSocialClips": (
        "RejectSocialClipsPayload",
        "markers.reject_social_clips",
        "editor",
        "hold/allow_own",
    ),
    "UpdateSocialClipDetails": (
        "UpdateSocialClipDetailsPayload",
        "markers.update_social_clip_details",
        "host",
        "hold/allow_own",
    ),
    "DeleteSocialClip": (
        "DeleteSocialClipPayload",
        "markers.delete_social_clip",
        "editor",
        "hold/allow_own",
    ),
    "SetEnvelope": ("SetEnvelopePayload", "markers.set_envelope", "editor", "hold"),
    "ProposeEnvelope": (
        "ProposeEnvelopePayload",
        "markers.handle_propose_envelope",
        "commenter",
        "allow",
    ),
    "ApplyDucking": ("ApplyDuckingPayload", "markers.apply_ducking", "host", "hold"),
    "ProposeDucking": (
        "ProposeDuckingPayload",
        "markers.handle_propose_ducking",
        "commenter",
        "allow",
    ),
    "EditSelectedRange": (
        "EditSelectedRangePayload",
        "edits.edit_selected_range",
        "commenter+apply",
        "propose:range/propose:range",
    ),
    "SuggestPendingEdit": (
        "SuggestPendingEditPayload",
        "markers.suggest_pending_edit",
        "commenter",
        "allow",
    ),
    "StageTimeRangeCut": (
        "StageTimeRangeCutPayload",
        "edits.stage_time_range_cut",
        "editor",
        "propose:review_required",
    ),
    "StageTextMatchCut": (
        "StageTextMatchCutPayload",
        "edits.stage_text_match_cut",
        "editor",
        "propose:review_required",
    ),
    "StageUtteranceCut": (
        "StageUtteranceCutPayload",
        "edits.stage_utterance_cut",
        "editor",
        "propose:review_required",
    ),
    "StageWordsCut": (
        "StageWordsCutPayload",
        "edits.stage_words_cut",
        "editor",
        "propose:review_required",
    ),
    "SplitAtTime": (
        "SplitAtTimePayload",
        "edits.split_at_time",
        "commenter+apply",
        "propose:structural",
    ),
    "DeleteClip": (
        "DeleteClipPayload",
        "edits.delete_clip",
        "commenter+apply",
        "propose:structural",
    ),
    "DuplicateSegment": ("DuplicateSegmentPayload", "edits.duplicate_segment", "editor", "hold"),
    "MoveSegment": ("MoveSegmentPayload", "edits.move_segment", "editor", "hold"),
    "InsertGap": ("InsertGapPayload", "edits.insert_gap", "editor", "hold"),
    "InsertSegment": ("InsertSegmentPayload", "edits.insert_segment", "host", "hold"),
    "UpdateSegment": ("UpdateSegmentPayload", "edits.update_segment", "host", "hold"),
    "FillRoomTone": ("FillRoomTonePayload", "edits.fill_room_tone", "editor", "hold"),
    "ExtractRoomToneBed": (
        "ExtractRoomToneBedPayload",
        "edits.extract_room_tone_bed",
        "host",
        "hold",
    ),
    "ClearExtractedRoomToneBed": (
        "ClearExtractedRoomToneBedPayload",
        "edits.clear_extracted_room_tone_bed",
        "host",
        "hold",
    ),
    "ReplaceRoomToneBed": (
        "ReplaceRoomToneBedPayload",
        "edits.replace_room_tone_bed",
        "host",
        "hold",
    ),
    "KeepRoomToneBed": (
        "KeepRoomToneBedPayload",
        "edits.keep_room_tone_bed",
        "host",
        "hold",
    ),
    "SetProgramMode": ("SetProgramModePayload", "video.set_program_mode", "host", "hold"),
    "SetDirectorParams": (
        "SetDirectorParamsPayload",
        "video.set_director_params",
        "host",
        "hold",
    ),
    "PinShot": ("PinShotPayload", "video.pin_shot", "host", "hold"),
    "UnpinShots": ("UnpinShotsPayload", "video.unpin_shots", "host", "hold"),
    "SetShotAngle": ("SetShotAnglePayload", "video.set_shot_angle", "host", "hold"),
    "MarkShotsReviewed": (
        "MarkShotsReviewedPayload",
        "video.mark_shots_reviewed",
        "host",
        "refuse",
    ),
    "SetCameraWide": ("SetCameraWidePayload", "video.set_camera_wide", "host", "hold"),
    "SetCameraFollows": ("SetCameraFollowsPayload", "video.set_camera_follows", "host", "hold"),
    "SetCameraLabel": ("SetCameraLabelPayload", "video.set_camera_label", "host", "hold"),
    "AddOverlay": ("AddOverlayPayload", "video.add_overlay", "host", "hold"),
    "MoveOverlay": ("MoveOverlayPayload", "video.move_overlay", "host", "hold"),
    "TrimOverlay": ("TrimOverlayPayload", "video.trim_overlay", "host", "hold"),
    "UpdateOverlay": ("UpdateOverlayPayload", "video.update_overlay", "host", "hold"),
    "RemoveOverlay": ("RemoveOverlayPayload", "video.remove_overlay", "host", "hold"),
    "SetShotFraming": ("SetShotFramingPayload", "video.set_shot_framing", "host", "hold"),
    "SetCameraFraming": ("SetCameraFramingPayload", "video.set_camera_framing", "host", "hold"),
    "AutoFrameShots": ("AutoFrameShotsPayload", "video.auto_frame_shots", "host", "hold"),
    "SetCaptions": ("SetCaptionsPayload", "video.set_captions", "host", "hold"),
    "SetVideoColors": ("SetVideoColorsPayload", "video.set_video_colors", "host", "hold"),
    "SetVideoFont": ("SetVideoFontPayload", "video.set_video_font", "host", "hold"),
    "SetOutputs": ("SetOutputsPayload", "video.set_outputs", "host", "hold"),
    "ApplyAutoEdits": ("ApplyAutoEditsPayload", "edits.apply_auto_edits", "editor", "hold"),
    "ProposeTighten": (
        "ProposeTightenPayload",
        "edits.propose_tighten",
        "editor",
        "hold_if:replaces_tighten",
    ),
    "ApplyEditPlan": (
        "ApplyEditPlanPayload",
        "edits.apply_edit_plan",
        "editor",
        "propose:review_required",
    ),
    "ShortenWordGaps": ("ShortenWordGapsPayload", "edits.shorten_word_gaps", "editor", "hold"),
    "StripSilence": ("StripSilencePayload", "edits.strip_silence", "editor", "hold"),
    "FadeJoins": ("FadeJoinsPayload", "edits.fade_joins", "editor", "hold"),
    "CrossfadeJoins": ("CrossfadeJoinsPayload", "edits.crossfade_joins", "editor", "hold"),
    "MoveByText": ("MoveByTextPayload", "edits.move_by_text", "editor", "hold"),
    "MoveClips": ("MoveClipsPayload", "edits.move_clips", "editor", "hold"),
    "PasteSegment": ("PasteSegmentPayload", "edits.paste_segment", "editor", "hold"),
    "CutRange": ("CutRangePayload", "edits.cut_range", "editor", "hold"),
    "RippleDeleteText": ("RippleDeleteTextPayload", "edits.ripple_delete_text", "editor", "hold"),
    "RenameProject": ("RenameProjectPayload", "episode.rename_project", "editor", "hold"),
    "SetAgentReview": (
        "SetAgentReviewPayload",
        "settings.set_agent_review",
        "host",
        "refuse",
    ),
    "SetRoomToneExtract": (
        "SetRoomToneExtractPayload",
        "settings.set_room_tone_extract",
        "host",
        "hold",
    ),
    "StampReviewGate": ("StampReviewGatePayload", "gates.stamp_review_gate", "host", "hold"),
    "SetTranscriptVocabulary": (
        "SetTranscriptVocabularyPayload",
        "context_writes.set_transcript_vocabulary",
        "host",
        "hold",
    ),
    "AddGlossaryEntry": (
        "AddGlossaryEntryPayload",
        "context_writes.add_glossary_entry",
        "host",
        "hold",
    ),
    "RemoveGlossaryEntry": (
        "RemoveGlossaryEntryPayload",
        "context_writes.remove_glossary_entry",
        "host",
        "hold",
    ),
    "SetExpectedSpeakerCount": (
        "SetExpectedSpeakerCountPayload",
        "context_writes.set_expected_speaker_count",
        "host",
        "hold",
    ),
    "DebleedTracks": (
        "DebleedTracksPayload",
        "debleed.debleed_tracks",
        "host",
        "hold",
    ),
    "SetTrackDebleed": (
        "SetTrackDebleedPayload",
        "debleed.set_track_debleed",
        "host",
        "hold",
    ),
    "ApplySpeakerPlan": (
        "ApplySpeakerPlanPayload",
        "speaker_plans.apply_speaker_plan",
        "host",
        "hold",
    ),
    "SplitSpeakers": (
        "SplitSpeakersPayload",
        "speaker_plans.split_speakers",
        "host",
        "hold",
    ),
    "MergeSpeakerLane": (
        "MergeSpeakerLanePayload",
        "speaker_plans.merge_speaker_lane",
        "host",
        "hold",
    ),
    "MoveLaneSpan": (
        "MoveLaneSpanPayload",
        "speaker_plans.move_lane_span_command",
        "host",
        "hold",
    ),
    "RunPipeline": (
        "RunPipelinePayload",
        "pipeline_runs.settle_run",
        "host",
        "hold",
    ),
    "SetActiveReviewVersion": (
        "SetActiveReviewVersionPayload",
        "review_and_tracks.set_active_review_version",
        "host",
        "hold",
    ),
    "WriteFeed": ("WriteFeedPayload", "held_files.write_feed_file", "host", "hold"),
    "ExportTranscript": (
        "ExportTranscriptPayload",
        "held_files.export_transcript_files",
        "host",
        "hold",
    ),
    "ExportSocialClips": (
        "ExportSocialClipsPayload",
        "held_files.export_clip_files",
        "host",
        "hold",
    ),
    "ExportAudio": (
        "ExportAudioPayload",
        "pipeline_runs.settle_export",
        "host",
        "hold",
    ),
    "ExportPart": (
        "ExportPartPayload",
        "pipeline_runs.settle_export",
        "host",
        "hold",
    ),
    "ExportVideo": (
        "ExportVideoPayload",
        "pipeline_runs.settle_export",
        "host",
        "hold",
    ),
    "TransferOriginals": (
        "TransferOriginalsPayload",
        "pipeline_runs.settle_transfer",
        "host",
        "hold/allow",
    ),
    "ClearReviewApproval": (
        "ClearReviewApprovalPayload",
        "review_and_tracks.clear_review_approval",
        "host",
        "hold",
    ),
    "AssignRecordTrack": (
        "AssignRecordTrackPayload",
        "review_and_tracks.assign_record_track",
        "host",
        "hold/allow",
    ),
    "OpenNetworkViewer": (
        "OpenNetworkViewerPayload",
        "review_and_tracks.open_network_viewer",
        "host",
        "hold",
    ),
    "SetRecordSessionName": (
        "SetRecordSessionNamePayload",
        "episode.set_record_session_name",
        "host",
        "hold",
    ),
    "AcceptSessionSuggestion": (
        "AcceptSessionSuggestionPayload",
        "session_suggestion.accept_session_suggestion",
        "host",
        "refuse",
    ),
    "SkipSessionSuggestion": (
        "SkipSessionSuggestionPayload",
        "session_suggestion.skip_session_suggestion",
        "host",
        "refuse",
    ),
    "SelectSessionTake": (
        "SelectSessionTakePayload",
        "session_suggestion.select_session_take",
        "host",
        "hold",
    ),
    "AddTrack": ("AddTrackPayload", "episode.add_track", "editor", "hold"),
    "ImportMediaBatch": ("ImportMediaBatchPayload", "episode.import_media_batch", "editor", "hold"),
    "SetTrackMedia": ("SetTrackMediaPayload", "episode.set_track_media", "editor", "hold"),
    "SetTrackMeta": ("SetTrackMetaPayload", "episode.set_track_meta", "editor", "hold"),
    "SetTrackFader": ("SetTrackFaderPayload", "episode.set_track_volume", "editor", "hold"),
    "SetTrackMute": ("SetTrackMutePayload", "episode.set_track_mute", "editor", "hold"),
    "RemoveTrack": ("RemoveTrackPayload", "episode.remove_track", "editor", "hold"),
    "ReorderTrack": ("ReorderTrackPayload", "episode.reorder_track", "editor", "hold"),
}


def _handler_name(handler) -> str:
    return f"{handler.__module__.rsplit('.', 1)[1]}.{handler.__name__}"


def _access(command_type: str) -> str:
    if command_type in caps.HOST_ONLY_DOCUMENT_COMMANDS:
        return "host"
    if command_type in caps.COMMENT_COMMANDS:
        return "comment"
    suggest = command_type in caps.SUGGEST_COMMANDS
    apply = command_type in caps.EDIT_COMMANDS
    if suggest:
        return "commenter+apply" if apply else "commenter"
    return "editor" if apply else "none"


def _agent_label(rule: AgentRule) -> str:
    if isinstance(rule, HoldIf):
        return f"hold_if:{rule.condition}"
    if isinstance(rule, Propose):
        return f"propose:{rule.form}"
    return {Hold: "hold", Allow: "allow", AllowOwn: "allow_own", Refuse: "refuse"}[type(rule)]


def test_snapshot_covers_every_command_type() -> None:
    assert set(SNAPSHOT) == set(get_args(DocumentCommandType))
    assert len(SNAPSHOT) == 160


@pytest.mark.parametrize("command_type", sorted(SNAPSHOT))
def test_command_type_payload_handler_and_access(command_type: str) -> None:
    payload, handler, access, agent = SNAPSHOT[command_type]
    assert COMMANDS[command_type].payload.__name__ == payload
    assert _handler_name(COMMANDS[command_type].handler) == handler
    assert _access(command_type) == access
    spec = COMMANDS[command_type]
    off = "" if spec.agent_off is None else f"/{_agent_label(spec.agent_off)}"
    assert _agent_label(spec.agent) + off == agent


def test_role_sets_are_exactly_the_snapshot() -> None:
    by_access = {
        a: {t for t, (_, _, acc, _) in SNAPSHOT.items() if acc == a}
        for a in ("host", "comment", "commenter", "commenter+apply", "editor")
    }
    assert by_access["host"] == caps.HOST_ONLY_DOCUMENT_COMMANDS
    assert by_access["comment"] == caps.COMMENT_COMMANDS
    assert by_access["commenter"] | by_access["commenter+apply"] == caps.SUGGEST_COMMANDS
    assert by_access["commenter+apply"] | by_access["editor"] == caps.EDIT_COMMANDS
    assert {"SplitAtTime", "DeleteClip"} == caps.STRUCTURAL_COMMANDS
    assert caps.ROLE_DOCUMENT_COMMANDS[ReviewRole.VIEWER] == frozenset()
    assert caps.ROLE_DOCUMENT_COMMANDS[ReviewRole.COMMENTER] == caps.SUGGEST_COMMANDS
    assert caps.ROLE_DOCUMENT_COMMANDS[ReviewRole.EDITOR] == (
        caps.EDIT_COMMANDS | caps.SUGGEST_COMMANDS
    )


def _checker():
    return load_script("check_capabilities_manifest")


def test_every_spec_decides_gui_mcp_and_cli() -> None:
    for command_type, spec in COMMANDS.items():
        for surface in ("gui", "mcp", "cli"):
            assert isinstance(getattr(spec, surface), Named | Exempt | Gap), (command_type, surface)


def test_a_spec_without_a_surface_decision_does_not_construct() -> None:
    base = COMMANDS["DeleteChapter"]
    with pytest.raises(TypeError):
        CommandSpec(
            payload=base.payload, handler=base.handler, gui=GUI_SENT, mcp=named("x"), agent=HOLD
        )  # type: ignore[call-arg]
    with pytest.raises(CodedValueError):
        named()
    with pytest.raises(CodedValueError):
        exempt("  ")
    with pytest.raises(CodedValueError):
        gap("")
    with pytest.raises(CodedValueError):
        gap("covers part", partial=True)


def test_a_host_only_spec_has_no_guest_role_and_a_propose_only_one_is_a_commenter() -> None:
    base = COMMANDS["DeleteChapter"]

    def spec(**role: Any) -> CommandSpec:
        return CommandSpec(
            payload=base.payload,
            handler=base.handler,
            gui=GUI_SENT,
            mcp=GUI_SENT,
            cli=GUI_SENT,
            agent=HOLD,
            **role,
        )

    with pytest.raises(CodedValueError):
        spec(guest=ReviewRole.EDITOR, host_only_reason="x")
    with pytest.raises(CodedValueError):
        spec(guest=ReviewRole.EDITOR, editor_applies=False)
    with pytest.raises(CodedValueError):
        spec(host_only_reason=" ")


def test_a_spec_needs_exactly_one_of_a_guest_role_a_host_only_reason_or_the_comments_family() -> (
    None
):
    base = COMMANDS["DeleteChapter"]

    def spec(**role: Any) -> CommandSpec:
        return CommandSpec(
            payload=base.payload,
            handler=base.handler,
            gui=GUI_SENT,
            mcp=GUI_SENT,
            cli=GUI_SENT,
            agent=HOLD,
            **role,
        )

    with pytest.raises(CodedValueError, match="exactly one"):
        spec()
    with pytest.raises(CodedValueError, match="exactly one"):
        spec(host_only_reason="x", family="comments")
    assert spec(guest=ReviewRole.EDITOR).guest is ReviewRole.EDITOR
    assert spec(host_only_reason="x").host_only_reason == "x"
    assert spec(family="comments").family == "comments"


def test_a_command_type_missing_from_the_registry_fails_the_completeness_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    short = {t: s for t, s in COMMANDS.items() if t != "RenameProject"}
    monkeypatch.setattr(registry, "COMMANDS", short)
    with pytest.raises(RuntimeError, match=r"missing .*RenameProject"):
        registry._check_complete()


def test_a_payload_model_without_a_registry_spec_fails_the_completeness_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        registry.p, "PAYLOAD_MODELS", {**registry.p.PAYLOAD_MODELS, "Invented": BaseModel}
    )
    with pytest.raises(RuntimeError, match=r"payload.*Invented"):
        registry._check_complete()


def test_a_registry_payload_that_differs_from_payloads_fails_the_completeness_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    swapped = {**COMMANDS, "AddChapter": replace(COMMANDS["AddChapter"], payload=BaseModel)}
    monkeypatch.setattr(registry, "COMMANDS", swapped)
    with pytest.raises(RuntimeError, match="AddChapter"):
        registry._check_complete()


def test_the_registry_agrees_with_the_gui_sources_and_the_exported_schema() -> None:
    mod = _checker()
    schema_types = mod._schema_command_types()
    assert mod.registry_errors(mod.gui_document_command_types(schema_types), schema_types) == []


def test_the_registry_check_is_two_sided() -> None:
    mod = _checker()
    schema_types = mod._schema_command_types()
    gui = mod.gui_document_command_types(schema_types)
    assert mod.registry_errors(gui | {"AddEffect"}, schema_types) == [
        "registry: GUI sends AddEffect but its gui decision is not named(...)"
    ]
    assert mod.registry_errors(gui - {"AddChapter"}, schema_types) == [
        "registry: AddChapter gui is named(...) but no GUI source sends it; exempt it"
    ]
    assert mod.registry_errors(gui, schema_types - {"AddChapter"}) == [
        "registry: AddChapter is not a type in schemas/document-commands.schema.json"
    ]
    assert mod.registry_errors(gui, schema_types | {"Invented"}) == [
        "registry: Invented is in schemas/document-commands.schema.json but has no registry entry"
    ]


GENERIC_MCP = "submit_document_command_tool"
GENERIC_CLI = "podcast doc submit"

AUDITED_TWINS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "AddAction": (
        ("add_comment_action_tool", GENERIC_MCP),
        ("podcast comment add-action",),
    ),
    "AddEffect": (("add_effect_tool",), ("podcast doc submit",)),
    "RemoveEffect": (("remove_effect_tool",), ("podcast doc submit",)),
    "ChangeEffect": (("change_effect_tool",), ("podcast doc submit",)),
    "ApplyAutoEdits": (("apply_edits",), ("podcast apply-edits",)),
    "ProposeTighten": (("propose_edits",), ("podcast propose-edits",)),
    "ApplyEditPlan": (("apply_edit_plan_tool",), ("podcast doc submit",)),
    "ApplyFadeRecommendationList": (("apply_fade_recommendations_tool",), ("podcast doc submit",)),
    "ApplyTranscriptCleanup": (
        ("apply_transcript_cleanup_tool",),
        ("podcast transcript cleanup-batch",),
    ),
    "VerifyTranscript": (("verify_transcript_tool",), ("podcast doc submit",)),
    "ReconcileTranscript": (
        ("reconcile_transcript_tool",),
        ("podcast edit reconcile-transcript",),
    ),
    "SuppressBleed": (("apply_bleed_suppression_tool",), ("podcast edit suppress-bleed",)),
    "SuppressLowAudibility": (
        ("apply_low_audibility_suppression_tool",),
        ("podcast edit suppress-low-audibility",),
    ),
    "CutRange": (("ripple_delete_tool",), ("podcast edit ripple-delete",)),
    "RippleDeleteText": (("ripple_delete_text_tool",), ("podcast edit ripple-delete",)),
    "StageTimeRangeCut": (("cut_time_range_tool",), ("podcast edit cut-range",)),
    "StageTextMatchCut": (("cut_text_match_tool",), ("podcast edit cut-text",)),
    "StageUtteranceCut": (("cut_utterance_tool",), ("podcast edit cut-utterance",)),
    "StageWordsCut": (("cut_words_tool",), ("podcast doc submit",)),
    "StripSilence": (("strip_silence_tool",), ("podcast edit strip-silence",)),
    "ShortenWordGaps": (("shorten_gaps_tool",), ("podcast edit shorten-gaps",)),
    "FadeJoins": (("fade_joins_tool",), ("podcast edit fade-joins",)),
    "CrossfadeJoins": (("crossfade_joins_tool",), ("podcast edit crossfade-joins",)),
    "SetJoinMode": (("set_join_mode_tool",), ("podcast doc submit",)),
    "InsertGap": (("insert_gap_tool",), ("podcast edit insert-gap",)),
    "MoveByText": (("move_by_text_tool",), ("podcast edit move",)),
    "SuggestPendingEdit": (("submit_document_command_tool",), ("podcast doc submit",)),
    "ProposeChapter": (("add_chapter_tool",), ("podcast edit add-chapter", GENERIC_CLI)),
    "ProposeDucking": (("apply_ducking_tool",), ("podcast edit duck", GENERIC_CLI)),
    "ProposeEnvelope": (("set_envelope",), (GENERIC_CLI,)),
}


@pytest.mark.parametrize("command_type", sorted(AUDITED_TWINS))
def test_an_audited_type_records_the_twins_that_submit_it(command_type: str) -> None:
    mcp, cli = AUDITED_TWINS[command_type]
    spec = COMMANDS[command_type]
    assert spec.gui is NO_GUI_SENDER
    for decision, names in ((spec.mcp, mcp), (spec.cli, cli)):
        assert decision == named(*names)


def test_a_segment_insert_is_sent_by_the_web_client_and_keeps_its_agent_twins() -> None:
    spec = COMMANDS["InsertSegment"]
    assert spec.gui is GUI_SENT
    assert spec.mcp == named("segment_insert_tool")
    assert spec.cli == named("podcast segment insert")


@pytest.mark.parametrize(
    ("command_type", "tool", "cli"),
    [
        ("RestoreHistory", "history_restore_tool", "podcast history restore"),
        ("SaveSnapshot", "history_snapshot_save_tool", "podcast history snapshot save"),
        ("RenameSnapshot", "history_snapshot_rename_tool", "podcast history snapshot rename"),
        ("DeleteSnapshot", "history_snapshot_delete_tool", "podcast history snapshot delete"),
        (
            "UndeleteSnapshot",
            "history_snapshot_undelete_tool",
            "podcast history snapshot undelete",
        ),
    ],
)
def test_go_back_and_snapshots_are_sent_by_the_history_panel_and_keep_their_agent_twins(
    command_type: str, tool: str, cli: str
) -> None:
    spec = COMMANDS[command_type]
    assert spec.gui is GUI_SENT
    assert spec.mcp == named(tool, GENERIC_MCP)
    assert spec.cli == named(cli, GENERIC_CLI)
    assert spec.host_only_reason


def test_a_comment_delete_is_sent_by_the_bar_and_keeps_its_agent_twins() -> None:
    spec = COMMANDS["DeleteComment"]
    assert spec.gui is GUI_SENT
    assert spec.mcp == named("delete_comment_tool", GENERIC_MCP)
    assert spec.cli == named("podcast comment delete")


def test_ducking_is_sent_by_the_studio_control_and_keeps_its_agent_twins() -> None:
    spec = COMMANDS["ApplyDucking"]
    assert spec.gui is GUI_SENT
    assert spec.mcp == named("apply_ducking_tool")
    assert spec.cli == named("podcast edit duck", GENERIC_CLI)
    assert spec.host_only_reason is not None


def test_no_audit_placeholder_is_left() -> None:
    assert not hasattr(registry, "UNAUDITED")
    for command_type, spec in COMMANDS.items():
        for decision in (spec.gui, spec.mcp, spec.cli):
            if isinstance(decision, Gap):
                assert "not audited" not in decision.reason, command_type


def test_a_social_clip_delete_has_an_mcp_twin_and_the_cli_reaches_it_generically() -> None:
    spec = COMMANDS["DeleteSocialClip"]
    assert spec.mcp == named("reject_social_clips_tool", GENERIC_MCP)
    assert spec.cli == named("podcast clips list", "podcast doc submit")


KEPT_GAPS = {"EditSelectedRange", "SetTrackMedia"}


def test_generic_reach_closes_every_gap_whose_only_problem_was_no_named_tool() -> None:
    remaining = {
        t
        for t, s in COMMANDS.items()
        if any(isinstance(getattr(s, x), Gap) for x in ("mcp", "cli"))
    }
    assert remaining == KEPT_GAPS


def test_a_type_that_names_the_generic_surface_is_one_the_generic_tool_accepts() -> None:
    for command_type, spec in COMMANDS.items():
        for decision, generic in ((spec.mcp, GENERIC_MCP), (spec.cli, GENERIC_CLI)):
            if isinstance(decision, Named | Gap) and generic in decision.names:
                assert spec.generic_refusal is None, command_type


@pytest.mark.parametrize(
    ("command_type", "mcp", "cli"),
    [
        ("SplitAtTime", ("split_clip_tool",), (GENERIC_CLI,)),
        ("RemoveTrack", ("track_remove_tool", GENERIC_MCP), (GENERIC_CLI,)),
        ("AddTrack", ("track_add_empty_tool", GENERIC_MCP), (GENERIC_CLI,)),
        ("SetTrackMeta", ("track_set_meta_tool", GENERIC_MCP), (GENERIC_CLI,)),
        ("SetClipFade", ("set_clip_fade_tool",), ("podcast edit set-clip-fade",)),
        ("SetClipsFade", ("set_clips_fade_tool",), (GENERIC_CLI,)),
        ("SetClipGain", ("set_clip_gain_tool",), (GENERIC_CLI,)),
        ("SetClipsGain", ("set_clips_gain_tool",), (GENERIC_CLI,)),
        (
            "SetClipAutoReduction",
            ("set_clip_auto_reduction_tool",),
            ("podcast edit set-clip-auto-reduction",),
        ),
        (
            "SetJoinFadeLimit",
            ("set_join_fade_limit_tool",),
            ("podcast episode set-join-fade-limit",),
        ),
        ("SetEnvelope", ("set_envelope",), ("podcast edit list-envelope", GENERIC_CLI)),
        ("ApplyDucking", ("apply_ducking_tool",), ("podcast edit duck", GENERIC_CLI)),
        ("FillRoomTone", ("fill_with_room_tone_tool",), (GENERIC_CLI,)),
        ("SetTranscriptWordsIgnored", ("set_words_ignored_tool",), (GENERIC_CLI,)),
        ("RenameProject", (GENERIC_MCP,), (GENERIC_CLI,)),
        ("SetRecordSessionName", (GENERIC_MCP,), (GENERIC_CLI,)),
        (
            "UpdateChapter",
            ("update_chapter_tool", GENERIC_MCP),
            ("podcast edit update-chapter", GENERIC_CLI),
        ),
        ("AddSocialClip", (GENERIC_MCP,), (GENERIC_CLI,)),
        ("UpdateSocialClip", (GENERIC_MCP,), ("podcast clips list", GENERIC_CLI)),
        ("SuggestPendingEdit", (GENERIC_MCP,), (GENERIC_CLI,)),
        ("ApplyFadeRecommendations", (GENERIC_MCP,), (GENERIC_CLI,)),
        ("AddComment", ("add_comment_tool", GENERIC_MCP), ("podcast comment add", GENERIC_CLI)),
        (
            "DeleteChapter",
            ("remove_chapter_tool", GENERIC_MCP),
            ("podcast edit remove-chapter", GENERIC_CLI),
        ),
        (
            "UpdatePendingEdit",
            ("update_pending_edit_tool", GENERIC_MCP),
            (GENERIC_CLI,),
        ),
        (
            "UpdateSocialClipDetails",
            ("approve_social_clips_tool", GENERIC_MCP),
            ("podcast clips approve", "podcast clips list", GENERIC_CLI),
        ),
    ],
)
def test_a_closed_gap_names_the_generic_surface(
    command_type: str, mcp: tuple[str, ...], cli: tuple[str, ...]
) -> None:
    spec = COMMANDS[command_type]
    assert spec.mcp == named(*mcp)
    assert spec.cli == named(*cli)


def test_the_gaps_that_stay_say_what_the_generic_path_cannot_do() -> None:
    mute = COMMANDS["EditSelectedRange"].cli
    assert isinstance(mute, Gap) and mute.partial
    assert GENERIC_CLI in mute.names and "propos" in mute.reason
    media = COMMANDS["SetTrackMedia"].cli
    assert isinstance(media, Gap) and media.partial
    assert media.names == (GENERIC_CLI,) and "raw/" in media.reason


def test_add_track_names_only_the_tool_that_adds_an_empty_track_besides_the_generic_one() -> None:
    assert COMMANDS["AddTrack"].mcp == named("track_add_empty_tool", GENERIC_MCP)


def test_the_edit_surface_view_lists_every_type_so_the_checker_resolves_all_names() -> None:
    view = edit_surface_commands()
    assert set(view) == set(COMMANDS)
    assert view["AddTrack"]["cli"] == ["podcast doc submit"]
    assert view["SetEnvelope"]["cli"] == ["podcast edit list-envelope", "podcast doc submit"]
    assert "gap" not in view["AddTrack"]
    assert view["EditSelectedRange"]["gap"]["partial"] is True
    assert view["EditSelectedRange"]["cli"] == [
        "podcast edit propose-range-cut",
        "podcast doc submit",
    ]
    assert view["DeleteComment"]["mcp"] == ["delete_comment_tool", GENERIC_MCP]


def test_an_unknown_command_type_is_refused_by_dispatch_and_validation(minimal_project) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    with pytest.raises(CodedValueError) as dispatch:
        apply_command(ws, "NotACommand", {})
    assert dispatch.value.code == "document_command_unknown"
    with pytest.raises(CodedValueError) as validate:
        validate_payload("NotACommand", {})
    assert validate.value.code == "document_command_unknown"


def test_preview_hooks_are_registered_only_on_previewable_commands() -> None:
    from podcast_mcp.services.document_sync.handlers import edits, markers, transcript

    expected = {
        "RestoreAppliedEdit": edits.preview_restore_applied_edit,
        "ApplyDucking": markers.preview_apply_ducking,
        "ApplyWordList": transcript.preview_apply_word_list,
    }
    wired = {t: s.preview for t, s in COMMANDS.items() if s.preview is not None}
    assert wired == expected


def test_dry_run_result_dispatches_exclusively_through_command_spec_preview(
    minimal_project, monkeypatch: pytest.MonkeyPatch
) -> None:
    import inspect

    from podcast_mcp.services.document_sync import service as sync_service
    from podcast_mcp.services.document_sync.commands import DocumentCommand

    source = inspect.getsource(sync_service.dry_run_result)
    assert "RestoreAppliedEdit" not in source
    assert "ApplyDucking" not in source

    ws = ProjectWorkspace.open(minimal_project)
    assert (
        sync_service.dry_run_result(
            ws,
            DocumentCommand(
                type="AddComment",
                payload={"body": "x", "author": "a", "timeline_start": 1.0},
                client_id="c1",
                client_seq=1,
                role="viewer",
            ),
        )
        is None
    )

    seen: list[tuple[ProjectWorkspace, dict[str, Any]]] = []

    def fake_preview(proj_ws: ProjectWorkspace, payload: Any) -> dict[str, Any]:
        seen.append((proj_ws, dict(payload)))
        return {"previewed": True}

    patched = {**COMMANDS, "AddComment": replace(COMMANDS["AddComment"], preview=fake_preview)}
    monkeypatch.setattr(sync_service, "COMMANDS", patched)
    result = sync_service.dry_run_result(
        ws,
        DocumentCommand(
            type="AddComment",
            payload={"body": "x", "author": "a", "timeline_start": 1.0},
            client_id="c1",
            client_seq=2,
            role="viewer",
        ),
    )
    assert result == {"previewed": True}
    assert seen == [(ws, {"body": "x", "author": "a", "timeline_start": 1.0})]


def test_a_spec_without_an_agent_rule_does_not_construct() -> None:
    base = COMMANDS["DeleteChapter"]
    with pytest.raises(TypeError, match="agent"):
        CommandSpec(  # type: ignore[call-arg]
            payload=base.payload,
            handler=base.handler,
            gui=GUI_SENT,
            mcp=GUI_SENT,
            cli=GUI_SENT,
            guest=ReviewRole.EDITOR,
        )


@pytest.mark.parametrize("rule", [Allow, AllowOwn, Refuse])
def test_an_agent_rule_that_lets_or_refuses_needs_a_reason(rule: type[Any]) -> None:
    with pytest.raises(CodedValueError, match="needs a reason"):
        rule(" ")


def test_a_guest_capability_belongs_to_the_comments_family_only() -> None:
    base = COMMANDS["DeleteChapter"]
    with pytest.raises(CodedValueError, match="comments-family"):
        replace(base, guest_capability="comment")
    assert COMMANDS["AddReply"].guest_capability == "reply"
    assert {t for t, s in COMMANDS.items() if s.guest_capability} == {
        "AddComment",
        "AddReply",
        "SetActionDone",
    }


def test_commenter_own_only_is_set_only_where_a_commenter_proposes_and_an_editor_applies() -> None:
    assert {t for t, s in COMMANDS.items() if s.commenter_own_only} == {"UpdatePendingEdit"}
    for command_type in ("DeleteChapter", "SuggestPendingEdit", "AddComment"):
        with pytest.raises(CodedValueError, match="own-only"):
            replace(COMMANDS[command_type], commenter_own_only=True)


def test_every_command_describes_its_payload_for_the_host() -> None:
    assert COMMANDS["AddChapter"].describe({"time": 12.0, "title": "Intro"}).text == (
        "Add chapter 'Intro' at 12.0s"
    )
    summary = COMMANDS["CutRange"].describe({"start": 1.0, "end": 2.0, "mode": "ripple"})
    assert summary.span == (1.0, 2.0)
    assert summary.text.startswith("Cut range (")


@pytest.mark.parametrize(
    "command_type",
    [
        "SetProgramMode",
        "SetDirectorParams",
        "PinShot",
        "UnpinShots",
        "SetShotAngle",
        "MarkShotsReviewed",
    ],
)
def test_the_program_panel_sends_every_program_command(command_type: str) -> None:
    assert COMMANDS[command_type].gui is GUI_SENT


@pytest.mark.parametrize("command_type", sorted(t for t in COMMANDS if t.endswith("Overlay")))
def test_the_overlays_panel_sends_every_overlay_command(command_type: str) -> None:
    assert COMMANDS[command_type].gui is GUI_SENT


@pytest.mark.parametrize(
    "command_type",
    [
        "SetShotFraming",
        "SetCameraFraming",
        "SetCameraWide",
        "SetCameraFollows",
        "SetCameraLabel",
        "SetCaptions",
        "SetVideoColors",
        "SetVideoFont",
        "SetOutputs",
    ],
)
def test_the_video_panels_send_framing_captions_and_outputs(command_type: str) -> None:
    assert COMMANDS[command_type].gui is GUI_SENT
