from __future__ import annotations

from dataclasses import asdict
from typing import Literal

from mcp.server import MCPServer

from podcast_mcp.export.held_exports import transcript_request
from podcast_mcp.export.names import ExportFilesExistError
from podcast_mcp.mcp.args import JsonObject, JsonObjectList
from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.mcp.tools.pipeline import hold_run
from podcast_mcp.models.actor import agent_is_held, must_ask
from podcast_mcp.models.irreversible import Effect
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import export_slot
from podcast_mcp.services.document import AnalysisService, TranscriptPart, TranscriptService
from podcast_mcp.services.document_sync import (
    host_command_result,
    submit_gate_stamp,
    submit_glossary_add,
    submit_glossary_remove,
    submit_host_command_result,
    submit_host_document_command,
    submit_vocabulary,
    validate_payload,
)
from podcast_mcp.services.media import (
    GlossaryLearnService,
    TranscriptPrecorrectService,
    TranscriptRefineService,
)
from podcast_mcp.services.pipeline import (
    plan_track_transcribe,
    run_defaults_for,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import resolve_progress


def transcribe_track(project_path: str, track_id: str | None = None) -> str:
    """Transcribe one track, or all dialogue tracks when track_id is omitted, into word-level timestamps.

    Runs even when a transcript exists, but reuses the ASR disk cache when the audio,
    model and prompt are unchanged (the pipeline's force_transcribe skips that cache).
    Replaces only those transcripts (others and extra-source transcripts are kept) and
    warns when it replaces a hand-edited one; the pipeline's transcribe_tracks step
    reuses existing transcripts instead.
    While the host's ``agent_review`` is ``required``, an assistant's call runs nothing: it is
    held, the reply is ``pending_host_approval``, and approval in Studio runs the transcribe step
    for those tracks as a background job; stop and wait, then read ``run`` from
    ``pipeline_get_config_tool`` (see ``pipeline_run``). One that would replace a hand-edited
    transcript is refused (``actor_not_permitted``), at the call or, when its original was
    freed, at approval.
    """
    ws = ProjectWorkspace.open(project_path)
    if agent_is_held(ws.project):
        return hold_run(ws, plan_track_transcribe(ws.project, run_defaults_for(ws.path), track_id))
    return to_json(TranscriptService(ws).transcribe(track_id))


def get_transcript(
    project_path: str,
    combined: bool = False,
    format: str = "timestamps",
    track_id: str | None = None,
    start_sec: float | None = None,
    end_sec: float | None = None,
    max_chars: int = 40_000,
) -> str:
    """Read the transcript, or part of it, a piece at a time.

    format: ``timestamps`` (default) is one line per turn in playing order: its index, when the
    episode plays it, the time in its own recording where that differs, speaker, track and text.
    ``text`` is ``speaker: text`` alone. ``json`` has each track's words, or with combined=true
    the turns, with their index and recording times; a field that is left out has its default.
    track_id, start_sec and end_sec pick a part: episode seconds for timestamps and text,
    recording seconds for json. A turn or word under way at start_sec is included.
    An answer stops near max_chars. If more follows, the last line (in json, ``truncated``)
    says so with ``next_start_sec`` and the total: call again with that as start_sec until it
    is gone. Turns that the episode no longer plays come last. Other formats are refused
    (``invalid_format``).
    """
    ws = ProjectWorkspace.open(project_path)
    part = TranscriptPart(track_id, start_sec, end_sec, max_chars)
    return TranscriptService(ws).read(part, format=format, combined=combined)


def export_transcript(
    project_path: str,
    formats: list[str] | None = None,
    dry_run: bool = False,
    with_text: bool = False,
) -> str:
    """Write the edited episode's transcript next to the audio; return JSON.

    formats: any of "txt", "md", "readable.txt", "srt", "vtt" (default ["md", "srt"]). Files go to the
    project's export folder under the episode name, all written together or none, and
    reflect the edited timeline (cut material omitted). dry_run writes nothing and returns
    the preview only; with_text adds the full reading text. Result keys: language, turns,
    duration_sec, preview, cue_sample, files (format, path, name, bytes, language, written,
    current), text. Errors: export_busy (another export is running), transcript_empty,
    transcript_missing (transcribe first).
    For an assistant at either ``agent_review`` setting, a write that would replace a file waits
    whole (``pending_host_approval``, no text): stop, do not retry. New formats: ask separately.
    """
    ws = ProjectWorkspace.open(project_path)
    wanted = formats if formats is not None else ["md", "srt"]
    try:
        with export_slot(guest=False, active=not dry_run):
            return to_json(
                TranscriptService(ws).export(
                    wanted,
                    dry_run=dry_run,
                    with_text=with_text,
                    replaceable=() if must_ask(Effect.REPLACE_FILE) else None,
                )
            )
    except ExportFilesExistError:
        request = transcript_request(ws.project, wanted)
    return to_json(
        submit_host_command_result(project_path, "ExportTranscript", request, client_id="mcp:host")
    )


def list_exported_transcripts(project_path: str) -> str:
    """List transcript files already exported next to the audio as JSON.

    Each entry: format, path, name, mime, language, bytes, modified (UTC), current (false
    when the transcript was edited since the file was written). Read-only.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json([asdict(f) for f in TranscriptService(ws).exported()])


def get_transcript_vocabulary_tool(project_path: str) -> str:
    """Read project terms, guest names, revision, and re-transcription status."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(TranscriptPrecorrectService(ws).get_vocabulary())


def set_transcript_vocabulary_tool(
    project_path: str,
    terms: list[str],
    guest_names: list[str],
    base_revision: str | None,
) -> str:
    """Replace vocabulary using the revision returned by get_transcript_vocabulary_tool.

    Pass null only when that read returned a null revision. A stale revision rejects
    the write; the existing show title and other transcript context stay unchanged.
    This changes future transcription prompts, not existing transcript words. It is one History
    step. While agent review is `required` (the default) an agent's call is held for the host
    (the reply is pending_host_approval and nothing is saved until the host approves; stop and
    wait, do not retry); read the vocabulary again after approval. At `off` it applies at once.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(
        submit_vocabulary(ws, terms=terms, guest_names=guest_names, base_revision=base_revision)
    )


def suggest_glossary_entry_tool(project_path: str, heard: str, corrected: str) -> str:
    """Check whether a fixed word is worth keeping in the episode word list; changes nothing.

    heard is the text as transcribed, corrected is the fix. Result: suggest, reason (why
    not), already, entry (id, match, replace), occurrences (more hits still in this
    episode) and scope. Call it after a name fix, then ask the person before
    add_glossary_entry_tool.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(GlossaryLearnService(ws).suggest(heard, corrected))


def add_glossary_entry_tool(project_path: str, heard: str, corrected: str) -> str:
    """Add a fixed word to the episode word list; changes future precorrect runs, not existing words.

    To fix the words already in the transcript, call apply_glossary_entries_tool afterwards.

    Ask the person before calling. Re-checks the pair under the project lock. already is
    true when the rule exists (nothing written). Errors: glossary_not_learnable,
    glossary_conflict, glossary_full, project_busy. One History step, which Undo takes back.

    While agent review is `required` (the default) an agent's call is held for the host: the
    reply is pending_host_approval with no entry, so stop and wait, do not retry, then call
    list_glossary_entries_tool after the host approves to read the entry id. At `off` it
    applies at once.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(submit_glossary_add(ws, heard, corrected))


def apply_glossary_entries_tool(
    project_path: str,
    dry_run: bool = True,
    expected_plan_token: str | None = None,
) -> str:
    """Apply the episode word list to the words already in the transcript (dry_run previews).

    dry_run defaults to true: nothing is written and the reply carries changed (places; a
    phrase is one), transcripts (track_id, source_id, name, changed), held_back (hits left
    alone because a person or agent wrote it), held_back_unknown (of those, saved by an older
    version, which cannot tell) and plan_token. Ask the person, then call
    with dry_run=false and that plan_token as expected_plan_token; a changed transcript or
    word list refuses with word_list_plan_stale. Applies learned entries only (hand rules
    run in precorrect), skips suppressed and ignored words and words of a record-room
    recording that no clip plays, and is one undoable History
    entry (apply_word_list); nothing is recorded when there is nothing to change. A finished
    transcript refine needs a new pass (refine_stale is true also if it already did). A
    suppressed bleed copy of a changed word on another mic gets the same spelling so the pair
    stays matched (bleed_copies); it is not counted in changed. By default (agent review
    `required`) an agent's dry_run=false is held for the host to approve: the reply has status
    pending_host_approval and proposal_ids, not changed; at `off` it applies at once; the
    preview is never held. Errors: job_running while a run or export is going,
    word_list_plan_stale, project_busy.
    """
    payload: dict[str, object] = {"dry_run": dry_run}
    if expected_plan_token is not None:
        payload["expected_plan_token"] = expected_plan_token
    return to_json(submit_host_command_result(project_path, "ApplyWordList", payload))


def remove_glossary_entry_tool(project_path: str, entry_id: str) -> str:
    """Remove a learned word-list entry by the id the list returned; removed=false when gone.

    One History step, which Undo takes back. While agent review is `required` (the default) an
    agent's call is held for the host (pending_host_approval; the entry stays until the host
    approves; stop and wait, do not retry); at `off` it applies at once.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(submit_glossary_remove(ws, entry_id))


