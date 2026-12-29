"""Document-plane transcript correction / suppress handlers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.edits.glossary_plan import apply_glossary_plan
from podcast_mcp.edits.reworded_cuts import dropping_reworded_cuts
from podcast_mcp.edits.transcript_timing import WordTimingTarget
from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.precorrect_report import precorrect_report_reference
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import TranscriptService
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.services.document_sync.results import (
    CorrectTranscriptPhraseResult,
    CorrectTranscriptWordResult,
    TranscriptCleanupResult,
    TranscriptReplacedResult,
    TranscriptVerifiedResult,
)
from podcast_mcp.services.media import (
    GlossaryApplyResult,
    GlossaryLearnService,
    TranscriptPrecorrectService,
    WordListPlanStaleError,
)


def _expected_text(p: dict[str, Any]) -> str | None:
    value = p.get("expected_text")
    return None if value is None else str(value)


def _source_id(p: dict[str, Any]) -> str | None:
    value = p.get("source_id")
    return None if value is None else str(value)


def replace_transcript_matches(ws: ProjectWorkspace, p: dict[str, Any]) -> TranscriptReplacedResult:
    count = TranscriptService(ws).replace_transcript_matches(
        str(p["search"]),
        str(p["replacement"]),
        str(p["preview_token"]),
        match_case=bool(p["match_case"]),
        only=p.get("only"),
    )
    return {"replaced": count}


def correct_transcript_word(ws: ProjectWorkspace, p: dict[str, Any]) -> CorrectTranscriptWordResult:
    track_id = str(p["track_id"])
    word_index = int(p["word_index"])
    text = str(p["text"])
    TranscriptService(ws).correct_word(
        track_id, word_index, text, expected_text=_expected_text(p), source_id=_source_id(p)
    )
    return {
        "track_id": track_id,
        "source_id": _source_id(p),
        "word_index": word_index,
        "text": text,
    }


def correct_transcript_phrase(
    ws: ProjectWorkspace, p: dict[str, Any]
) -> CorrectTranscriptPhraseResult:
    track_id = str(p["track_id"])
    start_word_index = int(p["start_word_index"])
    end_word_index = int(p["end_word_index"])
    text = str(p["text"])
    TranscriptService(ws).correct_phrase(
        track_id,
        start_word_index,
        end_word_index,
        text,
        expected_text=_expected_text(p),
        source_id=_source_id(p),
    )
    return {
        "track_id": track_id,
        "source_id": _source_id(p),
        "start_word_index": start_word_index,
        "end_word_index": end_word_index,
        "text": text,
    }


def set_transcript_word_suppressed(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        TranscriptService(ws)
        .set_word_suppressed(
            track_id=str(p["track_id"]),
            word_index=int(p["word_index"]),
            suppressed=bool(p["suppressed"]),
            expected_text=_expected_text(p),
            source_id=_source_id(p),
        )
        .model_dump()
    )


def set_transcript_word_automatic(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        TranscriptService(ws)
        .set_word_automatic(
            track_id=str(p["track_id"]),
            word_index=int(p["word_index"]),
            expected_text=_expected_text(p),
            source_id=_source_id(p),
        )
        .model_dump()
    )


def set_transcript_words_ignored(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        TranscriptService(ws)
        .set_words_ignored(
            track_id=str(p["track_id"]),
            start_word_index=int(p["start_word_index"]),
            end_word_index=int(p["end_word_index"]),
            ignored=bool(p["ignored"]),
            expected_text=_expected_text(p),
            source_id=_source_id(p),
        )
        .model_dump()
    )


def set_transcript_word_timing(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        TranscriptService(ws)
        .set_word_timing(WordTimingTarget(**p["target"]), p["expected_token"], p["start"], p["end"])
        .model_dump()
    )


def apply_transcript_cleanup(ws: ProjectWorkspace, p: dict[str, Any]) -> TranscriptCleanupResult:
    track_id = str(p["track_id"])
    applied = TranscriptService(ws).apply_transcript_cleanup(
        track_id, words=p.get("words"), phrases=p.get("phrases")
    )
    return {"track_id": track_id, "applied": applied}


def verify_transcript(ws: ProjectWorkspace, p: dict[str, Any]) -> TranscriptVerifiedResult:
    verified = TranscriptService(ws).verify_transcript(str(p["track_id"]), list(p["corrections"]))
    return {"verified": verified}


def precorrect_transcript(ws: ProjectWorkspace, _p: dict[str, Any]) -> Mapping[str, Any]:
    saved = ws.project.document_sync.last_command
    if saved is None or saved.type != "PrecorrectTranscript":
        raise RuntimeError("Precorrection requires its named document command")
    command_id = saved.command_id
    ref = precorrect_report_reference(command_id)
    service = TranscriptPrecorrectService(ws)
    return ws.mutate(
        "before transcript precorrect",
        "after transcript precorrect",
        lambda project: service.apply_named(project, command_id),
        operation="precorrect_transcript",
        params={**ref, "command_id": command_id},
    )


def preview_apply_word_list(ws: ProjectWorkspace, p: Mapping[str, Any]) -> Mapping[str, Any] | None:
    if not p.get("dry_run"):
        return None
    service = GlossaryLearnService(ws)
    with ws.transaction() as project:
        plan = service.plan_apply(project, None)
        return service.apply_result(plan, dry_run=True, applied=False)


def apply_word_list(ws: ProjectWorkspace, p: dict[str, Any]) -> GlossaryApplyResult:
    service = GlossaryLearnService(ws)
    token = p.get("expected_plan_token")
    service.require_idle()
    with ws.transaction() as project:
        try:
            plan = service.plan_apply(project, None if token is None else str(token))
        except WordListPlanStaleError as exc:
            raise DocumentConflictError.wrapping(exc, code=exc.code) from exc
        if not plan.count:
            return service.apply_result(plan, dry_run=False, applied=False)

        def apply(live: EpisodeProject) -> None:
            with dropping_reworded_cuts(live):
                apply_glossary_plan(plan)

        ws.mutate(
            "before applying the word list",
            "after applying the word list",
            apply,
            operation="apply_word_list",
            params={},
        )
        return service.apply_result(plan, dry_run=False, applied=True)
