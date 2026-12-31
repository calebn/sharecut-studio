"""Short human-readable descriptions for remote guest MCP tools."""

from __future__ import annotations

TOOL_DESCRIPTIONS: dict[str, str] = {
    "guest_get_review_summary": "Review-mode project summary for this share (no host paths).",
    "guest_get_project": "Sanitized ShareCut Studio project view (requires view capability).",
    "guest_get_session_presence": (
        "Who is in the ShareCut Studio session: display names, cursor, selection, "
        "viewport, transport, follow relationships (requires view)."
    ),
    "guest_list_clips": "List timeline clips from the guest project view.",
    "guest_list_pending_edits": "List pending edit decisions.",
    "guest_list_applied_edits": "List applied edit provenance when present in the view.",
    "guest_search_transcript": (
        "Search the episode transcript by text query. Returns matches and total; when "
        "truncated is true, call again with offset set to next_offset."
    ),
    "guest_render_status": "Stem/premix freshness flags (paths stripped).",
    "guest_list_comments": "List timeline review comments.",
    "guest_audio_info": "Relative URLs to stream review/premix audio (not host speakers).",
    "guest_pending_preview": (
        "Listen-first Current/Suggested/A/B URLs for a pending session remove "
        "(requires play+view; not host speakers)."
    ),
    "guest_audition_context": (
        "Windowed hear context: per-track captions and waveform/spectrogram PNG URLs "
        "(requires play+view; not host speakers). Additive contract."
    ),
    "guest_add_comment": "Add a timeline comment (requires comment).",
    "guest_add_reply": "Reply to a comment (requires comment/reply).",
    "guest_set_action_done": "Toggle a comment action item (requires action).",
    "guest_submit_document_command": (
        "Submit a suggest/edit document command (ApproveEdits, SuggestPendingEdit, …)."
    ),
    "guest_render_preview": "Start a render job and return its ID immediately (requires edit).",
    "guest_render_preview_job": "Get status of a render job for this edit share's project.",
    "guest_upload_media": (
        "Chunked audio upload into host raw/ (requires edit). Same as POST …/daw/media/upload."
    ),
    "guest_pipeline_run": (
        "Start a pipeline run with the host's saved settings and return its job "
        "(requires edit; host opt-in PODCAST_GUEST_RENDER)."
    ),
    "guest_pipeline_status": "Pipeline jobs for this project: the running one and recent ones.",
    "guest_pipeline_job": "Status of one pipeline job of this project, by job_id.",
    "guest_pipeline_job_cancel": "Cancel one pipeline job of this project, by job_id.",
    "guest_export_start": (
        "Export mastered deliverables (mp3, flac, m4a) into the project's export folder "
        "(requires edit; host opt-in PODCAST_GUEST_RENDER)."
    ),
    "guest_export_status": "Export jobs for this project: the running one and recent ones.",
    "guest_export_job": "Status of one export job of this project, by job_id.",
    "guest_export_job_cancel": "Cancel one export job of this project, by job_id.",
    "guest_speaker_split": (
        "Split one track into a lane per speaker (requires edit; host opt-in "
        "PODCAST_GUEST_RENDER; the host must already have the speaker model)."
    ),
    "guest_speaker_status": "Speaker-split jobs for this project: the running one and recent ones.",
    "guest_speaker_job": "Status of one speaker-split job of this project, by job_id.",
    "guest_speaker_job_cancel": "Cancel one speaker-split job of this project, by job_id.",
    "guest_speaker_move_lane_span": (
        "Give a timeline range of one speaker-split lane to a sibling lane; what plays stays the "
        "same, and the range may hold cuts (requires edit)."
    ),
    "guest_transcript_vocabulary_get": (
        "The project's transcript vocabulary: terms, guest names and revision."
    ),
    "guest_transcript_vocabulary_put": (
        "Save the transcript vocabulary against the revision last read (requires edit)."
    ),
    "guest_transcript_refine_status": (
        "The transcript check (pending, done or waived); the host's notes are not shown."
    ),
    "guest_transcript_refine_done": (
        "Mark the transcript checked as this link; refused if it changed since the fingerprint (requires edit)."
    ),
    "guest_transcript_refine_waive": (
        "Waive the transcript check as this link, with a short reason (requires edit)."
    ),
    "guest_transcript_replacement_preview": (
        "Preview a find-and-replace on the transcript; writes nothing."
    ),
    "guest_transcript_word_timing_context": (
        "The audio context of one transcript word, checked against the word last seen."
    ),
    "guest_transcript_export": (
        "Write or preview transcript formats, including readable.txt, in the project's export folder; no file paths returned (requires edit)."
    ),
    "guest_edit_impact": (
        "Seconds cut and edits applied or pending, per track, with the segments behind them "
        "(requires edit; markdown=true for the host's report)."
    ),
    "guest_social_clips": (
        "The project's social clip candidates with score, title and review state "
        "(requires edit; filter by approved or review_required)."
    ),
    "guest_deliver_status": (
        "Deliver status rows (episode, chapters, feed), skip list, and Next "
        "(requires edit; omits listen links and clips)."
    ),
    "guest_get_review_approval": (
        "Episode approval status for this review link "
        "(none, approved, or changed_since_approved, with source-term changed_bands)."
    ),
    "guest_approve_review": (
        "Approve or re-approve the current episode cut (live link) or published "
        "version (pinned link) on this review link (requires Commenter or Editor role)."
    ),
    "guest_clear_review_approval": (
        "Withdraw this review link's episode approval (requires Commenter or Editor role)."
    ),
}