def list_glossary_entries_tool(project_path: str) -> str:
    """List the learned word-list entries of this episode (active=false when a hand rule overrides one), with scope and the entry limit."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(GlossaryLearnService(ws).list())


def precorrect_transcript_tool(
    project_path: str,
    dry_run: bool = True,
) -> str:
    """Apply automatic transcript precorrections; dry_run previews without changing words."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(
        TranscriptPrecorrectService(ws).precorrect(
            dry_run=dry_run,
            progress=resolve_progress(),
        )
    )


def precorrect_report_tool(project_path: str, command_id: str) -> str:
    """Read a saved correction report without applying the edit again."""
    return to_json(
        TranscriptPrecorrectService(ProjectWorkspace.open(project_path)).report(command_id)
    )


def transcript_refine_status_tool(project_path: str) -> str:
    """Report the transcript-refine gate status (while open it blocks focus, tighten and NL edits)."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(TranscriptRefineService(ws).status())


def transcript_refine_brief_tool(project_path: str) -> str:
    """Return the transcript-refine brief: what to review before marking done."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(TranscriptRefineService(ws).brief())


def _stamp_refine(
    project_path: str,
    status: Literal["done", "waived"],
    text: str | None,
    fingerprint: str | None,
) -> str:
    gate = TranscriptRefineService(ProjectWorkspace.open(project_path))
    return to_json(submit_gate_stamp(gate, status, text, expected_fingerprint=fingerprint))


