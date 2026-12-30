"""Document-plane writes to the transcript settings the app keeps."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.project.history.session import is_settling, settle_without_step
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.services.media import (
    ContextChange,
    GlossaryLearnService,
    SpeakerService,
    TranscriptPrecorrectService,
    VocabularyConflictError,
)


def _write(ws: ProjectWorkspace, change: ContextChange[Any]) -> Mapping[str, Any]:
    """Run ``change`` as one History step; a change that moves nothing records none."""
    with ws.transaction() as project:
        probe = project.model_copy()
        result: Mapping[str, Any] = change.apply(probe)
        if probe.setup is project.setup:
            if not is_settling():
                return {**result, "unchanged": True}
            settle_without_step(project)
            ws.save()
            return result
        return ws.mutate(
            f"before {change.label}",
            f"after {change.label}",
            change.apply,
            operation=change.operation,
        )


def set_transcript_vocabulary(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    change = TranscriptPrecorrectService(ws).vocabulary_change(
        terms=p["terms"],
        guest_names=p["guest_names"],
        base_revision=p["base_revision"],
        base_terms=p.get("base_terms"),
        base_guest_names=p.get("base_guest_names"),
    )
    try:
        return _write(ws, change)
    except VocabularyConflictError as exc:
        raise DocumentConflictError.wrapping(exc, code=exc.code) from exc


def add_glossary_entry(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return _write(ws, GlossaryLearnService(ws).add_change(p["heard"], p["corrected"]))


def remove_glossary_entry(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    change = GlossaryLearnService(ws).remove_change(
        p["entry_id"], expected=(p["match"], p["replace"])
    )
    return _write(ws, change)


def set_expected_speaker_count(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return _write(ws, SpeakerService(ws).speaker_count_change(p["count"]))
