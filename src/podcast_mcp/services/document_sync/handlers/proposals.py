from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.models import CommandProposal
from podcast_mcp.models.actor import agent_slug_of
from podcast_mcp.project.history.episode_at import Past
from podcast_mcp.project.history.held_asks import require_possible
from podcast_mcp.project.history.held_times import (
    with_read_times_now,
    with_times_now,
    without_place,
)
from podcast_mcp.project.history.held_words import with_phrases_placed, with_words_quoted
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.services.media import TranscriptPrecorrectService
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError


def _with_saved_vocabulary(
    ws: ProjectWorkspace, command_type: str, payload: Mapping[str, Any]
) -> Mapping[str, Any]:
    """Pin the lists a vocabulary change replaces: a hand edit leaves the revision as it was."""
    if command_type != "SetTranscriptVocabulary":
        return payload
    terms, guest_names = TranscriptPrecorrectService(ws).saved_lists()
    pins = {"base_terms": terms, "base_guest_names": guest_names}
    return {**payload, **{k: v for k, v in pins.items() if payload.get(k) is None}}


def propose_command(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    from podcast_mcp.services.document_sync.registry import COMMANDS

    author = p.get("_author")
    if agent_slug_of(author) is None:
        raise CodedPermissionError(
            "only the gate holds an agent command for the host", code="actor_not_permitted"
        )
    command_type = str(p["command_type"])
    past = Past(ws.history(), ws.project)
    payload = with_read_times_now(
        past, command_type, validate_payload(command_type, p.get("payload"))
    )
    require_possible(ws.project, command_type, payload)
    # A phrase can be said more than once: the host sees which one is meant.
    placed = with_phrases_placed(ws.project, command_type, payload)
    quoted = with_words_quoted(ws.project, command_type, placed)
    held = _with_saved_vocabulary(ws, command_type, quoted)
    spec = COMMANDS[command_type]
    summary = spec.describe(held)

    def asked(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        return {k: v for k, v in payload.items() if k not in spec.card_only}

    elsewhere = asked(without_place(command_type, held))

    def asks_the_same(proposal: CommandProposal) -> bool:
        # One held by an earlier version doesn't quote the words yet.
        then = with_words_quoted(ws.project, command_type, proposal.payload)
        if asked(without_place(command_type, then)) != elsewhere:
            return False
        # The same seconds name another part of the show after an edit, and so do word indexes.
        try:
            now = with_times_now(past, proposal, then)
        except CodedValueError:
            return False
        return asked(now) == asked(held)

    twin = next(
        (
            e
            for e in ws.project.edit_decisions
            if e.command_proposal is not None
            and e.author == author
            and e.command_proposal.command_type == command_type
            and asks_the_same(e.command_proposal)
        ),
        None,
    )
    if twin is not None:
        return {
            "decision_id": twin.id,
            "operation": "propose_command",
            "status": "held",
            "pending": True,
            "summary": twin.reason,
            "unchanged": True,
            "duplicate_of": twin.id,
        }
    decision = EditService(ws).propose_command(
        command_type=command_type,
        payload=held,
        proposed_command_id=str(p["proposed_command_id"]),
        summary=summary.text,
        overrides_audio_checks=held.get("override_audio_checks") is True,
        span=summary.span,
        track_ids=list(summary.track_ids),
        author=str(author),
    )
    return {
        "decision_id": decision.id,
        "operation": "propose_command",
        "status": "held",
        "pending": True,
        "summary": decision.reason,
    }