def transcript_refine_done_tool(
    project_path: str,
    notes: str | None = None,
    expected_fingerprint: str | None = None,
) -> str:
    """Mark transcript refinement done, with optional notes.

    Pass the status ``fingerprint`` you reviewed as ``expected_fingerprint`` to refuse if the transcript
    changed since. An agent's call is held for the host while agent review is required (the default): the
    gate stays closed until the host approves, so stop and wait, do not retry. At `off` it is a History step.
    """
    return _stamp_refine(project_path, "done", notes, expected_fingerprint)


def transcript_refine_waive_tool(project_path: str, reason: str) -> str:
    """Waive transcript refinement with a recorded reason.

    An agent's call is held for the host while agent review is required (the default): the gate stays closed
    until the host approves, so stop and wait, do not retry. At `off` it applies as one History step.
    """
    return _stamp_refine(project_path, "waived", reason, None)


def correct_transcript_tool(
    project_path: str,
    track_id: str,
    word_index: int,
    new_text: str,
    expected_text: str | None = None,
    source_id: str | None = None,
) -> str:
    """Fix the text of one transcript word without changing its timing.

    Pass ``expected_text`` (the word text you read) to refuse the fix if the word at
    ``word_index`` changed meanwhile (for example a GUI edit shifted indices); omit to skip.
    ``source_id`` names the recording whose words ``word_index`` counts; it is required on a
    track recorded as several takes, and the refusal is ``word_source_required``.
    """
    return to_json(
        submit_host_command_result(
            project_path,
            "CorrectTranscriptWord",
            {
                "track_id": track_id,
                "source_id": source_id,
                "word_index": word_index,
                "text": new_text,
                "expected_text": expected_text,
            },
        )
    )


