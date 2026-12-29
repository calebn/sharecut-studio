"""Transcript-focused guest MCP tools matching the ``/daw/transcript`` HTTP routes."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.edits.review_gate import ShareSource
from podcast_mcp.services.collaboration import (
    GuestRefineDoneRequest,
    GuestRefineWaiveRequest,
    GuestReplacementPreviewRequest,
    GuestTranscriptExportRequest,
    GuestVocabularyPutRequest,
    GuestWordTimingContextRequest,
    guest_export_transcript,
    guest_refine_done,
    guest_refine_status,
    guest_refine_waive,
    guest_replacement_preview,
    guest_save_vocabulary,
    guest_vocabulary,
    guest_word_timing_context,
)
from podcast_mcp.services.remote_mcp.context import get_remote_mcp_context
from podcast_mcp.services.remote_mcp.tools_guard import require_live_edit_share, require_tool


def guest_transcript_vocabulary_get() -> Mapping[str, Any]:
    """The project's transcript vocabulary: terms, guest names and revision."""
    require_tool("guest_transcript_vocabulary_get")
    _, ws = require_live_edit_share(get_remote_mcp_context())
    return guest_vocabulary(ws)


def guest_transcript_vocabulary_put(req: GuestVocabularyPutRequest) -> Mapping[str, Any]:
    """Save the vocabulary against the revision last read (requires ``edit``)."""
    require_tool("guest_transcript_vocabulary_put")
    ctx = get_remote_mcp_context()
    _, ws = require_live_edit_share(ctx)
    return guest_save_vocabulary(
        ws,
        ctx.author,
        terms=req.terms,
        guest_names=req.guest_names,
        base_revision=req.base_revision,
    )


def guest_transcript_refine_status() -> Mapping[str, Any]:
    """The transcript check: pending, done or waived (the host's notes are not shown)."""
    require_tool("guest_transcript_refine_status")
    _, ws = require_live_edit_share(get_remote_mcp_context())
    return guest_refine_status(ws)


def guest_transcript_refine_done(req: GuestRefineDoneRequest) -> Mapping[str, Any]:
    """Mark the transcript checked as this share (requires ``edit``)."""
    require_tool("guest_transcript_refine_done")
    ctx = get_remote_mcp_context()
    _, ws = require_live_edit_share(ctx)
    return guest_refine_done(
        ws,
        ShareSource(ctx.author),
        notes=req.notes,
        expected_fingerprint=req.expected_fingerprint,
    )


def guest_transcript_refine_waive(req: GuestRefineWaiveRequest) -> Mapping[str, Any]:
    """Waive the transcript check as this share, with a short reason (requires ``edit``)."""
    require_tool("guest_transcript_refine_waive")
    ctx = get_remote_mcp_context()
    _, ws = require_live_edit_share(ctx)
    return guest_refine_waive(ws, ShareSource(ctx.author), reason=req.reason)


def guest_transcript_replacement_preview(
    req: GuestReplacementPreviewRequest,
) -> Mapping[str, Any]:
    """Preview a find-and-replace on the transcript; writes nothing."""
    require_tool("guest_transcript_replacement_preview")
    _, ws = require_live_edit_share(get_remote_mcp_context())
    return guest_replacement_preview(
        ws,
        search=req.search,
        replacement=req.replacement,
        match_case=req.match_case,
    )


def guest_transcript_word_timing_context(
    req: GuestWordTimingContextRequest,
) -> Mapping[str, Any]:
    """The audio context of one word, checked against the word the guest last saw."""
    require_tool("guest_transcript_word_timing_context")
    _, ws = require_live_edit_share(get_remote_mcp_context())
    return guest_word_timing_context(
        ws,
        target=req.target.model_dump(),
        expected_text=req.expected_word.text,
        expected_start=req.expected_word.start,
        expected_end=req.expected_word.end,
    )


def guest_transcript_export(req: GuestTranscriptExportRequest) -> Mapping[str, Any]:
    """Write or preview transcript formats, including the paragraph-style readable.txt, in the project's export folder."""
    require_tool("guest_transcript_export")
    ctx = get_remote_mcp_context()
    _, ws = require_live_edit_share(ctx)
    return guest_export_transcript(
        ws,
        ctx.author,
        formats=req.formats,
        dry_run=req.dry_run,
        with_text=req.with_text,
    )
