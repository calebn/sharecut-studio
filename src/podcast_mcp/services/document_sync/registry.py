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

from podcast_mcp.models.agent_policy import HoldIf, Propose
from podcast_mcp.project.history.episode_at import Past
from podcast_mcp.project.history.held_times import with_read_times_now
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import ReviewRole
from podcast_mcp.services.document_sync import (
    command_summary,
    payloads_clips,
    payloads_pending_edits,
    payloads_session,
    payloads_timeline,
    payloads_tracks,
    payloads_transcript,
)
from podcast_mcp.services.document_sync import payloads as p
from podcast_mcp.services.document_sync.command_spec import (
    ALREADY_A_PROPOSAL,
    HOLD,
    HOST_DECIDES,
    OWN_APPLIED_EDIT,
    OWN_CLIP_BLEED,
    OWN_PENDING_ITEM,
    OWN_PLAIN_ITEM,
    OWN_PROPOSAL,
    check_registry_complete,
    project_edit_surface_commands,
)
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
    edits,
    episode,
    markers,
    session_suggestion,
    speaker,
    transcript,
)
from podcast_mcp.services.document_sync.payloads_word_list import ApplyWordListPayload
from podcast_mcp.services.document_sync.registry_bleed import BLEED_COMMAND_SPECS
from podcast_mcp.services.document_sync.registry_comments import COMMENT_COMMAND_SPECS
from podcast_mcp.services.document_sync.registry_deliver import DELIVER_COMMAND_SPECS
from podcast_mcp.services.document_sync.registry_held_tools import HELD_TOOL_COMMAND_SPECS
from podcast_mcp.services.document_sync.registry_history import HISTORY_COMMAND_SPECS
from podcast_mcp.services.document_sync.registry_proposals import PROPOSAL_COMMAND_SPECS
from podcast_mcp.services.document_sync.registry_room_tone import ROOM_TONE_COMMAND_SPECS
from podcast_mcp.services.document_sync.registry_settings import SETTINGS_COMMAND_SPECS
from podcast_mcp.services.document_sync.registry_social_clips import SOCIAL_CLIP_COMMAND_SPECS
from podcast_mcp.services.document_sync.registry_video import VIDEO_COMMAND_SPECS
from podcast_mcp.util.coded_error import CodedValueError