def correct_transcript_phrase_tool(
    project_path: str,
    track_id: str,
    start_word_index: int,
    end_word_index: int,
    new_text: str,
    expected_text: str | None = None,
    source_id: str | None = None,
) -> str:
    """Replace a word range's text with corrected phrase text.

    Pass ``expected_text`` (the space-joined words you read for this range) to refuse the fix
    if those words changed meanwhile; omit to skip.
    ``source_id`` names the recording whose words ``word_index`` counts; it is required on a
    track recorded as several takes, and the refusal is ``word_source_required``.
    """
    return to_json(
        submit_host_command_result(
            project_path,
            "CorrectTranscriptPhrase",
            {
                "track_id": track_id,
                "source_id": source_id,
                "start_word_index": start_word_index,
                "end_word_index": end_word_index,
                "text": new_text,
                "expected_text": expected_text,
            },
        )
    )


def set_word_suppressed_tool(
    project_path: str,
    track_id: str,
    word_index: int,
    suppressed: bool,
    expected_text: str | None = None,
    source_id: str | None = None,
) -> str:
    """Toggle suppressed on one per-track word (TOOL_TIMEBASE: source).

    Pass ``expected_text`` (the word text you read) to refuse the toggle if the word at
    ``word_index`` changed meanwhile; omit to skip.
    ``source_id`` names the recording whose words ``word_index`` counts; it is required on a
    track recorded as several takes, and the refusal is ``word_source_required``.
    """
    return to_json(
        submit_host_command_result(
            project_path,
            "SetTranscriptWordSuppressed",
            {
                "track_id": track_id,
                "source_id": source_id,
                "word_index": word_index,
                "suppressed": suppressed,
                "expected_text": expected_text,
            },
        )
    )


def set_word_automatic_tool(
    project_path: str,
    track_id: str,
    word_index: int,
    expected_text: str | None = None,
    source_id: str | None = None,
) -> str:
    """Clear one word's suppression lock; ``suppressed`` waits for the next reconcile (#824).

    A word set directly by ``set_word_suppressed_tool``, an explicit-list suppress-bleed /
    low-audibility apply, or Studio's Suppress toggle stays ``audibility_locked`` until this
    call. It does not itself change ``suppressed`` — run ``reconcile_transcript_tool`` after
    to get the computed target. Pass ``expected_text`` (the word text you read) to refuse the
    unlock if the word at ``word_index`` changed meanwhile; omit to skip. TOOL_TIMEBASE: source.
    ``source_id`` names the recording whose words ``word_index`` counts; it is required on a
    track recorded as several takes, and the refusal is ``word_source_required``.
    """
    return to_json(
        submit_host_command_result(
            project_path,
            "SetTranscriptWordAutomatic",
            {
                "track_id": track_id,
                "source_id": source_id,
                "word_index": word_index,
                "expected_text": expected_text,
            },
        )
    )


