"""One registry of document commands: payload, handler, guest access and surface decisions.

Every document command type has exactly one ``CommandSpec``. Handler dispatch (``apply_command``),
payload validation (``payloads.validate_payload``) and the guest role sets in ``capabilities``
derive from it. An entry that names no decision for the GUI, MCP and CLI surfaces does not
construct, and a type with no entry fails at import.

- ``named(...)`` lists the sender or the tools that perform the edit (GUI source, MCP tool names,
  ``podcast ...`` commands). ``scripts/check_capabilities_manifest.py`` resolves each name.
- ``exempt(reason)`` records that the surface deliberately has no twin.
- ``gap(reason, ...)`` records a missing twin. The pinned list in
  ``tests/test_capabilities_manifest.py`` only shrinks.

``GENERIC_MCP`` and ``GENERIC_CLI`` name the generic surfaces (``generic.py``) that reach any type
without a ``generic_refusal``, so a command with no named tool is ``named(GENERIC_MCP)``, not a gap.

Imports: this module sits above ``payloads`` and ``handlers`` and below ``capabilities`` and
``service``. Nothing it imports may import it back.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, get_args

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import ReviewRole
from podcast_mcp.services.document_sync import payloads as p
from podcast_mcp.services.document_sync.command_spec import (
    GENERIC_CLI as GENERIC_CLI,
)
from podcast_mcp.services.document_sync.command_spec import (
    GENERIC_MCP as GENERIC_MCP,
)
from podcast_mcp.services.document_sync.command_spec import (
    GUI_SENT as GUI_SENT,
)
from podcast_mcp.services.document_sync.command_spec import (
    NO_GUI_SENDER as NO_GUI_SENDER,
)
from podcast_mcp.services.document_sync.command_spec import (
    CommandSpec as CommandSpec,
)
from podcast_mcp.services.document_sync.command_spec import (
    Decision as Decision,
)
from podcast_mcp.services.document_sync.command_spec import (
    Exempt as Exempt,
)
from podcast_mcp.services.document_sync.command_spec import (
    Family as Family,
)
from podcast_mcp.services.document_sync.command_spec import (
    Gap as Gap,
)
from podcast_mcp.services.document_sync.command_spec import (
    Handler as Handler,
)
from podcast_mcp.services.document_sync.command_spec import (
    Named as Named,
)
from podcast_mcp.services.document_sync.command_spec import (
    PreviewHandler as PreviewHandler,
)
from podcast_mcp.services.document_sync.command_spec import (
    exempt as exempt,
)
from podcast_mcp.services.document_sync.command_spec import (
    gap as gap,
)
from podcast_mcp.services.document_sync.command_spec import (
    named as named,
)
from podcast_mcp.services.document_sync.commands import DocumentCommandType
from podcast_mcp.services.document_sync.handlers import (
    comments,
    edits,
    episode,
    feed,
    history,
    markers,
    session_suggestion,
    speaker,
    transcript,
)
from podcast_mcp.util.coded_error import CodedValueError

COMMANDS: Mapping[str, CommandSpec] = MappingProxyType(
    {
        "AddComment": CommandSpec(
            payload=p.AddCommentPayload,
            handler=comments.add_comment,
            family="comments",
            gui=GUI_SENT,
            mcp=named("add_comment_tool", GENERIC_MCP),
            cli=named("podcast comment add", GENERIC_CLI),
        ),
        "UpdateComment": CommandSpec(
            payload=p.UpdateCommentPayload,
            handler=comments.update_comment,
            family="comments",
            gui=GUI_SENT,
            mcp=named("update_comment_tool"),
            cli=named("podcast comment update"),
        ),
        "ResolveComment": CommandSpec(
            payload=p.ResolveCommentPayload,
            handler=comments.resolve_comment,
            family="comments",
            gui=GUI_SENT,
            mcp=named("resolve_comment_tool"),
            cli=named("podcast comment resolve"),
        ),
        "DeleteComment": CommandSpec(
            payload=p.DeleteCommentPayload,
            handler=comments.delete_comment,
            family="comments",
            gui=GUI_SENT,
            mcp=named("delete_comment_tool", GENERIC_MCP),
            cli=named("podcast comment delete"),
        ),
        "AddReply": CommandSpec(
            payload=p.AddReplyPayload,
            handler=comments.add_reply,
            family="comments",
            gui=GUI_SENT,
            mcp=named("add_comment_reply_tool"),
            cli=named("podcast comment reply"),
        ),
        "SetActionDone": CommandSpec(
            payload=p.SetActionDonePayload,
            handler=comments.set_action_done,
            family="comments",
            gui=GUI_SENT,
            mcp=named("set_comment_action_done_tool"),
            cli=named("podcast comment done"),
        ),
        "AddAction": CommandSpec(
            payload=p.AddActionPayload,
            handler=comments.add_action,
            family="comments",
            gui=NO_GUI_SENDER,
            mcp=named("add_comment_action_tool", GENERIC_MCP),
            cli=named("podcast comment add-action"),
        ),
        "UndoHistory": CommandSpec(
            payload=p.UndoHistoryPayload,
            handler=history.undo_history,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("history_undo"),
            cli=named("podcast undo"),
        ),
        "RedoHistory": CommandSpec(
            payload=p.RedoHistoryPayload,
            handler=history.redo_history,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("history_redo"),
            cli=named("podcast redo"),
        ),
        "GotoHistory": CommandSpec(
            payload=p.GotoHistoryPayload,
            handler=history.goto_history,
            host_only_reason="jumping to an arbitrary history index rewinds other people's steps; share guests undo and redo only their own edits",
            gui=NO_GUI_SENDER,
            mcp=named("history_goto_tool", GENERIC_MCP),
            cli=named("podcast history goto", GENERIC_CLI),
        ),
        "RecordHistory": CommandSpec(
            payload=p.RecordHistoryPayload,
            handler=history.record_history,
            host_only_reason="manual history checkpoints belong to the host's history log, which share guests never read",
            gui=NO_GUI_SENDER,
            mcp=named("history_record", GENERIC_MCP),
            cli=named("podcast history record", GENERIC_CLI),
        ),
        "ApproveEdits": CommandSpec(
            payload=p.ApproveEditsPayload,
            handler=edits.approve_edits,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("approve_edits_tool"),
            cli=named("podcast edit approve"),
        ),
        "RejectEdits": CommandSpec(
            payload=p.RejectEditsPayload,
            handler=edits.reject_edits,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("reject_edits_tool"),
            cli=named("podcast edit reject"),
        ),
        "ApplySuggestedActions": CommandSpec(
            payload=p.ApplySuggestedActionsPayload,
            handler=edits.apply_suggested_actions,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("apply_suggested_actions_tool"),
            cli=named("podcast edit apply-suggested"),
        ),
        "UpdatePendingEdit": CommandSpec(
            payload=p.UpdatePendingEditPayload,
            handler=edits.update_pending_edit,
            guest=ReviewRole.COMMENTER,
            gui=GUI_SENT,
            mcp=named("update_pending_edit_tool", GENERIC_MCP),
            cli=named(GENERIC_CLI),
        ),
        "RestoreAppliedEdit": CommandSpec(
            payload=p.RestoreAppliedEditPayload,
            handler=edits.restore_applied_edit,
            preview=edits.preview_restore_applied_edit,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("revert_applied_edit_tool"),
            cli=named("podcast edit restore-edit"),
        ),
        "RestoreClipBleed": CommandSpec(
            payload=p.RestoreClipBleedPayload,
            handler=edits.restore_clip_bleed,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("restore_clip_bleed_tool"),
            cli=named("podcast edit restore-clip-bleed"),
        ),
        "SetClipFade": CommandSpec(
            payload=p.SetClipFadePayload,
            handler=edits.set_clip_fade,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("set_clip_fade_tool"),
            cli=named("podcast edit set-clip-fade"),
        ),
        "SetClipsFade": CommandSpec(
            payload=p.SetClipsFadePayload,
            handler=edits.set_clips_fade,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("set_clips_fade_tool"),
            cli=named(GENERIC_CLI),
        ),
        "SetClipGain": CommandSpec(
            payload=p.SetClipGainPayload,
            handler=edits.set_clip_gain,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("set_clip_gain_tool"),
            cli=named(GENERIC_CLI),
        ),
        "SetClipsGain": CommandSpec(
            payload=p.SetClipsGainPayload,
            handler=edits.set_clips_gain,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("set_clips_gain_tool"),
            cli=named(GENERIC_CLI),
        ),
        "SetJoinFadeLimit": CommandSpec(
            payload=p.SetJoinFadeLimitPayload,
            handler=edits.set_join_fade_limit,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("set_join_fade_limit_tool"),
            cli=named("podcast episode set-join-fade-limit"),
        ),
        "TrimClipEdge": CommandSpec(
            payload=p.TrimClipEdgePayload,
            handler=edits.trim_clip_edge,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("trim_clip_edge_tool"),
            cli=named("podcast edit trim-clip"),
        ),
        "RollClipJoin": CommandSpec(
            payload=p.RollClipJoinPayload,
            handler=edits.roll_clip_join,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("roll_clip_join_tool"),
            cli=named("podcast edit roll-join"),
        ),
        "SetJoinMode": CommandSpec(
            payload=p.SetJoinModePayload,
            handler=edits.set_join_mode,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("set_join_mode_tool"),
            cli=named(GENERIC_CLI),
        ),
        "SetClipJoin": CommandSpec(
            payload=p.SetClipJoinPayload,
            handler=edits.set_clip_join,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("set_clip_join_tool"),
            cli=named("podcast edit set-clip-join"),
        ),
        "ApplyFadeRecommendations": CommandSpec(
            payload=p.ApplyFadeRecommendationsPayload,
            handler=edits.apply_fade_recommendations,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named(GENERIC_MCP),
            cli=named(GENERIC_CLI),
        ),
        "ApplyFadeRecommendationList": CommandSpec(
            payload=p.ApplyFadeRecommendationListPayload,
            handler=edits.apply_fade_recommendation_list,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("apply_fade_recommendations_tool"),
            cli=named(GENERIC_CLI),
        ),
        "SetEffectBypass": CommandSpec(
            payload=p.SetEffectBypassPayload,
            handler=edits.set_effect_bypass,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("set_effect_bypass_tool"),
            cli=named(GENERIC_CLI),
        ),
        "AddEffect": CommandSpec(
            payload=p.AddEffectPayload,
            handler=edits.add_effect,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("add_effect_tool"),
            cli=named(GENERIC_CLI),
        ),
        "ReconcileTranscript": CommandSpec(
            payload=p.ReconcileTranscriptPayload,
            handler=edits.reconcile_transcript,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("reconcile_transcript_tool"),
            cli=named("podcast edit reconcile-transcript"),
        ),
        "SuppressBleed": CommandSpec(
            payload=p.SuppressBleedPayload,
            handler=edits.suppress_bleed,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("apply_bleed_suppression_tool"),
            cli=named("podcast edit suppress-bleed"),
        ),
        "SuppressLowAudibility": CommandSpec(
            payload=p.SuppressLowAudibilityPayload,
            handler=edits.suppress_low_audibility,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("apply_low_audibility_suppression_tool"),
            cli=named("podcast edit suppress-low-audibility"),
        ),
        "SetBleedAlignmentMode": CommandSpec(
            payload=p.SetBleedAlignmentModePayload,
            handler=edits.set_bleed_alignment_mode,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("set_retained_bleed_alignment_mode_tool"),
            cli=named("podcast edit bleed-alignment-choice"),
        ),
        "RemoveEffect": CommandSpec(
            payload=p.RemoveEffectPayload,
            handler=edits.remove_effect,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("remove_effect_tool"),
            cli=named(GENERIC_CLI),
        ),
        "ReplaceTranscriptMatches": CommandSpec(
            payload=p.ReplaceTranscriptMatchesPayload,
            handler=transcript.replace_transcript_matches,
            guest=ReviewRole.EDITOR,
            family="transcript",
            gui=GUI_SENT,
            mcp=named("find_replace_transcript_tool"),
            cli=named("podcast transcript find-replace"),
        ),
        "CorrectTranscriptWord": CommandSpec(
            payload=p.CorrectTranscriptWordPayload,
            handler=transcript.correct_transcript_word,
            guest=ReviewRole.EDITOR,
            family="transcript",
            gui=GUI_SENT,
            mcp=named("correct_transcript_tool"),
            cli=named("podcast transcript correct"),
        ),
        "ApplyTranscriptCleanup": CommandSpec(
            payload=p.ApplyTranscriptCleanupPayload,
            handler=transcript.apply_transcript_cleanup,
            guest=ReviewRole.EDITOR,
            family="transcript",
            gui=NO_GUI_SENDER,
            mcp=named("apply_transcript_cleanup_tool"),
            cli=named("podcast transcript cleanup-batch"),
        ),
        "PrecorrectTranscript": CommandSpec(
            payload=p.PrecorrectTranscriptPayload,
            handler=transcript.precorrect_transcript,
            host_only_reason="uses the host's transcript context and correction reports",
            family="transcript",
            gui=NO_GUI_SENDER,
            mcp=named("precorrect_transcript_tool"),
            cli=named("podcast transcript precorrect --apply"),
            generic_refusal="Use precorrect_transcript_tool or podcast transcript precorrect --apply to receive the detailed report.",
        ),
        "VerifyTranscript": CommandSpec(
            payload=p.VerifyTranscriptPayload,
            handler=transcript.verify_transcript,
            guest=ReviewRole.EDITOR,
            family="transcript",
            gui=NO_GUI_SENDER,
            mcp=named("verify_transcript_tool"),
            cli=named(GENERIC_CLI),
        ),
        "CorrectTranscriptPhrase": CommandSpec(
            payload=p.CorrectTranscriptPhrasePayload,
            handler=transcript.correct_transcript_phrase,
            guest=ReviewRole.EDITOR,
            family="transcript",
            gui=GUI_SENT,
            mcp=named("correct_transcript_phrase_tool"),
            cli=named("podcast transcript correct-phrase"),
        ),
        "SetTranscriptWordSuppressed": CommandSpec(
            payload=p.SetTranscriptWordSuppressedPayload,
            handler=transcript.set_transcript_word_suppressed,
            guest=ReviewRole.EDITOR,
            family="transcript",
            gui=GUI_SENT,
            mcp=named("set_word_suppressed_tool"),
            cli=named("podcast transcript suppress-word"),
        ),
        "SetTranscriptWordAutomatic": CommandSpec(
            payload=p.SetTranscriptWordAutomaticPayload,
            handler=transcript.set_transcript_word_automatic,
            guest=ReviewRole.EDITOR,
            family="transcript",
            gui=GUI_SENT,
            mcp=named("set_word_automatic_tool"),
            cli=named("podcast transcript suppress-word --automatic"),
        ),
        "SetTranscriptWordsIgnored": CommandSpec(
            payload=p.SetTranscriptWordsIgnoredPayload,
            handler=transcript.set_transcript_words_ignored,
            guest=ReviewRole.EDITOR,
            family="transcript",
            gui=GUI_SENT,
            mcp=named("set_words_ignored_tool"),
            cli=named(GENERIC_CLI),
        ),
        "SetTranscriptWordTiming": CommandSpec(
            payload=p.SetTranscriptWordTimingPayload,
            handler=transcript.set_transcript_word_timing,
            guest=ReviewRole.EDITOR,
            family="transcript",
            gui=GUI_SENT,
            mcp=named("set_word_timing_tool"),
            cli=named("podcast transcript set-word-timing"),
        ),
        "LabelSpeakerWindow": CommandSpec(
            payload=p.LabelSpeakerWindowPayload,
            handler=speaker.label_speaker_window,
            host_only_reason="runs the speaker model on the host while it holds the project lock",
            family="transcript",
            gui=NO_GUI_SENDER,
            mcp=named("speaker_label_tool"),
            cli=named("podcast speaker label"),
        ),
        "AddChapter": CommandSpec(
            payload=p.AddChapterPayload,
            handler=markers.add_chapter,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("add_chapter_tool"),
            cli=named("podcast edit add-chapter"),
        ),
        "ProposeChapter": CommandSpec(
            payload=p.ProposeChapterPayload,
            handler=markers.handle_propose_chapter,
            guest=ReviewRole.COMMENTER,
            editor_applies=False,
            gui=NO_GUI_SENDER,
            mcp=named("add_chapter_tool"),
            cli=named("podcast edit add-chapter", GENERIC_CLI),
        ),
        "UpdateChapter": CommandSpec(
            payload=p.UpdateChapterPayload,
            handler=markers.update_chapter,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named(GENERIC_MCP),
            cli=named(GENERIC_CLI),
        ),
        "DeleteChapter": CommandSpec(
            payload=p.DeleteChapterPayload,
            handler=markers.delete_chapter,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("remove_chapter_tool", GENERIC_MCP),
            cli=named("podcast edit remove-chapter", GENERIC_CLI),
        ),
        "SetFeedField": CommandSpec(
            payload=p.SetFeedFieldPayload,
            handler=feed.set_feed_field,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("feed_set"),
            cli=named("podcast feed set"),
        ),
        "ClearFeedField": CommandSpec(
            payload=p.ClearFeedFieldPayload,
            handler=feed.clear_feed_field,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("feed_unset"),
            cli=named("podcast feed unset"),
        ),
        "SetFeedShow": CommandSpec(
            payload=p.SetFeedShowPayload,
            handler=feed.set_feed_show,
            host_only_reason="links an episode to a show in the host's own show store",
            generic_refusal=(
                "resolve or create the show through feed_set/feed_unset with field show, "
                "or podcast feed set/unset show"
            ),
            gui=NO_GUI_SENDER,
            mcp=named("feed_set", "feed_unset"),
            cli=named("podcast feed set", "podcast feed unset"),
        ),
        "AddSocialClip": CommandSpec(
            payload=p.AddSocialClipPayload,
            handler=markers.add_social_clip,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named(GENERIC_MCP),
            cli=named(GENERIC_CLI),
        ),
        "UpdateSocialClip": CommandSpec(
            payload=p.UpdateSocialClipPayload,
            handler=markers.update_social_clip,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named(GENERIC_MCP),
            cli=named("podcast clips list", GENERIC_CLI),
        ),
        "ProposeSocialClips": CommandSpec(
            payload=p.ProposeSocialClipsPayload,
            handler=markers.propose_social_clips,
            host_only_reason="a rerun recomputes the whole candidate list and holds the project lock, so a share link never starts one",
            gui=GUI_SENT,
            mcp=named("propose_social_clips_tool", GENERIC_MCP),
            cli=named("podcast clips propose", GENERIC_CLI),
        ),
        "ApproveSocialClips": CommandSpec(
            payload=p.ApproveSocialClipsPayload,
            handler=markers.approve_social_clips,
            host_only_reason="approving clips decides what exports, so a share link never approves them",
            gui=NO_GUI_SENDER,
            mcp=named("approve_social_clips_tool", GENERIC_MCP),
            cli=named("podcast clips approve", GENERIC_CLI),
        ),
        "RejectSocialClips": CommandSpec(
            payload=p.RejectSocialClipsPayload,
            handler=markers.reject_social_clips,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("reject_social_clips_tool", GENERIC_MCP),
            cli=named(GENERIC_CLI),
        ),
        "UpdateSocialClipDetails": CommandSpec(
            payload=p.UpdateSocialClipDetailsPayload,
            handler=markers.update_social_clip_details,
            host_only_reason="approving a clip decides what exports, so a share link never retitles or approves one",
            gui=GUI_SENT,
            mcp=named("approve_social_clips_tool", GENERIC_MCP),
            cli=named("podcast clips approve", "podcast clips list", GENERIC_CLI),
        ),
        "DeleteSocialClip": CommandSpec(
            payload=p.DeleteSocialClipPayload,
            handler=markers.delete_social_clip,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("reject_social_clips_tool", GENERIC_MCP),
            cli=named("podcast clips list", GENERIC_CLI),
        ),
        "SetEnvelope": CommandSpec(
            payload=p.SetEnvelopePayload,
            handler=markers.set_envelope,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("set_envelope"),
            cli=named("podcast edit list-envelope", GENERIC_CLI),
        ),
        "ProposeEnvelope": CommandSpec(
            payload=p.ProposeEnvelopePayload,
            handler=markers.handle_propose_envelope,
            guest=ReviewRole.COMMENTER,
            editor_applies=False,
            gui=NO_GUI_SENDER,
            mcp=named("set_envelope"),
            cli=named(GENERIC_CLI),
        ),
        "ApplyDucking": CommandSpec(
            payload=p.ApplyDuckingPayload,
            handler=markers.apply_ducking,
            preview=markers.preview_apply_ducking,
            host_only_reason="writes volume envelopes on several tracks at once",
            gui=GUI_SENT,
            mcp=named("apply_ducking_tool"),
            cli=named("podcast edit duck", GENERIC_CLI),
        ),
        "ProposeDucking": CommandSpec(
            payload=p.ProposeDuckingPayload,
            handler=markers.handle_propose_ducking,
            guest=ReviewRole.COMMENTER,
            editor_applies=False,
            gui=NO_GUI_SENDER,
            mcp=named("apply_ducking_tool"),
            cli=named("podcast edit duck", GENERIC_CLI),
        ),
        "EditSelectedRange": CommandSpec(
            payload=p.EditSelectedRangePayload,
            handler=edits.edit_selected_range,
            guest=ReviewRole.COMMENTER,
            gui=GUI_SENT,
            mcp=named("propose_range_cut_tool", "propose_range_mute_tool"),
            cli=gap(
                "The GUI applies a host's cut or mute directly; the CLI only proposes one for review "
                "(propose-range-cut for one range of a cut, and podcast doc submit EditSelectedRange "
                "for a mute or for several speakers' targets at once), "
                "so the host-applied mute of daw.range.mute has no agent path",
                "podcast edit propose-range-cut",
                GENERIC_CLI,
                partial=True,
            ),
        ),
        "SuggestPendingEdit": CommandSpec(
            payload=p.SuggestPendingEditPayload,
            handler=markers.suggest_pending_edit,
            guest=ReviewRole.COMMENTER,
            editor_applies=False,
            gui=NO_GUI_SENDER,
            mcp=named(GENERIC_MCP),
            cli=named(GENERIC_CLI),
        ),
        "StageTimeRangeCut": CommandSpec(
            payload=p.StageTimeRangeCutPayload,
            handler=edits.stage_time_range_cut,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("cut_time_range_tool"),
            cli=named("podcast edit cut-range"),
        ),
        "StageTextMatchCut": CommandSpec(
            payload=p.StageTextMatchCutPayload,
            handler=edits.stage_text_match_cut,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("cut_text_match_tool"),
            cli=named("podcast edit cut-text"),
        ),
        "StageUtteranceCut": CommandSpec(
            payload=p.StageUtteranceCutPayload,
            handler=edits.stage_utterance_cut,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("cut_utterance_tool"),
            cli=named("podcast edit cut-utterance"),
        ),
        "StageWordsCut": CommandSpec(
            payload=p.StageWordsCutPayload,
            handler=edits.stage_words_cut,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("cut_words_tool"),
            cli=named(GENERIC_CLI),
        ),
        "SplitAtTime": CommandSpec(
            payload=p.SplitAtTimePayload,
            handler=edits.split_at_time,
            guest=ReviewRole.COMMENTER,
            family="structural",
            gui=GUI_SENT,
            mcp=named("split_clip_tool"),
            cli=named(GENERIC_CLI),
        ),
        "DeleteClip": CommandSpec(
            payload=p.DeleteClipPayload,
            handler=edits.delete_clip,
            guest=ReviewRole.COMMENTER,
            family="structural",
            gui=GUI_SENT,
            mcp=named("delete_clips_tool"),
            cli=named("podcast edit delete-clips"),
        ),
        "DuplicateSegment": CommandSpec(
            payload=p.DuplicateSegmentPayload,
            handler=edits.duplicate_segment,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("duplicate_segment_tool"),
            cli=named(GENERIC_CLI),
        ),
        "MoveSegment": CommandSpec(
            payload=p.MoveSegmentPayload,
            handler=edits.move_segment,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("move_segment_tool"),
            cli=named("podcast edit move"),
        ),
        "InsertGap": CommandSpec(
            payload=p.InsertGapPayload,
            handler=edits.insert_gap,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("insert_gap_tool"),
            cli=named("podcast edit insert-gap"),
        ),
        "InsertSegment": CommandSpec(
            payload=p.InsertSegmentPayload,
            handler=edits.insert_segment,
            generic_refusal=(
                "it pins the segment version and has a dry-run preview that journals nothing; "
                "use segment_insert_tool or podcast segment insert"
            ),
            host_only_reason="reads the host's own segment library, which a share link never reaches",
            gui=GUI_SENT,
            mcp=named("segment_insert_tool"),
            cli=named("podcast segment insert"),
        ),
        "UpdateSegment": CommandSpec(
            payload=p.UpdateSegmentPayload,
            handler=edits.update_segment,
            generic_refusal="preview with segment_update_tool or podcast segment update, then pass its exact revision token",
            host_only_reason="reads the host's own segment library, like InsertSegment",
            gui=NO_GUI_SENDER,
            mcp=named("segment_update_tool"),
            cli=named("podcast segment update"),
        ),
        "FillRoomTone": CommandSpec(
            payload=p.FillRoomTonePayload,
            handler=edits.fill_room_tone,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("fill_with_room_tone_tool"),
            cli=named(GENERIC_CLI),
        ),
        "ExtractRoomToneBed": CommandSpec(
            payload=p.ExtractRoomToneBedPayload,
            handler=edits.extract_room_tone_bed,
            host_only_reason="decodes the track's whole source audio on the host, which a share link never reaches",
            gui=GUI_SENT,
            mcp=named("extract_room_tone_bed_tool"),
            cli=named("podcast track room-tone extract"),
        ),
        "ClearExtractedRoomToneBed": CommandSpec(
            payload=p.ClearExtractedRoomToneBedPayload,
            handler=edits.clear_extracted_room_tone_bed,
            host_only_reason="undoes a host-side extraction, which a share link never makes",
            gui=GUI_SENT,
            mcp=named("clear_extracted_room_tone_bed_tool"),
            cli=named("podcast track room-tone clear"),
        ),
        "ApplyAutoEdits": CommandSpec(
            payload=p.ApplyAutoEditsPayload,
            handler=edits.apply_auto_edits,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("apply_edits"),
            cli=named("podcast apply-edits"),
        ),
        "ProposeTighten": CommandSpec(
            payload=p.ProposeTightenPayload,
            handler=edits.propose_tighten,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("propose_edits"),
            cli=named("podcast propose-edits"),
        ),
        "ApplyEditPlan": CommandSpec(
            payload=p.ApplyEditPlanPayload,
            handler=edits.apply_edit_plan,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("apply_edit_plan_tool"),
            cli=named(GENERIC_CLI),
        ),
        "ShortenWordGaps": CommandSpec(
            payload=p.ShortenWordGapsPayload,
            handler=edits.shorten_word_gaps,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("shorten_gaps_tool"),
            cli=named("podcast edit shorten-gaps"),
        ),
        "StripSilence": CommandSpec(
            payload=p.StripSilencePayload,
            handler=edits.strip_silence,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("strip_silence_tool"),
            cli=named("podcast edit strip-silence"),
        ),
        "FadeJoins": CommandSpec(
            payload=p.FadeJoinsPayload,
            handler=edits.fade_joins,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("fade_joins_tool"),
            cli=named("podcast edit fade-joins"),
        ),
        "CrossfadeJoins": CommandSpec(
            payload=p.CrossfadeJoinsPayload,
            handler=edits.crossfade_joins,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("crossfade_joins_tool"),
            cli=named("podcast edit crossfade-joins"),
        ),
        "MoveByText": CommandSpec(
            payload=p.MoveByTextPayload,
            handler=edits.move_by_text,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("move_by_text_tool"),
            cli=named("podcast edit move"),
        ),
        "MoveClips": CommandSpec(
            payload=p.MoveClipsPayload,
            handler=edits.move_clips,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("move_clips_tool"),
            cli=named("podcast edit move-clips"),
        ),
        "PasteSegment": CommandSpec(
            payload=p.PasteSegmentPayload,
            handler=edits.paste_segment,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("paste_segment_tool"),
            cli=named("podcast edit paste-segment"),
        ),
        "CutRange": CommandSpec(
            payload=p.CutRangePayload,
            handler=edits.cut_range,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("ripple_delete_tool"),
            cli=named("podcast edit ripple-delete"),
        ),
        "RippleDeleteText": CommandSpec(
            payload=p.RippleDeleteTextPayload,
            handler=edits.ripple_delete_text,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("ripple_delete_text_tool"),
            cli=named("podcast edit ripple-delete"),
        ),
        "RenameProject": CommandSpec(
            payload=p.RenameProjectPayload,
            handler=episode.rename_project,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named(GENERIC_MCP),
            cli=named(GENERIC_CLI),
        ),
        "SetRecordSessionName": CommandSpec(
            payload=p.SetRecordSessionNamePayload,
            handler=episode.set_record_session_name,
            host_only_reason="naming a record session edits who the host recorded with",
            gui=GUI_SENT,
            mcp=named(GENERIC_MCP),
            cli=named(GENERIC_CLI),
        ),
        "AcceptSessionSuggestion": CommandSpec(
            payload=p.AcceptSessionSuggestionPayload,
            handler=session_suggestion.accept_session_suggestion,
            host_only_reason="placing a staged recording is the host's call",
            gui=GUI_SENT,
            mcp=named("accept_session_suggestion_tool"),
            cli=named("podcast review accept-session-suggestion"),
        ),
        "SkipSessionSuggestion": CommandSpec(
            payload=p.SkipSessionSuggestionPayload,
            handler=session_suggestion.skip_session_suggestion,
            host_only_reason="discarding a staged recording is the host's call",
            gui=GUI_SENT,
            mcp=named("skip_session_suggestion_tool"),
            cli=named("podcast review skip-session-suggestion"),
        ),
        "SelectSessionTake": CommandSpec(
            payload=p.SelectSessionTakePayload,
            handler=session_suggestion.select_session_take,
            host_only_reason="choosing a staged recording's take is the host's call",
            gui=GUI_SENT,
            mcp=named("select_session_take_tool"),
            cli=named("podcast review select-session-take"),
        ),
        "AddTrack": CommandSpec(
            payload=p.AddTrackPayload,
            handler=episode.add_track,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("track_add_empty_tool", GENERIC_MCP),
            cli=named(GENERIC_CLI),
        ),
        "SetTrackMedia": CommandSpec(
            payload=p.SetTrackMediaPayload,
            handler=episode.set_track_media,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("track_set_media_tool"),
            cli=gap(
                "podcast doc submit attaches audio already in the workspace raw/ folder; importing a file "
                "from elsewhere (the GUI upload) has no CLI, and podcast episode add-track adds a new track",
                GENERIC_CLI,
                partial=True,
            ),
        ),
        "SetTrackMeta": CommandSpec(
            payload=p.SetTrackMetaPayload,
            handler=episode.set_track_meta,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("track_set_meta_tool", GENERIC_MCP),
            cli=named(GENERIC_CLI),
        ),
        "SetTrackFader": CommandSpec(
            payload=p.SetTrackFaderPayload,
            handler=episode.set_track_volume,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("track_set_volume_tool"),
            cli=named("podcast episode set-track-volume"),
        ),
        "SetTrackMute": CommandSpec(
            payload=p.SetTrackMutePayload,
            handler=episode.set_track_mute,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("track_set_mute_tool"),
            cli=named("podcast episode set-track-mute"),
        ),
        "RemoveTrack": CommandSpec(
            payload=p.RemoveTrackPayload,
            handler=episode.remove_track,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("track_remove_tool", GENERIC_MCP),
            cli=named(GENERIC_CLI),
        ),
        "ReorderTrack": CommandSpec(
            payload=p.ReorderTrackPayload,
            handler=episode.reorder_track,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("track_reorder_tool"),
            cli=named("podcast episode reorder-track"),
        ),
    }
)


def _check_complete() -> None:
    types = set(get_args(DocumentCommandType))
    if set(COMMANDS) != types:
        raise RuntimeError(
            "document command registry out of sync with DocumentCommandType: "
            f"missing {sorted(types - set(COMMANDS))}, extra {sorted(set(COMMANDS) - types)}"
        )
    if set(p.PAYLOAD_MODELS) != set(COMMANDS):
        raise RuntimeError(
            "payload models out of sync with the document command registry: "
            f"payload without a spec {sorted(set(p.PAYLOAD_MODELS) - set(COMMANDS))}, "
            f"spec without a payload {sorted(set(COMMANDS) - set(p.PAYLOAD_MODELS))}"
        )
    wrong = sorted(t for t, s in COMMANDS.items() if p.PAYLOAD_MODELS.get(t) is not s.payload)
    if wrong:
        raise RuntimeError(f"registry payload differs from the payloads module for {wrong}")


_check_complete()


def commands_in_family(family: Family) -> frozenset[str]:
    return frozenset(t for t, s in COMMANDS.items() if s.family == family)


def gui_named_types() -> frozenset[str]:
    return frozenset(t for t, s in COMMANDS.items() if isinstance(s.gui, Named))


def apply_command(
    ws: ProjectWorkspace, command_type: str, payload: dict[str, Any]
) -> Mapping[str, Any]:
    spec = COMMANDS.get(command_type)
    if spec is None:
        raise CodedValueError(
            f"unknown document command: {command_type}", code="document_command_unknown"
        )
    return spec.handler(ws, payload)


def edit_surface_commands() -> Mapping[str, Mapping[str, Any]]:
    """Every command's MCP and CLI decisions in the shape ``scripts/check_capabilities_manifest.py`` checks."""
    view: dict[str, dict[str, Any]] = {}
    for command_type in sorted(COMMANDS):
        spec = COMMANDS[command_type]
        entry: dict[str, Any] = {"mcp": [], "cli": []}
        for surface in ("mcp", "cli"):
            decision = getattr(spec, surface)
            if isinstance(decision, Named | Gap):
                entry[surface] = list(decision.names)
            if isinstance(decision, Gap):
                entry["gap"] = {"reason": decision.reason}
                if decision.partial:
                    entry["gap"]["partial"] = True
            elif isinstance(decision, Exempt):
                entry["exempt"] = {"reason": decision.reason}
        view[command_type] = entry
    return view
