"""What a share link an assistant made may do (#3125).

The registry marks such a link ``minted_by``. It carries the assistant's limits, whoever holds it.
Document commands and comments are judged by the gate (``document_sync.policy.open_gate``).
Every guest action that changes something has one row in ``ACTIONS``; reads run, and anything
else is refused.

An assistant is also not handed the address of a link a person made (``hide_person_link``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, TypeVar, cast

from podcast_mcp.models.actor import HostAgent, peek_actor
from podcast_mcp.services.collaboration.share_access import workspace_from_share_row
from podcast_mcp.util.coded_error import CodedPermissionError, guest_message_for_code

LINK_LIMITED = "assistant_link_limited"
LINK_HIDDEN = "made by a person; ask them for it"
_ADDRESS_KEYS = frozenset({"token", "url", "mcp_url"})
_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class Rule(StrEnum):
    GATED = "gated"
    RUNS = "runs"
    #: Refused only while the host has agents wait for review.
    WAITS = "waits"
    NEVER = "never"


REFUSING_RULES = frozenset({Rule.WAITS, Rule.NEVER})


@dataclass(frozen=True)
class GuestAction:
    method: str
    path: str
    tool: str | None
    rule: Rule


def _action(method: str, tail: str, tool: str | None, rule: Rule) -> GuestAction:
    return GuestAction(method, f"/api/review/{{token}}/{tail}", tool, rule)


ACTIONS: tuple[GuestAction, ...] = (
    _action("POST", "daw/document/command", "guest_submit_document_command", Rule.GATED),
    _action("POST", "comments", "guest_add_comment", Rule.GATED),
    _action("POST", "comments/{comment_id}/replies", "guest_add_reply", Rule.GATED),
    _action(
        "POST",
        "comments/{comment_id}/actions/{action_id}/done",
        "guest_set_action_done",
        Rule.GATED,
    ),
    _action("POST", "daw/render-preview", "guest_render_preview", Rule.RUNS),
    _action(
        "POST",
        "daw/transcript/replacement-preview",
        "guest_transcript_replacement_preview",
        Rule.RUNS,
    ),
    _action(
        "POST",
        "daw/transcript/word-timing-context",
        "guest_transcript_word_timing_context",
        Rule.RUNS,
    ),
    _action("POST", "daw/boundary/context", None, Rule.RUNS),
    _action("POST", "daw/range-audio", None, Rule.RUNS),
    _action("POST", "daw/media/upload", "guest_upload_media", Rule.RUNS),
    _action("DELETE", "daw/media/upload/{batch_id}", None, Rule.RUNS),
    _action("POST", "daw/speaker/split", "guest_speaker_split", Rule.WAITS),
    _action("POST", "daw/speaker/move-lane-span", "guest_speaker_move_lane_span", Rule.WAITS),
    _action("POST", "approval", "guest_approve_review", Rule.NEVER),
    _action("DELETE", "approval", "guest_clear_review_approval", Rule.NEVER),
    _action("POST", "daw/pipeline/run", "guest_pipeline_run", Rule.NEVER),
    _action("POST", "daw/export", "guest_export_start", Rule.NEVER),
    _action("POST", "daw/transcript/export", "guest_transcript_export", Rule.NEVER),
    _action("PUT", "daw/transcript/vocabulary", "guest_transcript_vocabulary_put", Rule.NEVER),
    _action("POST", "daw/transcript/refine/done", "guest_transcript_refine_done", Rule.NEVER),
    _action("POST", "daw/transcript/refine/waive", "guest_transcript_refine_waive", Rule.NEVER),
    _action("POST", "feed/write", None, Rule.NEVER),
    _action("POST", "feed/edit", None, Rule.NEVER),
    _action("POST", "daw/pipeline/jobs/{job_id}/cancel", "guest_pipeline_job_cancel", Rule.NEVER),
    _action("POST", "daw/export/jobs/{job_id}/cancel", "guest_export_job_cancel", Rule.NEVER),
    _action("POST", "daw/speaker/jobs/{job_id}/cancel", "guest_speaker_job_cancel", Rule.NEVER),
)

READ_TOOLS: frozenset[str] = frozenset(
    {
        "guest_audio_info",
        "guest_audition_context",
        "guest_deliver_status",
        "guest_edit_impact",
        "guest_export_job",
        "guest_export_status",
        "guest_get_project",
        "guest_get_review_approval",
        "guest_get_review_summary",
        "guest_get_session_presence",
        "guest_list_applied_edits",
        "guest_list_clips",
        "guest_list_comments",
        "guest_list_pending_edits",
        "guest_pending_preview",
        "guest_pipeline_job",
        "guest_pipeline_status",
        "guest_render_preview_job",
        "guest_render_status",
        "guest_search_transcript",
        "guest_social_clips",
        "guest_speaker_job",
        "guest_speaker_status",
        "guest_transcript_refine_status",
        "guest_transcript_vocabulary_get",
    }
)

_ROUTES = tuple(
    (a.method, re.compile(re.sub(r"\{[^}]+\}", "[^/]+", a.path)), a.rule) for a in ACTIONS
)
_TOOL_RULES: Mapping[str, Rule] = {a.tool: a.rule for a in ACTIONS if a.tool}


def rule_for_request(method: str, path: str) -> Rule:
    if method in _READ_METHODS:
        return Rule.RUNS
    for row_method, pattern, rule in _ROUTES:
        if method == row_method and pattern.fullmatch(path):
            return rule
    return Rule.NEVER


def rule_for_tool(name: str) -> Rule:
    if name in READ_TOOLS:
        return Rule.RUNS
    return _TOOL_RULES.get(name, Rule.NEVER)


def assistant_link_refusal() -> CodedPermissionError:
    return CodedPermissionError(guest_message_for_code(LINK_LIMITED), code=LINK_LIMITED)


def refuse_on_assistant_link(row: Mapping[str, Any] | None, rule: Rule) -> None:
    """Refuse ``rule``'s action on a link an assistant made. ``WAITS`` opens the episode."""
    if row is None or not row.get("minted_by"):
        return
    if rule is Rule.NEVER or (
        rule is Rule.WAITS and workspace_from_share_row(row).project.meta.agent_review == "required"
    ):
        raise assistant_link_refusal()


_Row = TypeVar("_Row", bound=Mapping[str, Any])


def hidden_from_caller(row: Mapping[str, Any]) -> bool:
    """Whether the caller is an assistant and a person made ``row``'s link."""
    return not row.get("minted_by") and isinstance(peek_actor(), HostAgent)


def require_visible_link(row: Mapping[str, Any]) -> None:
    """Refuse an assistant a QR code or delivery of a person's link: it spells the address out."""
    if hidden_from_caller(row):
        raise CodedPermissionError(f"This link was {LINK_HIDDEN}.", code="actor_not_permitted")


def hide_person_link(row: _Row) -> _Row:
    """``row`` as its caller may see it: an assistant gets no address for a person's link."""
    if not hidden_from_caller(row):
        return row
    kept = {key: value for key, value in row.items() if key not in _ADDRESS_KEYS}
    return cast("_Row", {**kept, "link_hidden": LINK_HIDDEN})