def set_word_timing_tool(
    project_path: str,
    track_id: str,
    word_index: int,
    start: float,
    end: float,
    source_id: str | None = None,
    expected_text: str | None = None,
    end_word_index: int | None = None,
) -> str:
    """Set one transcript word's, or a word run's, start and end in source seconds.

    Studio Adjust word timing. ``word_index`` indexes the track's transcript, or the
    ``source_id`` recording's transcript when given. Pass ``end_word_index`` (inclusive)
    to time a run: its start moves the first word's start and its end the last word's
    end; the words inside keep their bounds. Pass ``expected_text`` (a run's words
    joined by spaces) to refuse the change if the words were edited meanwhile. Bounds
    are checked against the recording; a word that overlaps its neighbours comes back
    in ``context.warnings``. Submits ``SetTranscriptWordTiming``; one undo.
    """
    from podcast_mcp.services.document import WordTimingTarget

    target = WordTimingTarget(
        track_id=track_id,
        source_id=source_id,
        word_index=word_index,
        end_word_index=end_word_index,
    )
    ws = ProjectWorkspace.open(project_path)
    context = TranscriptService(ws).word_timing_context(target, expected_text=expected_text)
    reply = submit_host_document_command(
        project_path,
        "SetTranscriptWordTiming",
        {
            "target": context.model_dump()["target"],
            "expected_token": context.expected_token,
            "start": start,
            "end": end,
        },
    )
    return to_json(host_command_result(reply))


def find_replace_transcript_tool(
    project_path: str,
    search: str,
    replacement: str,
    match_case: bool = False,
    dry_run: bool = False,
    only: int | None = None,
) -> str:
    """Replace a literal word or phrase everywhere in the transcript (Studio Find and replace).

    Matches whole words, also with ``'s``, across every track and recording; that and the
    punctuation around a word are kept, unless ``search`` has them itself. Words that a cut
    took out change too, uncounted. ``dry_run`` returns the preview (``matches``, ``count``,
    ``skipped_words``) and changes nothing. Otherwise every previewed match is replaced through
    ``ReplaceTranscriptMatches`` in one undo step, and ``replaced`` gives the count.
    ``only`` is the 0-based position in the preview's ``matches`` of the one match to replace (the
    Find bar's Replace); not with ``dry_run``. For one word use ``correct_transcript_tool``.
    """
    if dry_run and only is not None:
        raise CodedValueError("only cannot be combined with dry_run.", code="invalid_arguments")
    ws = ProjectWorkspace.open(project_path)
    preview = TranscriptService(ws).preview_transcript_replacement(
        search, replacement, match_case=match_case
    )
    payload = preview.model_dump()
    if dry_run:
        return to_json(payload)
    reply = submit_host_document_command(
        project_path,
        "ReplaceTranscriptMatches",
        {
            "search": search,
            "replacement": replacement,
            "match_case": match_case,
            "preview_token": preview.preview_token,
            **({} if only is None else {"only": only}),
        },
    )
    return to_json({**payload, **host_command_result(reply)})


def set_words_ignored_tool(
    project_path: str,
    track_id: str,
    start_word_index: int,
    end_word_index: int,
    ignored: bool,
    expected_text: str | None = None,
    source_id: str | None = None,
) -> str:
    """Strike through and mute (or restore) a word range at render, without a cut.

    Text-and-audio hide (#633): unlike suppress, the words stay in the combined
    transcript; only their audio is muted, computed at render time and never
    written to ``Clip.mute_regions``. TOOL_TIMEBASE: source.

    Pass ``expected_text`` (the space-joined words you read for this range) to refuse the
    toggle if those words changed meanwhile; omit to skip.
    ``source_id`` names the recording whose words ``word_index`` counts; it is required on a
    track recorded as several takes, and the refusal is ``word_source_required``.
    """
    return to_json(
        submit_host_command_result(
            project_path,
            "SetTranscriptWordsIgnored",
            {
                "track_id": track_id,
                "source_id": source_id,
                "start_word_index": start_word_index,
                "end_word_index": end_word_index,
                "ignored": ignored,
                "expected_text": expected_text,
            },
        )
    )


