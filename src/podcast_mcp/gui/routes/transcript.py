from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi import Path as PathParam

from podcast_mcp.edits.transcript_timing import TranscriptTimingChangedError, WordTimingTarget
from podcast_mcp.gui.response_schemas_media import (
    GlossaryAddResponse,
    GlossaryListResponse,
    GlossaryRemoveResponse,
    GlossarySuggestionResponse,
    PrecorrectReportAvailableResponse,
    PrecorrectReportUnavailableResponse,
    TranscriptLanguageStatusResponse,
    TranscriptRefineWaiveResponse,
    TranscriptReplacementPreview,
    TranscriptVocabularyResponse,
    WordTimingContext,
)
from podcast_mcp.gui.routes.deps import (
    bad_request_error,
    coded_exception_error,
    coded_http_error,
    resolve_project,
)
from podcast_mcp.gui.schemas import (
    TranscriptGlossaryTextRequest,
    TranscriptRefineDoneRequest,
    TranscriptRefineReopenRequest,
    TranscriptRefineStatusView,
    TranscriptRefineWaiveRequest,
    TranscriptReplacementPreviewRequest,
    TranscriptVocabularyPutRequest,
    TranscriptWordTimingContextRequest,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import TranscriptService
from podcast_mcp.services.media import (
    GlossaryConflictError,
    GlossaryFullError,
    GlossaryLearnService,
    GlossaryNotLearnableError,
    TranscriptChangedSinceReviewError,
    TranscriptGateMovedError,
    TranscriptPrecorrectService,
    TranscriptRefineService,
    VocabularyConflictError,
)

router = APIRouter()


@router.get("/api/transcript/vocabulary", response_model=TranscriptVocabularyResponse)
def transcript_vocabulary_get(
    request: Request,
    path: str = Query(...),
) -> dict[str, Any]:
    project_path = resolve_project(path, request)
    return dict(TranscriptPrecorrectService.vocabulary_status(project_path))


@router.get("/api/transcript/language-status", response_model=TranscriptLanguageStatusResponse)
def transcript_language_status(
    request: Request,
    path: str = Query(...),
    language: str | None = Query(None),
) -> dict[str, Any]:
    project_path = resolve_project(path, request)
    return dict(TranscriptPrecorrectService.language_status(project_path, language))


@router.put("/api/transcript/vocabulary", response_model=TranscriptVocabularyResponse)
def transcript_vocabulary_put(
    req: TranscriptVocabularyPutRequest,
    request: Request,
) -> dict[str, Any]:
    project_path = resolve_project(req.path, request)
    try:
        return dict(
            TranscriptPrecorrectService(ProjectWorkspace.open(project_path)).set_vocabulary(
                terms=req.terms,
                guest_names=req.guest_names,
                base_revision=req.base_revision,
            )
        )
    except VocabularyConflictError as exc:
        raise coded_exception_error(409, exc, code="vocabulary_conflict") from exc
    except ValueError as exc:
        raise bad_request_error(exc) from exc


@router.post("/api/transcript/glossary/suggest", response_model=GlossarySuggestionResponse)
def transcript_glossary_suggest(
    req: TranscriptGlossaryTextRequest,
    request: Request,
) -> dict[str, Any]:
    project_path = resolve_project(req.path, request)
    return dict(
        GlossaryLearnService(ProjectWorkspace.open(project_path)).suggest(req.heard, req.corrected)
    )


@router.post("/api/transcript/glossary", response_model=GlossaryAddResponse)
def transcript_glossary_add(
    req: TranscriptGlossaryTextRequest,
    request: Request,
) -> dict[str, Any]:
    project_path = resolve_project(req.path, request)
    try:
        return dict(
            GlossaryLearnService(ProjectWorkspace.open(project_path)).add(req.heard, req.corrected)
        )
    except GlossaryNotLearnableError as exc:
        raise coded_http_error(
            exc.http_status, {"detail": str(exc), "reason": exc.reason}, code=exc.code
        ) from exc
    except (GlossaryConflictError, GlossaryFullError) as exc:
        raise coded_exception_error(exc.http_status, exc, code=exc.code) from exc


@router.delete("/api/transcript/glossary/{entry_id}", response_model=GlossaryRemoveResponse)
def transcript_glossary_remove(
    request: Request,
    entry_id: str = PathParam(..., max_length=64),
    path: str = Query(...),
) -> dict[str, Any]:
    project_path = resolve_project(path, request)
    return dict(GlossaryLearnService(ProjectWorkspace.open(project_path)).remove(entry_id))


@router.get("/api/transcript/glossary", response_model=GlossaryListResponse)
def transcript_glossary_list(
    request: Request,
    path: str = Query(...),
) -> dict[str, Any]:
    project_path = resolve_project(path, request)
    return dict(GlossaryLearnService(ProjectWorkspace.open(project_path)).list())


@router.get(
    "/api/transcript/precorrect/report",
    response_model=PrecorrectReportAvailableResponse | PrecorrectReportUnavailableResponse,
)
def precorrect_report(
    request: Request, path: str = Query(...), command_id: str = Query(...)
) -> Mapping[str, Any]:
    """Read the immutable report of a committed correction; never reapply it."""
    project_path = resolve_project(path, request)
    try:
        return TranscriptPrecorrectService(ProjectWorkspace.open(project_path)).report(command_id)
    except ValueError as exc:
        raise bad_request_error(exc) from exc


@router.get("/api/transcript/refine/status", response_model=TranscriptRefineStatusView)
def transcript_refine_status(
    request: Request,
    path: str = Query(...),
) -> dict[str, Any]:
    """Read the transcript-check gate: open, done or waived, plus the unsure-word count."""
    project_path = resolve_project(path, request)
    return dict(TranscriptRefineService(ProjectWorkspace.open(project_path)).gate_status())


@router.post("/api/transcript/refine/done", response_model=TranscriptRefineStatusView)
def transcript_refine_done(
    req: TranscriptRefineDoneRequest,
    request: Request,
) -> dict[str, Any]:
    """Mark the transcript checked for the host. A repeat while done writes nothing."""
    project_path = resolve_project(req.path, request)
    try:
        return dict(
            TranscriptRefineService(ProjectWorkspace.open(project_path)).mark_checked(
                notes=req.notes, source="user", expected_fingerprint=req.expected_fingerprint
            )
        )
    except TranscriptChangedSinceReviewError as exc:
        raise coded_exception_error(409, exc, code="transcript_changed") from exc
    except ValueError as exc:
        raise bad_request_error(exc) from exc


@router.post("/api/transcript/refine/waive", response_model=TranscriptRefineWaiveResponse)
def transcript_refine_waive(
    req: TranscriptRefineWaiveRequest,
    request: Request,
) -> Mapping[str, Any]:
    """Record an intentional host waiver for the transcript-refine gate."""
    project_path = resolve_project(req.path, request)
    try:
        return TranscriptRefineService(ProjectWorkspace.open(project_path)).waive(
            reason=req.reason,
            source="user",
        )
    except ValueError as exc:
        raise bad_request_error(exc) from exc


@router.post("/api/transcript/refine/reopen", response_model=TranscriptRefineStatusView)
def transcript_refine_reopen(
    req: TranscriptRefineReopenRequest,
    request: Request,
) -> dict[str, Any]:
    project_path = resolve_project(req.path, request)
    try:
        return dict(
            TranscriptRefineService(ProjectWorkspace.open(project_path)).reopen(
                expected_status=req.expected_status,
                expected_updated_at=req.expected_updated_at,
            )
        )
    except TranscriptGateMovedError as exc:
        raise coded_exception_error(409, exc, code="transcript_gate_moved") from exc
    except ValueError as exc:
        raise bad_request_error(exc) from exc


@router.post("/api/transcript/replacement-preview", response_model=TranscriptReplacementPreview)
def transcript_replacement_preview(
    req: TranscriptReplacementPreviewRequest,
    request: Request,
) -> dict[str, Any]:
    project_path = resolve_project(req.path, request)
    try:
        return (
            TranscriptService(ProjectWorkspace.open(project_path))
            .preview_transcript_replacement(req.search, req.replacement, match_case=req.match_case)
            .model_dump()
        )
    except ValueError as exc:
        raise bad_request_error(exc) from exc


@router.post("/api/transcript/word-timing-context", response_model=WordTimingContext)
def transcript_word_timing_context(
    req: TranscriptWordTimingContextRequest,
    request: Request,
) -> dict[str, Any]:
    project_path = resolve_project(req.path, request)
    try:
        return (
            TranscriptService(ProjectWorkspace.open(project_path))
            .word_timing_context(
                WordTimingTarget(**req.target.model_dump()),
                expected_text=req.expected_word.text,
                expected_start=req.expected_word.start,
                expected_end=req.expected_word.end,
            )
            .model_dump()
        )
    except TranscriptTimingChangedError as exc:
        raise coded_exception_error(409, exc, code="transcript_timing_changed") from exc
    except (KeyError, FileNotFoundError) as exc:
        raise coded_exception_error(404, exc, code="word_not_found") from exc
    except ValueError as exc:
        raise bad_request_error(exc) from exc
