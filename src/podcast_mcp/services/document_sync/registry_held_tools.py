from __future__ import annotations

from podcast_mcp.services.document_sync import payloads_held_tools as p
from podcast_mcp.services.document_sync.command_spec import (
    HOLD,
    NO_GUI_SENDER,
    NO_HISTORY_AT_OFF,
    CommandSpec,
    named,
)
from podcast_mcp.services.document_sync.command_summary import (
    describe_add_glossary_entry,
    describe_remove_glossary_entry,
    describe_set_expected_speaker_count,
    describe_set_transcript_vocabulary,
    describe_stamp_review_gate,
)
from podcast_mcp.services.document_sync.handlers import context_writes, gates

HELD_TOOL_COMMAND_SPECS: dict[str, CommandSpec] = {
    "StampReviewGate": CommandSpec(
        payload=p.StampReviewGatePayload,
        handler=gates.stamp_review_gate,
        host_only_reason="a review gate is the host's sign-off; an Editor link marks the transcript only through its own guest route",
        gui=NO_GUI_SENDER,
        mcp=named(
            "transcript_refine_done_tool",
            "transcript_refine_waive_tool",
            "align_done_tool",
            "align_waive_tool",
        ),
        cli=named(
            "podcast transcript refine-done",
            "podcast transcript refine-waive",
            "podcast align done",
            "podcast align waive",
        ),
        agent=HOLD,
        agent_off=NO_HISTORY_AT_OFF,
        describe=describe_stamp_review_gate,
    ),
    "SetTranscriptVocabulary": CommandSpec(
        payload=p.SetTranscriptVocabularyPayload,
        handler=context_writes.set_transcript_vocabulary,
        host_only_reason="the vocabulary steers transcription for the episode; a share link edits it only through its own guest route",
        gui=NO_GUI_SENDER,
        mcp=named("set_transcript_vocabulary_tool"),
        cli=named("podcast transcript context set"),
        agent=HOLD,
        agent_off=NO_HISTORY_AT_OFF,
        describe=describe_set_transcript_vocabulary,
    ),
    "AddGlossaryEntry": CommandSpec(
        payload=p.AddGlossaryEntryPayload,
        handler=context_writes.add_glossary_entry,
        host_only_reason="the word list rewrites later precorrect runs; a share link has no word list",
        gui=NO_GUI_SENDER,
        mcp=named("add_glossary_entry_tool"),
        cli=named("podcast transcript glossary add"),
        agent=HOLD,
        agent_off=NO_HISTORY_AT_OFF,
        describe=describe_add_glossary_entry,
    ),
    "RemoveGlossaryEntry": CommandSpec(
        payload=p.RemoveGlossaryEntryPayload,
        handler=context_writes.remove_glossary_entry,
        host_only_reason="the word list rewrites later precorrect runs; a share link has no word list",
        gui=NO_GUI_SENDER,
        mcp=named("remove_glossary_entry_tool"),
        cli=named("podcast transcript glossary remove"),
        agent=HOLD,
        agent_off=NO_HISTORY_AT_OFF,
        describe=describe_remove_glossary_entry,
    ),
    "SetExpectedSpeakerCount": CommandSpec(
        payload=p.SetExpectedSpeakerCountPayload,
        handler=context_writes.set_expected_speaker_count,
        host_only_reason="the speaker count steers speaker splits; a share link never sets it",
        gui=NO_GUI_SENDER,
        mcp=named("speaker_set_count_tool"),
        cli=named("podcast speaker set-speaker-count"),
        agent=HOLD,
        agent_off=NO_HISTORY_AT_OFF,
        describe=describe_set_expected_speaker_count,
    ),
}