def apply_transcript_cleanup_tool(
    project_path: str,
    track_id: str,
    corrections: JsonObject,
) -> str:
    """Batch word + phrase fixes in one undoable history step.

    ``corrections``: ``{"words": [{word_index, text}], "phrases": [{start_word_index, end_word_index, text}]}``.
    Each entry also takes ``source_id``, the recording whose words its indexes count (required on
    a track recorded as several takes), and ``expected_text``, the words you read there: the whole
    batch is refused if they changed. Any other field is refused.
    """
    if set(corrections) - {"words", "phrases"} or not any(corrections.values()):
        raise CodedValueError(
            "corrections takes words, phrases or both, and nothing else.", code="invalid_payload"
        )
    return to_json(
        submit_host_command_result(
            project_path,
            "ApplyTranscriptCleanup",
            {"track_id": track_id, **corrections},
        )
    )


def low_confidence_words_tool(project_path: str, threshold: float | None = None) -> str:
    """List words below a confidence threshold for human review.

    ``threshold`` defaults to the project's unsure-word line, the config key
    ``analysis.unsure_word_confidence`` (0.7 as shipped), the same line the mapped ``unsure`` flag,
    the refine brief and bulk approve use. Suppressed words are not listed.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(TranscriptService(ws).low_confidence_words(threshold))


def verify_transcript_tool(project_path: str, track_id: str, corrections: JsonObjectList) -> str:
    """Apply bulk corrections (``[{word_index, text}]``) and mark a track's words verified.

    Each entry also takes ``source_id`` (copy it from ``low_confidence_words_tool``: a track
    recorded as several takes needs it) and ``expected_text``, the word you read there: the whole
    batch is refused if it changed. Any other field is refused.
    """
    return to_json(
        submit_host_command_result(
            project_path,
            "VerifyTranscript",
            {"track_id": track_id, "corrections": corrections},
        )
    )


def low_audibility_words_tool(
    project_path: str,
    track_id: str | None = None,
    speaker: str | None = None,
) -> str:
    """List words too quiet to hear relative to the mix."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(AnalysisService(ws).low_audibility_words(track_id=track_id, speaker=speaker))


def apply_low_audibility_suppression_tool(
    project_path: str,
    track_id: str | None = None,
    speaker: str | None = None,
    words: JsonObjectList | None = None,
) -> str:
    """Suppress low-audibility transcript words, optionally only ``words``; leaves audio unchanged."""
    return to_json(
        submit_host_command_result(
            project_path,
            "SuppressLowAudibility",
            {"track_id": track_id, "speaker": speaker, "words": words},
        )
    )


def gate_overreach_tool(
    project_path: str,
    track_id: str | None = None,
    speaker: str | None = None,
) -> str:
    """Report where noise gating muted speech on a track."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(AnalysisService(ws).gate_overreach(track_id=track_id, speaker=speaker))


def audibility_map_tool(
    project_path: str,
    track_id: str | None = None,
    speaker: str | None = None,
) -> str:
    """Return per-word audibility scores for a track or speaker."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(AnalysisService(ws).audibility_map(track_id=track_id, speaker=speaker))


def flagged_words_tool(
    project_path: str,
    track_id: str | None = None,
    speaker: str | None = None,
) -> str:
    """List words flagged for review (suppressed, low-audibility, or bleed)."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(AnalysisService(ws).flagged_words(track_id=track_id, speaker=speaker))


def reconciliation_status_tool(project_path: str) -> str:
    """Report transcript/timeline reconciliation status (stale vs current)."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(AnalysisService(ws).reconciliation_status())