COMMANDS: Mapping[str, CommandSpec] = MappingProxyType(
    {
        **COMMENT_COMMAND_SPECS,
        **HISTORY_COMMAND_SPECS,
        **PROPOSAL_COMMAND_SPECS,
        **BLEED_COMMAND_SPECS,
        **SETTINGS_COMMAND_SPECS,
        "ExtractRoomToneBed": ROOM_TONE_COMMAND_SPECS["ExtractRoomToneBed"],
        "ClearExtractedRoomToneBed": ROOM_TONE_COMMAND_SPECS["ClearExtractedRoomToneBed"],
        "ReplaceRoomToneBed": ROOM_TONE_COMMAND_SPECS["ReplaceRoomToneBed"],
        "KeepRoomToneBed": ROOM_TONE_COMMAND_SPECS["KeepRoomToneBed"],
        "ApproveEdits": CommandSpec(
            payload=payloads_pending_edits.ApproveEditsPayload,
            handler=edits.approve_edits,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named(GENERIC_MCP),
            cli=named("podcast edit approve"),
            agent=HOST_DECIDES,
            agent_off=OWN_PLAIN_ITEM,
        ),
        "RejectEdits": CommandSpec(
            payload=payloads_pending_edits.RejectEditsPayload,
            handler=edits.reject_edits,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("reject_edits_tool"),
            cli=named("podcast edit reject"),
            agent=OWN_PROPOSAL,
        ),
        "ApplySuggestedActions": CommandSpec(
            payload=payloads_pending_edits.ApplySuggestedActionsPayload,
            handler=edits.apply_suggested_actions,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named(GENERIC_MCP),
            cli=named("podcast edit apply-suggested"),
            agent=HOST_DECIDES,
        ),
        "UpdatePendingEdit": CommandSpec(
            payload=payloads_pending_edits.UpdatePendingEditPayload,
            handler=edits.update_pending_edit,
            guest=ReviewRole.COMMENTER,
            gui=GUI_SENT,
            mcp=named("update_pending_edit_tool", GENERIC_MCP),
            cli=named(GENERIC_CLI),
            agent=HOLD,
            agent_off=OWN_PENDING_ITEM,
            commenter_own_only=True,
        ),
        "RestoreAppliedEdit": CommandSpec(
            payload=payloads_pending_edits.RestoreAppliedEditPayload,
            handler=edits.restore_applied_edit,
            preview=edits.preview_restore_applied_edit,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("revert_applied_edit_tool"),
            cli=named("podcast edit restore-edit"),
            agent=HOLD,
            agent_off=OWN_APPLIED_EDIT,
        ),
        "RestoreClipBleed": CommandSpec(
            payload=p.RestoreClipBleedPayload,
            handler=edits.restore_clip_bleed,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("restore_clip_bleed_tool"),
            cli=named("podcast edit restore-clip-bleed"),
            agent=HOLD,
            agent_off=OWN_CLIP_BLEED,
            describe=command_summary.describe_restore_clip_bleed,
        ),
        "SetClipFade": CommandSpec(
            payload=payloads_clips.SetClipFadePayload,
            handler=edits.set_clip_fade,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("set_clip_fade_tool"),
            cli=named("podcast edit set-clip-fade"),
            agent=HOLD,
        ),
        "SetClipsFade": CommandSpec(
            payload=payloads_clips.SetClipsFadePayload,
            handler=edits.set_clips_fade,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("set_clips_fade_tool"),
            cli=named(GENERIC_CLI),
            agent=HOLD,
        ),
        "SetClipGain": CommandSpec(
            payload=payloads_clips.SetClipGainPayload,
            handler=edits.set_clip_gain,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("set_clip_gain_tool"),
            cli=named(GENERIC_CLI),
            agent=HOLD,
        ),
        "SetClipsGain": CommandSpec(
            payload=payloads_clips.SetClipsGainPayload,
            handler=edits.set_clips_gain,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("set_clips_gain_tool"),
            cli=named(GENERIC_CLI),
            agent=HOLD,
        ),
        "SetJoinFadeLimit": CommandSpec(
            payload=payloads_clips.SetJoinFadeLimitPayload,
            handler=edits.set_join_fade_limit,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("set_join_fade_limit_tool"),
            cli=named("podcast episode set-join-fade-limit"),
            agent=HOLD,
        ),
        "TrimClipEdge": CommandSpec(
            payload=payloads_clips.TrimClipEdgePayload,
            handler=edits.trim_clip_edge,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("trim_clip_edge_tool"),
            cli=named("podcast edit trim-clip"),
            agent=HOLD,
        ),
        "RollClipJoin": CommandSpec(
            payload=payloads_clips.RollClipJoinPayload,
            handler=edits.roll_clip_join,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("roll_clip_join_tool"),
            cli=named("podcast edit roll-join"),
            agent=HOLD,
        ),
        "SetJoinMode": CommandSpec(
            payload=payloads_clips.SetJoinModePayload,
            handler=edits.set_join_mode,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("set_join_mode_tool"),
            cli=named(GENERIC_CLI),
            agent=HOLD,
        ),
        "SetClipJoin": CommandSpec(
            payload=payloads_clips.SetClipJoinPayload,
            handler=edits.set_clip_join,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("set_clip_join_tool"),
            cli=named("podcast edit set-clip-join"),
            agent=HOLD,
        ),
        "ApplyFadeRecommendations": CommandSpec(
            payload=payloads_clips.ApplyFadeRecommendationsPayload,
            handler=edits.apply_fade_recommendations,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named(GENERIC_MCP),
            cli=named(GENERIC_CLI),
            agent=HOLD,
        ),
        "ApplyFadeRecommendationList": CommandSpec(
            payload=payloads_clips.ApplyFadeRecommendationListPayload,
            handler=edits.apply_fade_recommendation_list,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("apply_fade_recommendations_tool"),
            cli=named(GENERIC_CLI),
            agent=HOLD,
        ),
        "SetEffectBypass": CommandSpec(
            payload=payloads_tracks.SetEffectBypassPayload,
            handler=edits.set_effect_bypass,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("set_effect_bypass_tool"),
            cli=named(GENERIC_CLI),
            agent=HOLD,
            describe=command_summary.describe_set_effect_bypass,
        ),
        "AddEffect": CommandSpec(
            payload=payloads_tracks.AddEffectPayload,
            handler=edits.add_effect,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("add_effect_tool"),
            cli=named(GENERIC_CLI),
            agent=HOLD,
        ),
        "ReconcileTranscript": CommandSpec(
            payload=p.ReconcileTranscriptPayload,
            handler=edits.reconcile_transcript,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("reconcile_transcript_tool"),
            cli=named("podcast edit reconcile-transcript"),
            agent=HOLD,
        ),
        "SuppressBleed": CommandSpec(
            payload=payloads_transcript.SuppressBleedPayload,
            handler=edits.suppress_bleed,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("apply_bleed_suppression_tool"),
            cli=named("podcast edit suppress-bleed"),
            agent=HOLD,
        ),
        "SuppressLowAudibility": CommandSpec(
            payload=payloads_transcript.SuppressLowAudibilityPayload,
            handler=edits.suppress_low_audibility,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("apply_low_audibility_suppression_tool"),
            cli=named("podcast edit suppress-low-audibility"),
            agent=HOLD,
        ),
        "RemoveEffect": CommandSpec(
            payload=payloads_tracks.RemoveEffectPayload,
            handler=edits.remove_effect,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("remove_effect_tool"),
            cli=named(GENERIC_CLI),
            agent=HOLD,
            describe=command_summary.describe_remove_effect,
        ),
        "ReplaceTranscriptMatches": CommandSpec(
            payload=payloads_transcript.ReplaceTranscriptMatchesPayload,
            handler=transcript.replace_transcript_matches,
            guest=ReviewRole.EDITOR,
            family="transcript",
            gui=GUI_SENT,
            mcp=named("find_replace_transcript_tool"),
            cli=named("podcast transcript find-replace"),
            agent=HOLD,
        ),
        "CorrectTranscriptWord": CommandSpec(
            payload=payloads_transcript.CorrectTranscriptWordPayload,
            handler=transcript.correct_transcript_word,
            guest=ReviewRole.EDITOR,
            family="transcript",
            gui=GUI_SENT,
            mcp=named("correct_transcript_tool"),
            cli=named("podcast transcript correct"),
            agent=HOLD,
        ),
        "ApplyTranscriptCleanup": CommandSpec(
            payload=payloads_transcript.ApplyTranscriptCleanupPayload,
            handler=transcript.apply_transcript_cleanup,
            guest=ReviewRole.EDITOR,
            family="transcript",
            gui=NO_GUI_SENDER,
            mcp=named("apply_transcript_cleanup_tool"),
            cli=named("podcast transcript cleanup-batch"),
            agent=HOLD,
        ),
        "PrecorrectTranscript": CommandSpec(
            payload=payloads_transcript.PrecorrectTranscriptPayload,
            handler=transcript.precorrect_transcript,
            host_only_reason="uses the host's transcript context and correction reports",
            family="transcript",
            gui=NO_GUI_SENDER,
            mcp=named("precorrect_transcript_tool"),
            cli=named("podcast transcript precorrect --apply"),
            generic_refusal="Use precorrect_transcript_tool or podcast transcript precorrect --apply to receive the detailed report.",
            agent=HOLD,
        ),
        "ApplyWordList": CommandSpec(
            payload=ApplyWordListPayload,
            handler=transcript.apply_word_list,
            preview=transcript.preview_apply_word_list,
            host_only_reason="uses the host's word list",
            family="transcript",
            gui=GUI_SENT,
            mcp=named("apply_glossary_entries_tool"),
            cli=named("podcast transcript glossary apply"),
            describe=command_summary.describe_apply_word_list,
            agent=HOLD,
        ),
        "VerifyTranscript": CommandSpec(
            payload=payloads_transcript.VerifyTranscriptPayload,
            handler=transcript.verify_transcript,
            guest=ReviewRole.EDITOR,
            family="transcript",
            gui=NO_GUI_SENDER,
            mcp=named("verify_transcript_tool"),
            cli=named(GENERIC_CLI),
            agent=HOLD,
        ),
        "CorrectTranscriptPhrase": CommandSpec(
            payload=payloads_transcript.CorrectTranscriptPhrasePayload,
            handler=transcript.correct_transcript_phrase,
            guest=ReviewRole.EDITOR,
            family="transcript",
            gui=GUI_SENT,
            mcp=named("correct_transcript_phrase_tool"),
            cli=named("podcast transcript correct-phrase"),
            agent=HOLD,
        ),
        "SetTranscriptWordSuppressed": CommandSpec(
            payload=payloads_transcript.SetTranscriptWordSuppressedPayload,
            handler=transcript.set_transcript_word_suppressed,
            guest=ReviewRole.EDITOR,
            family="transcript",
            gui=GUI_SENT,
            mcp=named("set_word_suppressed_tool"),
            cli=named("podcast transcript suppress-word"),
            agent=HOLD,
        ),
        "SetTranscriptWordAutomatic": CommandSpec(
            payload=payloads_transcript.SetTranscriptWordAutomaticPayload,
            handler=transcript.set_transcript_word_automatic,
            guest=ReviewRole.EDITOR,
            family="transcript",
            gui=GUI_SENT,
            mcp=named("set_word_automatic_tool"),
            cli=named("podcast transcript suppress-word --automatic"),
            agent=HOLD,
        ),
        "SetTranscriptWordsIgnored": CommandSpec(
            payload=payloads_transcript.SetTranscriptWordsIgnoredPayload,
            handler=transcript.set_transcript_words_ignored,
            guest=ReviewRole.EDITOR,
            family="transcript",
            gui=GUI_SENT,
            mcp=named("set_words_ignored_tool"),
            cli=named(GENERIC_CLI),
            agent=HOLD,
        ),
        "SetTranscriptWordTiming": CommandSpec(
            payload=payloads_transcript.SetTranscriptWordTimingPayload,
            handler=transcript.set_transcript_word_timing,
            guest=ReviewRole.EDITOR,
            family="transcript",
            gui=GUI_SENT,
            mcp=named("set_word_timing_tool"),
            cli=named("podcast transcript set-word-timing"),
            agent=HOLD,
        ),
        "LabelSpeakerWindow": CommandSpec(
            payload=payloads_transcript.LabelSpeakerWindowPayload,
            handler=speaker.label_speaker_window,
            reads_originals=True,
            host_only_reason="runs the speaker model on the host while it holds the project lock",
            family="transcript",
            gui=NO_GUI_SENDER,
            mcp=named("speaker_label_tool"),
            cli=named("podcast speaker label"),
            agent=HOLD,
        ),
        "AddChapter": CommandSpec(
            payload=p.AddChapterPayload,
            handler=markers.add_chapter,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("add_chapter_tool"),
            cli=named("podcast edit add-chapter"),
            agent=HOLD,
            describe=command_summary.describe_add_chapter,
        ),
        "ProposeChapter": CommandSpec(
            payload=p.ProposeChapterPayload,
            handler=markers.handle_propose_chapter,
            guest=ReviewRole.COMMENTER,
            editor_applies=False,
            gui=NO_GUI_SENDER,
            mcp=named("add_chapter_tool"),
            cli=named("podcast edit add-chapter", GENERIC_CLI),
            agent=ALREADY_A_PROPOSAL,
        ),
        "UpdateChapter": CommandSpec(
            payload=p.UpdateChapterPayload,
            handler=markers.update_chapter,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("update_chapter_tool", GENERIC_MCP),
            cli=named("podcast edit update-chapter", GENERIC_CLI),
            agent=HOLD,
        ),
        "DeleteChapter": CommandSpec(
            payload=p.DeleteChapterPayload,
            handler=markers.delete_chapter,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("remove_chapter_tool", GENERIC_MCP),
            cli=named("podcast edit remove-chapter", GENERIC_CLI),
            agent=HOLD,
        ),
        **DELIVER_COMMAND_SPECS,
        **SOCIAL_CLIP_COMMAND_SPECS,
        **VIDEO_COMMAND_SPECS,
        **HELD_TOOL_COMMAND_SPECS,
        "SetEnvelope": CommandSpec(
            payload=payloads_tracks.SetEnvelopePayload,
            handler=markers.set_envelope,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("set_envelope"),
            cli=named("podcast edit list-envelope", GENERIC_CLI),
            agent=HOLD,
        ),
        "ProposeEnvelope": CommandSpec(
            payload=p.ProposeEnvelopePayload,
            handler=markers.handle_propose_envelope,
            guest=ReviewRole.COMMENTER,
            editor_applies=False,
            gui=NO_GUI_SENDER,
            mcp=named("set_envelope"),
            cli=named(GENERIC_CLI),
            agent=ALREADY_A_PROPOSAL,
        ),
        "ApplyDucking": CommandSpec(
            payload=payloads_tracks.ApplyDuckingPayload,
            handler=markers.apply_ducking,
            preview=markers.preview_apply_ducking,
            host_only_reason="writes volume envelopes on several tracks at once",
            gui=GUI_SENT,
            mcp=named("apply_ducking_tool"),
            cli=named("podcast edit duck", GENERIC_CLI),
            agent=HOLD,
        ),
        "ProposeDucking": CommandSpec(
            payload=p.ProposeDuckingPayload,
            handler=markers.handle_propose_ducking,
            guest=ReviewRole.COMMENTER,
            editor_applies=False,
            gui=NO_GUI_SENDER,
            mcp=named("apply_ducking_tool"),
            cli=named("podcast edit duck", GENERIC_CLI),
            agent=ALREADY_A_PROPOSAL,
        ),
        "EditSelectedRange": CommandSpec(
            payload=payloads_pending_edits.EditSelectedRangePayload,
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
            agent=Propose("range"),
            agent_off=Propose("range"),
        ),
        "SuggestPendingEdit": CommandSpec(
            payload=payloads_pending_edits.SuggestPendingEditPayload,
            handler=markers.suggest_pending_edit,
            guest=ReviewRole.COMMENTER,
            editor_applies=False,
            gui=NO_GUI_SENDER,
            mcp=named(GENERIC_MCP),
            cli=named(GENERIC_CLI),
            agent=ALREADY_A_PROPOSAL,
        ),
        "StageTimeRangeCut": CommandSpec(
            payload=payloads_pending_edits.StageTimeRangeCutPayload,
            handler=edits.stage_time_range_cut,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("cut_time_range_tool"),
            cli=named("podcast edit cut-range"),
            agent=Propose("review_required"),
        ),
        "StageTextMatchCut": CommandSpec(
            payload=payloads_pending_edits.StageTextMatchCutPayload,
            handler=edits.stage_text_match_cut,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("cut_text_match_tool"),
            cli=named("podcast edit cut-text"),
            agent=Propose("review_required"),
        ),
        "StageUtteranceCut": CommandSpec(
            payload=payloads_pending_edits.StageUtteranceCutPayload,
            handler=edits.stage_utterance_cut,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("cut_utterance_tool"),
            cli=named("podcast edit cut-utterance"),
            agent=Propose("review_required"),
        ),
        "StageWordsCut": CommandSpec(
            payload=payloads_pending_edits.StageWordsCutPayload,
            handler=edits.stage_words_cut,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("cut_words_tool"),
            cli=named(GENERIC_CLI),
            agent=Propose("review_required"),
        ),
        "SplitAtTime": CommandSpec(
            payload=payloads_timeline.SplitAtTimePayload,
            handler=edits.split_at_time,
            guest=ReviewRole.COMMENTER,
            family="structural",
            gui=GUI_SENT,
            mcp=named("split_clip_tool"),
            cli=named(GENERIC_CLI),
            agent=Propose("structural"),
            describe=command_summary.describe_split_at_time,
        ),
        "DeleteClip": CommandSpec(
            payload=payloads_timeline.DeleteClipPayload,
            handler=edits.delete_clip,
            guest=ReviewRole.COMMENTER,
            family="structural",
            gui=GUI_SENT,
            mcp=named("delete_clips_tool"),
            cli=named("podcast edit delete-clips"),
            agent=Propose("structural"),
        ),
        "DuplicateSegment": CommandSpec(
            payload=payloads_timeline.DuplicateSegmentPayload,
            handler=edits.duplicate_segment,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("duplicate_segment_tool"),
            cli=named(GENERIC_CLI),
            agent=HOLD,
        ),
        "MoveSegment": CommandSpec(
            payload=payloads_timeline.MoveSegmentPayload,
            handler=edits.move_segment,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("move_segment_tool"),
            cli=named("podcast edit move"),
            agent=HOLD,
        ),
        "InsertGap": CommandSpec(
            payload=payloads_timeline.InsertGapPayload,
            handler=edits.insert_gap,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("insert_gap_tool"),
            cli=named("podcast edit insert-gap"),
            agent=HOLD,
        ),
        "InsertSegment": CommandSpec(
            payload=payloads_timeline.InsertSegmentPayload,
            handler=edits.insert_segment,
            generic_refusal=(
                "it pins the segment version and has a dry-run preview that journals nothing; "
                "use segment_insert_tool or podcast segment insert"
            ),
            host_only_reason="reads the host's own segment library, which a share link never reaches",
            gui=GUI_SENT,
            mcp=named("segment_insert_tool"),
            cli=named("podcast segment insert"),
            agent=HOLD,
        ),
        "UpdateSegment": CommandSpec(
            payload=payloads_timeline.UpdateSegmentPayload,
            handler=edits.update_segment,
            generic_refusal="preview with segment_update_tool or podcast segment update, then pass its exact revision token",
            host_only_reason="reads the host's own segment library, like InsertSegment",
            gui=GUI_SENT,
            mcp=named("segment_update_tool"),
            cli=named("podcast segment update"),
            agent=HOLD,
        ),
        "FillRoomTone": CommandSpec(
            payload=payloads_timeline.FillRoomTonePayload,
            handler=edits.fill_room_tone,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("fill_with_room_tone_tool"),
            cli=named(GENERIC_CLI),
            agent=HOLD,
        ),
        "ApplyAutoEdits": CommandSpec(
            payload=payloads_timeline.ApplyAutoEditsPayload,
            handler=edits.apply_auto_edits,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("apply_edits"),
            cli=named("podcast apply-edits"),
            agent=HOLD,
        ),
        "ProposeTighten": CommandSpec(
            payload=payloads_timeline.ProposeTightenPayload,
            handler=edits.propose_tighten,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("propose_edits"),
            cli=named("podcast propose-edits"),
            agent=HoldIf(
                "replaces_tighten",
                "rerunning drops pending tighten hits and regenerated auto-cuts; "
                "allowed when replacing nothing",
            ),
        ),
        "ApplyEditPlan": CommandSpec(
            payload=payloads_timeline.ApplyEditPlanPayload,
            handler=edits.apply_edit_plan,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("apply_edit_plan_tool"),
            cli=named(GENERIC_CLI),
            agent=Propose("review_required"),
        ),
        "ShortenWordGaps": CommandSpec(
            payload=payloads_timeline.ShortenWordGapsPayload,
            handler=edits.shorten_word_gaps,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("shorten_gaps_tool"),
            cli=named("podcast edit shorten-gaps"),
            agent=HOLD,
        ),
        "StripSilence": CommandSpec(
            payload=payloads_timeline.StripSilencePayload,
            handler=edits.strip_silence,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("strip_silence_tool"),
            cli=named("podcast edit strip-silence"),
            agent=HOLD,
        ),
        "FadeJoins": CommandSpec(
            payload=payloads_timeline.FadeJoinsPayload,
            handler=edits.fade_joins,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("fade_joins_tool"),
            cli=named("podcast edit fade-joins"),
            agent=HOLD,
        ),
        "CrossfadeJoins": CommandSpec(
            payload=payloads_timeline.CrossfadeJoinsPayload,
            handler=edits.crossfade_joins,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("crossfade_joins_tool"),
            cli=named("podcast edit crossfade-joins"),
            agent=HOLD,
        ),
        "MoveByText": CommandSpec(
            payload=p.MoveByTextPayload,
            handler=edits.move_by_text,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("move_by_text_tool"),
            cli=named("podcast edit move"),
            agent=HOLD,
        ),
        "MoveClips": CommandSpec(
            payload=payloads_timeline.MoveClipsPayload,
            handler=edits.move_clips,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("move_clips_tool"),
            cli=named("podcast edit move-clips"),
            agent=HOLD,
        ),
        "PasteSegment": CommandSpec(
            payload=payloads_timeline.PasteSegmentPayload,
            handler=edits.paste_segment,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("paste_segment_tool"),
            cli=named("podcast edit paste-segment"),
            agent=HOLD,
        ),
        "CutRange": CommandSpec(
            payload=payloads_timeline.CutRangePayload,
            handler=edits.cut_range,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("ripple_delete_tool"),
            cli=named("podcast edit ripple-delete"),
            agent=HOLD,
        ),
        "RippleDeleteText": CommandSpec(
            payload=p.RippleDeleteTextPayload,
            handler=edits.ripple_delete_text,
            guest=ReviewRole.EDITOR,
            gui=NO_GUI_SENDER,
            mcp=named("ripple_delete_text_tool"),
            cli=named("podcast edit ripple-delete"),
            agent=HOLD,
        ),
        "RenameProject": CommandSpec(
            payload=payloads_session.RenameProjectPayload,
            handler=episode.rename_project,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named(GENERIC_MCP),
            cli=named(GENERIC_CLI),
            agent=HOLD,
            describe=command_summary.describe_rename_project,
        ),
        "SetRecordSessionName": CommandSpec(
            payload=payloads_session.SetRecordSessionNamePayload,
            handler=episode.set_record_session_name,
            host_only_reason="naming a record session edits who the host recorded with",
            gui=GUI_SENT,
            mcp=named(GENERIC_MCP),
            cli=named(GENERIC_CLI),
            agent=HOLD,
        ),
        "AcceptSessionSuggestion": CommandSpec(
            payload=payloads_session.AcceptSessionSuggestionPayload,
            handler=session_suggestion.accept_session_suggestion,
            host_only_reason="placing a staged recording is the host's call",
            gui=GUI_SENT,
            mcp=named("accept_session_suggestion_tool"),
            cli=named("podcast review accept-session-suggestion"),
            agent=HOST_DECIDES,
        ),
        "SkipSessionSuggestion": CommandSpec(
            payload=payloads_session.SkipSessionSuggestionPayload,
            handler=session_suggestion.skip_session_suggestion,
            host_only_reason="discarding a staged recording is the host's call",
            gui=GUI_SENT,
            mcp=named("skip_session_suggestion_tool"),
            cli=named("podcast review skip-session-suggestion"),
            agent=HOST_DECIDES,
        ),
        "SelectSessionTake": CommandSpec(
            payload=payloads_session.SelectSessionTakePayload,
            handler=session_suggestion.select_session_take,
            host_only_reason="choosing a staged recording's take is the host's call",
            gui=GUI_SENT,
            mcp=named("select_session_take_tool"),
            cli=named("podcast review select-session-take"),
            agent=HOLD,
        ),
        "AddTrack": CommandSpec(
            payload=payloads_tracks.AddTrackPayload,
            handler=episode.add_track,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("track_add_empty_tool", GENERIC_MCP),
            cli=named(GENERIC_CLI),
            agent=HOLD,
        ),
        "ImportMediaBatch": CommandSpec(
            payload=p.ImportMediaBatchPayload,
            handler=episode.import_media_batch,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named(GENERIC_MCP),
            cli=named(GENERIC_CLI),
            agent=HOLD,
        ),
        "SetTrackMedia": CommandSpec(
            payload=payloads_tracks.SetTrackMediaPayload,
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
            agent=HOLD,
        ),
        "SetTrackMeta": CommandSpec(
            payload=payloads_tracks.SetTrackMetaPayload,
            handler=episode.set_track_meta,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("track_set_meta_tool", GENERIC_MCP),
            cli=named(GENERIC_CLI),
            agent=HOLD,
        ),
        "SetTrackFader": CommandSpec(
            payload=payloads_tracks.SetTrackFaderPayload,
            handler=episode.set_track_volume,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("track_set_volume_tool"),
            cli=named("podcast episode set-track-volume"),
            agent=HOLD,
        ),
        "SetTrackMute": CommandSpec(
            payload=payloads_tracks.SetTrackMutePayload,
            handler=episode.set_track_mute,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("track_set_mute_tool"),
            cli=named("podcast episode set-track-mute"),
            agent=HOLD,
        ),
        "RemoveTrack": CommandSpec(
            payload=payloads_tracks.RemoveTrackPayload,
            handler=episode.remove_track,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("track_remove_tool", GENERIC_MCP),
            cli=named(GENERIC_CLI),
            agent=HOLD,
        ),
        "ReorderTrack": CommandSpec(
            payload=payloads_tracks.ReorderTrackPayload,
            handler=episode.reorder_track,
            guest=ReviewRole.EDITOR,
            gui=GUI_SENT,
            mcp=named("track_reorder_tool"),
            cli=named("podcast episode reorder-track"),
            agent=HOLD,
        ),
    }
)


def _check_complete() -> None:
    check_registry_complete(COMMANDS, p.PAYLOAD_MODELS, set(get_args(DocumentCommandType)))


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
    if payload.get("times_head_id") is not None:
        payload = with_read_times_now(Past(ws.history(), ws.project), command_type, payload)
    return spec.handler(ws, payload)


def edit_surface_commands() -> Mapping[str, Mapping[str, Any]]:
    return project_edit_surface_commands(COMMANDS)