def reconcile_transcript_tool(
    project_path: str,
    track_id: str | None = None,
    speaker: str | None = None,
    dry_run: bool | None = None,
    start_sec: float | None = None,
    end_sec: float | None = None,
) -> str:
    """Re-run transcript/timeline reconciliation; dry_run previews without applying."""
    if dry_run is True:
        ws = ProjectWorkspace.open(project_path)
        return to_json(
            AnalysisService(ws).preview_reconcile_transcript(
                track_id=track_id, speaker=speaker, start_sec=start_sec, end_sec=end_sec
            )
        )
    return to_json(
        submit_host_command_result(
            project_path,
            "ReconcileTranscript",
            {
                "track_id": track_id,
                "speaker": speaker,
                "dry_run": dry_run,
                "start_sec": start_sec,
                "end_sec": end_sec,
            },
        )
    )


def bleed_words_tool(
    project_path: str,
    track_id: str | None = None,
    speaker: str | None = None,
    start_sec: float | None = None,
    end_sec: float | None = None,
) -> str:
    """List words contaminated by another speaker's microphone bleed."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(
        AnalysisService(ws).list_bleed_words(
            track_id=track_id,
            speaker=speaker,
            start_sec=start_sec,
            end_sec=end_sec,
        )
    )


def apply_bleed_suppression_tool(
    project_path: str,
    track_id: str | None = None,
    speaker: str | None = None,
    words: JsonObjectList | None = None,
    exclude_words: JsonObjectList | None = None,
    start_sec: float | None = None,
    end_sec: float | None = None,
    apply: bool = True,
    dry_run: bool = False,
) -> str:
    """Suppress mic-bleed words (dry_run previews without applying)."""
    payload = {
        "track_id": track_id,
        "speaker": speaker,
        "words": words,
        "exclude_words": exclude_words,
        "start_sec": start_sec,
        "end_sec": end_sec,
    }
    if not (apply and not dry_run):
        checked = validate_payload("SuppressBleed", payload)
        ws = ProjectWorkspace.open(project_path)
        return to_json(
            AnalysisService(ws).preview_suppress_bleed(
                track_id=track_id,
                speaker=speaker,
                word_keys=checked["words"],
                exclude_word_keys=checked["exclude_words"],
                start_sec=start_sec,
                end_sec=end_sec,
            )
        )
    return to_json(submit_host_command_result(project_path, "SuppressBleed", payload))


def overlap_duplicates_tool(
    project_path: str,
    start_sec: float | None = None,
    end_sec: float | None = None,
) -> str:
    """Find duplicate words across tracks in an overlap window."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(
        AnalysisService(ws).overlap_duplicates(start_sec=start_sec, end_sec=end_sec).model_dump()
    )


def register(mcp: MCPServer) -> None:
    """Register transcript tools on the MCP server."""
    for fn in (
        transcribe_track,
        get_transcript,
        get_transcript_vocabulary_tool,
        set_transcript_vocabulary_tool,
        suggest_glossary_entry_tool,
        add_glossary_entry_tool,
        apply_glossary_entries_tool,
        remove_glossary_entry_tool,
        list_glossary_entries_tool,
        export_transcript,
        list_exported_transcripts,
        precorrect_transcript_tool,
        precorrect_report_tool,
        transcript_refine_status_tool,
        transcript_refine_brief_tool,
        transcript_refine_done_tool,
        transcript_refine_waive_tool,
        correct_transcript_tool,
        correct_transcript_phrase_tool,
        set_word_suppressed_tool,
        set_word_automatic_tool,
        set_word_timing_tool,
        find_replace_transcript_tool,
        set_words_ignored_tool,
        apply_transcript_cleanup_tool,
        low_confidence_words_tool,
        verify_transcript_tool,
        low_audibility_words_tool,
        apply_low_audibility_suppression_tool,
        gate_overreach_tool,
        audibility_map_tool,
        flagged_words_tool,
        reconciliation_status_tool,
        reconcile_transcript_tool,
        bleed_words_tool,
        apply_bleed_suppression_tool,
        overlap_duplicates_tool,
    ):
        mcp.tool()(fn)
