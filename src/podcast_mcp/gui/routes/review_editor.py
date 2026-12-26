"""Editor-only twins of owner routes, under ``/api/review/{token}/daw/*``.

Each twin is a row in ``GUEST_OWNER_ROUTES``, reached through ``guest_route(name)``. No handler
takes a path from the client.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Annotated, Any, Protocol, cast

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response, StreamingResponse
from fastapi.routing import APIRoute

from podcast_mcp.gui import response_schemas_review as rr
from podcast_mcp.gui.job_events import GUEST_STREAM_SLOTS
from podcast_mcp.gui.routes.deps import coded_http_error
from podcast_mcp.gui.routes.export_files import (
    download_export_archive,
    download_exported_file,
    list_exported_files,
)
from podcast_mcp.gui.routes.guest_errors import guest_boundary
from podcast_mcp.gui.routes.share_common import audio_slot, check_share_token, rate_limit_share
from podcast_mcp.gui.routes.sse_common import guest_job_events_response
from podcast_mcp.gui.schemas import TranscriptRefineStatusView
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    GUEST_OWNER_ROUTES,
    GuestEditImpactRequest,
    GuestEditImpactResult,
    GuestExportRequest,
    GuestExportTranscriptView,
    GuestJobEnvelope,
    GuestMoveLaneSpanResult,
    GuestPipelineRunRequest,
    GuestRefineDoneRequest,
    GuestRefineView,
    GuestRefineWaiveRequest,
    GuestRefusal,
    GuestReplacementPreviewRequest,
    GuestRoute,
    GuestSocialClipsRequest,
    GuestSocialClipsView,
    GuestSpeakerMoveLaneSpanRequest,
    GuestSpeakerSplitRequest,
    GuestTranscriptExportRequest,
    GuestVocabularyPutRequest,
    GuestVocabularyView,
    GuestWordTimingContextRequest,
    ShareSource,
    guest_cancel_job,
    guest_deliver_status_view,
    guest_edit_impact_view,
    guest_export_transcript,
    guest_job_status_view,
    guest_move_lane_span,
    guest_owner_route,
    guest_projected_job,
    guest_refine_done,
    guest_refine_status,
    guest_refine_waive,
    guest_replacement_preview,
    guest_save_vocabulary,
    guest_social_clip_view,
    guest_start_export,
    guest_start_pipeline_run,
    guest_start_speaker_split,
    guest_vocabulary,
    guest_word_timing_context,
    lookup_guest_job,
    require_share_edit,
    share_review_source,
)
from podcast_mcp.services.document import ExportFilesService
from podcast_mcp.services.jobs import (
    GUEST_EXPORT_KINDS,
    GUEST_PIPELINE_KINDS,
    GUEST_RENDER_KINDS,
    GUEST_SPEAKER_KINDS,
    GuestJobsStatus,
    Job,
    guest_job_view,
)
from podcast_mcp.util.guest_render import guest_render_enabled, require_guest_render

router = APIRouter()
log = logging.getLogger(__name__)


class _NamedGuestDependency(Protocol):
    guest_route_name: str

    def __call__(self, *args: Any, **kwargs: Any) -> Any: ...


def _named(dependency: Callable[..., Any], name: str) -> Callable[..., Any]:
    cast(_NamedGuestDependency, dependency).guest_route_name = name
    return dependency


def _share_scope(name: str) -> Callable[[str], tuple[Mapping[str, Any], ProjectWorkspace]]:
    row = guest_owner_route(name)

    def dependency(token: str) -> tuple[Mapping[str, Any], ProjectWorkspace]:
        check_share_token(token)
        rate_limit_share(token, row.rate_kind)
        with guest_boundary(log, "review request"):
            scope = require_share_edit(token)
            if row.needs_guest_render:
                require_guest_render()
            return scope

    return dependency


def guest_route(name: str) -> Callable[[str], ProjectWorkspace]:
    """Dependency for the twin registered as *name*; returns the share's workspace.

    An unregistered name fails at import, so a twin cannot be mounted without a row.
    """
    scope = _share_scope(name)

    def dependency(token: str) -> ProjectWorkspace:
        return scope(token)[1]

    return _named(dependency, name)


def guest_scope_route(name: str) -> Callable[[str], tuple[dict[str, Any], ProjectWorkspace]]:
    """Like ``guest_route``, also returning the resolved share row."""
    return _named(_share_scope(name), name)


@dataclass(frozen=True)
class GuestActor:
    ws: ProjectWorkspace
    source: ShareSource


def guest_actor_route(name: str) -> Callable[[str], GuestActor]:
    """Like ``guest_route``, for a twin that records who acted: ``share:`` plus the share's id."""
    scope = _share_scope(name)

    def dependency(token: str) -> GuestActor:
        row, ws = scope(token)
        with guest_boundary(log, "review request"):
            return GuestActor(ws, share_review_source(row))

    return _named(dependency, name)


STREAMS_FULL = "Too many open streams on this link"


@dataclass(frozen=True)
class GuestJobScope:
    ws: ProjectWorkspace
    job: Job
    kinds: frozenset[str]


@contextmanager
def _http_refusals() -> Iterator[None]:
    """A twin core refuses with ``GuestRefusal``; answer with its status and code copy."""
    try:
        yield
    except GuestRefusal as exc:
        raise coded_http_error(exc.status, exc.guest_message(), code=exc.code) from exc


@contextmanager
def _guest_call(operation: str) -> Iterator[None]:
    with guest_boundary(log, operation), _http_refusals():
        yield


def guest_job_route(
    name: str, kinds: frozenset[str]
) -> Callable[[str, str, Request], GuestJobScope]:
    """Like ``guest_route``, for a ``{job_id}`` route: the job is the share's or it is a 404.

    An unknown id, another project's job, a job of a kind this route does not serve and a job
    with no project all answer alike, so the route says nothing about which jobs exist.
    """
    workspace = guest_route(name)

    def dependency(token: str, job_id: str, request: Request) -> GuestJobScope:
        ws = workspace(token)
        with _guest_call("review job lookup"):
            job = lookup_guest_job(request.app.state.jobs, ws, job_id, kinds)
        return GuestJobScope(ws, job, kinds)

    return _named(dependency, name)


RenderPreviewWorkspace = Annotated[ProjectWorkspace, Depends(guest_route("render_preview"))]
PipelineRunWorkspace = Annotated[ProjectWorkspace, Depends(guest_route("pipeline_run"))]
PipelineStatusWorkspace = Annotated[ProjectWorkspace, Depends(guest_route("pipeline_status"))]
RenderPreviewStatusScope = Annotated[
    GuestJobScope, Depends(guest_job_route("render_preview_status", GUEST_RENDER_KINDS))
]
PipelineJobScope = Annotated[
    GuestJobScope, Depends(guest_job_route("pipeline_job_status", GUEST_PIPELINE_KINDS))
]
PipelineEventsScope = Annotated[
    GuestJobScope, Depends(guest_job_route("pipeline_job_events", GUEST_PIPELINE_KINDS))
]
PipelineCancelScope = Annotated[
    GuestJobScope, Depends(guest_job_route("pipeline_job_cancel", GUEST_PIPELINE_KINDS))
]
ExportStartActor = Annotated[GuestActor, Depends(guest_actor_route("export_start"))]
ExportStatusWorkspace = Annotated[ProjectWorkspace, Depends(guest_route("export_status"))]
ExportFilesScope = Annotated[
    tuple[dict[str, Any], ProjectWorkspace], Depends(guest_scope_route("export_files"))
]
ExportFileScope = Annotated[
    tuple[dict[str, Any], ProjectWorkspace], Depends(guest_scope_route("export_file"))
]
ExportArchiveScope = Annotated[
    tuple[dict[str, Any], ProjectWorkspace], Depends(guest_scope_route("export_archive"))
]
ExportFileHeadScope = Annotated[
    tuple[dict[str, Any], ProjectWorkspace], Depends(guest_scope_route("export_file_head"))
]
ExportArchiveHeadScope = Annotated[
    tuple[dict[str, Any], ProjectWorkspace], Depends(guest_scope_route("export_archive_head"))
]
ExportJobScope = Annotated[
    GuestJobScope, Depends(guest_job_route("export_job_status", GUEST_EXPORT_KINDS))
]
ExportEventsScope = Annotated[
    GuestJobScope, Depends(guest_job_route("export_job_events", GUEST_EXPORT_KINDS))
]
ExportCancelScope = Annotated[
    GuestJobScope, Depends(guest_job_route("export_job_cancel", GUEST_EXPORT_KINDS))
]
VocabularyGetWorkspace = Annotated[
    ProjectWorkspace, Depends(guest_route("transcript_vocabulary_get"))
]
VocabularyPutActor = Annotated[GuestActor, Depends(guest_actor_route("transcript_vocabulary_put"))]
RefineStatusWorkspace = Annotated[
    ProjectWorkspace, Depends(guest_route("transcript_refine_status"))
]
RefineDoneActor = Annotated[GuestActor, Depends(guest_actor_route("transcript_refine_done"))]
RefineWaiveActor = Annotated[GuestActor, Depends(guest_actor_route("transcript_refine_waive"))]
ReplacementPreviewWorkspace = Annotated[
    ProjectWorkspace, Depends(guest_route("transcript_replacement_preview"))
]
WordTimingContextWorkspace = Annotated[
    ProjectWorkspace, Depends(guest_route("transcript_word_timing_context"))
]
TranscriptExportActor = Annotated[GuestActor, Depends(guest_actor_route("transcript_export"))]
SpeakerSplitActor = Annotated[GuestActor, Depends(guest_actor_route("speaker_split"))]
SpeakerStatusWorkspace = Annotated[ProjectWorkspace, Depends(guest_route("speaker_status"))]
SpeakerJobScope = Annotated[
    GuestJobScope, Depends(guest_job_route("speaker_job_status", GUEST_SPEAKER_KINDS))
]
SpeakerEventsScope = Annotated[
    GuestJobScope, Depends(guest_job_route("speaker_job_events", GUEST_SPEAKER_KINDS))
]
SpeakerCancelScope = Annotated[
    GuestJobScope, Depends(guest_job_route("speaker_job_cancel", GUEST_SPEAKER_KINDS))
]
EditImpactScope = Annotated[
    tuple[dict[str, Any], ProjectWorkspace], Depends(guest_scope_route("edit_impact"))
]
SocialClipsScope = Annotated[
    tuple[dict[str, Any], ProjectWorkspace], Depends(guest_scope_route("social_clips"))
]
DeliverStatusScope = Annotated[
    tuple[dict[str, Any], ProjectWorkspace], Depends(guest_scope_route("deliver_status"))
]
SpeakerMoveLaneSpanActor = Annotated[
    GuestActor, Depends(guest_actor_route("speaker_move_lane_span"))
]


def _projected(job: Job, scope: GuestJobScope) -> GuestJobEnvelope:
    with _http_refusals():
        return guest_projected_job(job, scope.ws, scope.kinds)


@router.post(
    "/api/review/{token}/daw/render-preview",
    status_code=202,
    response_model=rr.GuestJobEnvelopeResponse,
)
def post_daw_render_preview(request: Request, ws: RenderPreviewWorkspace) -> GuestJobEnvelope:
    """Uses the same ``JobManager`` lock as the host GUI so concurrent host and guest renders cannot race."""
    share_id = getattr(ws, "share_author", None)
    with guest_boundary(log, "review render"):
        job = request.app.state.jobs.start_render_preview(ws.path, share_id=share_id)

    projected = guest_job_view(job, ws.path, GUEST_RENDER_KINDS, share_id=share_id)
    if projected is None:
        raise coded_http_error(
            500, "Render preview job unavailable", code="render_preview_job_unavailable"
        )
    return {"job": projected}


@router.get(
    "/api/review/{token}/daw/render-preview/{job_id}",
    response_model=rr.GuestJobEnvelopeResponse,
)
def get_daw_render_preview(scope: RenderPreviewStatusScope) -> GuestJobEnvelope:
    return _projected(scope.job, scope)


@router.post(
    "/api/review/{token}/daw/pipeline/run",
    status_code=202,
    response_model=rr.GuestJobEnvelopeResponse,
)
def post_daw_pipeline_run(
    request: Request, req: GuestPipelineRunRequest, ws: PipelineRunWorkspace
) -> GuestJobEnvelope:
    """Runs the host's working-set config for this project and never writes it."""
    with _guest_call("review pipeline run"):
        return guest_start_pipeline_run(
            request.app.state.jobs,
            ws,
            from_step=req.from_step,
            only_step=req.only_step,
            skip_steps=req.skip_steps,
            force_transcribe=req.force_transcribe,
            retime_words=req.retime_words,
        )


@router.get("/api/review/{token}/daw/pipeline/status", response_model=rr.GuestJobsStatus)
def get_daw_pipeline_status(request: Request, ws: PipelineStatusWorkspace) -> GuestJobsStatus:
    with guest_boundary(log, "review pipeline status"):
        return guest_job_status_view(request.app.state.jobs, ws, GUEST_PIPELINE_KINDS)


@router.get(
    "/api/review/{token}/daw/pipeline/jobs/{job_id}",
    response_model=rr.GuestJobEnvelopeResponse,
)
def get_daw_pipeline_job(scope: PipelineJobScope) -> GuestJobEnvelope:
    return _projected(scope.job, scope)


def _job_events(token: str, scope: GuestJobScope) -> StreamingResponse:
    lease = GUEST_STREAM_SLOTS.acquire(token)
    if lease is None:
        raise coded_http_error(429, STREAMS_FULL, code="rate_limited", headers={"Retry-After": "5"})

    def still_shared() -> bool:
        try:
            _row, current = require_share_edit(token)
        except Exception:
            log.info("guest event stream closed: share no longer reachable", exc_info=True)
            return False
        return current.path == scope.ws.path

    try:
        return guest_job_events_response(
            scope.job,
            scope.ws.path,
            scope.kinds,
            lease=lease,
            still_shared=still_shared,
            share_id=getattr(scope.ws, "share_author", None),
        )
    except BaseException:
        lease.release()
        raise


def _cancelled(request: Request, scope: GuestJobScope, operation: str) -> GuestJobEnvelope:
    with _guest_call(operation):
        return guest_cancel_job(request.app.state.jobs, scope.ws, scope.job, scope.kinds)


@router.get("/api/review/{token}/daw/pipeline/jobs/{job_id}/events")
def get_daw_pipeline_job_events(token: str, scope: PipelineEventsScope) -> StreamingResponse:
    return _job_events(token, scope)


@router.post(
    "/api/review/{token}/daw/pipeline/jobs/{job_id}/cancel",
    response_model=rr.GuestJobEnvelopeResponse,
)
def post_daw_pipeline_job_cancel(request: Request, scope: PipelineCancelScope) -> GuestJobEnvelope:
    """Runs with ``PODCAST_GUEST_RENDER`` off, so the host can stop a job after turning it off."""
    return _cancelled(request, scope, "review pipeline cancel")


@router.post(
    "/api/review/{token}/daw/export",
    status_code=202,
    response_model=rr.GuestJobEnvelopeResponse,
)
def post_daw_export(
    request: Request, req: GuestExportRequest, who: ExportStartActor
) -> GuestJobEnvelope:
    """Exports into the project's own export folder; the client names formats, never a path."""
    with _guest_call("review export"):
        return guest_start_export(request.app.state.jobs, who.ws, who.source, req.formats)


@router.get("/api/review/{token}/daw/export/status", response_model=rr.GuestJobsStatus)
def get_daw_export_status(request: Request, ws: ExportStatusWorkspace) -> GuestJobsStatus:
    with guest_boundary(log, "review export status"):
        return guest_job_status_view(request.app.state.jobs, ws, GUEST_EXPORT_KINDS)


@router.get(
    "/api/review/{token}/daw/export/files",
    response_model=rr.GuestExportFilesResponse | rr.GuestExportFilesRevisionResponse,
    response_model_exclude_unset=True,
)
def get_daw_export_files(
    request: Request,
    token: str,
    scope: ExportFilesScope,
    after: Annotated[str | None, Query(max_length=64)] = None,
) -> dict[str, Any]:
    """List exports, whether one is running and whether this link may start one, or only a revision."""
    row, ws = scope
    with guest_boundary(log, "review export files"):
        exporting = request.app.state.jobs.export_running(ws)
        guest_render = guest_render_enabled()
        flags = {"exporting": exporting, "guest_render": guest_render}
        if after is None:
            return {**list_exported_files(ws, guest_row=row), **flags}
        stamp = ExportFilesService(ws).publication_stamp()
        revision = hashlib.sha256(
            repr((token, ws.path, stamp, exporting, guest_render)).encode()
        ).hexdigest()
        if after == revision:
            return {"revision": revision}
        return {"revision": revision, **list_exported_files(ws, guest_row=row), **flags}


@router.get("/api/review/{token}/daw/export/files/{file_id:path}")
def get_daw_export_file(
    request: Request, token: str, file_id: str, scope: ExportFileScope
) -> Response:
    """An attachment for one listed file; the id is checked against the listing, never joined."""
    row, ws = scope
    with guest_boundary(log, "review export file"):
        return download_exported_file(
            request, ws, file_id, acquire_slot=lambda: audio_slot(token), guest_row=row
        )


@router.get("/api/review/{token}/daw/export/archive")
def get_daw_export_archive(request: Request, token: str, scope: ExportArchiveScope) -> Response:
    row, ws = scope
    with guest_boundary(log, "review export archive"):
        return download_export_archive(
            request, ws, acquire_slot=lambda: audio_slot(token), guest_row=row
        )


@router.head("/api/review/{token}/daw/export/files/{file_id:path}")
def head_daw_export_file(
    request: Request, token: str, file_id: str, scope: ExportFileHeadScope
) -> Response:
    """Headers only for one listed file; the helper takes no stream slot for a HEAD."""
    row, ws = scope
    with guest_boundary(log, "review export file head"):
        return download_exported_file(
            request, ws, file_id, acquire_slot=lambda: audio_slot(token), guest_row=row
        )


@router.head("/api/review/{token}/daw/export/archive")
def head_daw_export_archive(
    request: Request, token: str, scope: ExportArchiveHeadScope
) -> Response:
    row, ws = scope
    with guest_boundary(log, "review export archive head"):
        return download_export_archive(
            request, ws, acquire_slot=lambda: audio_slot(token), guest_row=row
        )


@router.get(
    "/api/review/{token}/daw/export/jobs/{job_id}",
    response_model=rr.GuestJobEnvelopeResponse,
)
def get_daw_export_job(scope: ExportJobScope) -> GuestJobEnvelope:
    return _projected(scope.job, scope)


@router.get("/api/review/{token}/daw/export/jobs/{job_id}/events")
def get_daw_export_job_events(token: str, scope: ExportEventsScope) -> StreamingResponse:
    return _job_events(token, scope)


@router.post(
    "/api/review/{token}/daw/export/jobs/{job_id}/cancel",
    response_model=rr.GuestJobEnvelopeResponse,
)
def post_daw_export_job_cancel(request: Request, scope: ExportCancelScope) -> GuestJobEnvelope:
    return _cancelled(request, scope, "review export cancel")


@router.get(
    "/api/review/{token}/daw/transcript/vocabulary",
    response_model=rr.GuestTranscriptVocabularyResponse,
)
def get_daw_transcript_vocabulary(ws: VocabularyGetWorkspace) -> GuestVocabularyView:
    with _guest_call("review vocabulary"):
        return guest_vocabulary(ws)


@router.put(
    "/api/review/{token}/daw/transcript/vocabulary",
    response_model=rr.GuestTranscriptVocabularyResponse,
)
def put_daw_transcript_vocabulary(
    req: GuestVocabularyPutRequest, who: VocabularyPutActor
) -> GuestVocabularyView:
    with _guest_call("review vocabulary save"):
        return guest_save_vocabulary(
            who.ws,
            str(who.source),
            terms=req.terms,
            guest_names=req.guest_names,
            base_revision=req.base_revision,
        )


@router.get(
    "/api/review/{token}/daw/transcript/refine/status", response_model=TranscriptRefineStatusView
)
def get_daw_transcript_refine_status(ws: RefineStatusWorkspace) -> GuestRefineView:
    with _guest_call("review transcript check"):
        return guest_refine_status(ws)


@router.post(
    "/api/review/{token}/daw/transcript/refine/done", response_model=TranscriptRefineStatusView
)
def post_daw_transcript_refine_done(
    req: GuestRefineDoneRequest, who: RefineDoneActor
) -> GuestRefineView:
    with _guest_call("review transcript check"):
        return guest_refine_done(
            who.ws,
            who.source,
            notes=req.notes,
            expected_fingerprint=req.expected_fingerprint,
        )


@router.post(
    "/api/review/{token}/daw/transcript/refine/waive", response_model=TranscriptRefineStatusView
)
def post_daw_transcript_refine_waive(
    req: GuestRefineWaiveRequest, who: RefineWaiveActor
) -> GuestRefineView:
    with _guest_call("review transcript waiver"):
        return guest_refine_waive(who.ws, who.source, reason=req.reason)


@router.post(
    "/api/review/{token}/daw/transcript/replacement-preview",
    response_model=rr.TranscriptReplacementPreview,
)
def post_daw_transcript_replacement_preview(
    req: GuestReplacementPreviewRequest, ws: ReplacementPreviewWorkspace
) -> Mapping[str, Any]:
    with _guest_call("review replacement preview"):
        return guest_replacement_preview(
            ws, search=req.search, replacement=req.replacement, match_case=req.match_case
        )


@router.post(
    "/api/review/{token}/daw/transcript/word-timing-context",
    response_model=rr.WordTimingContext,
)
def post_daw_transcript_word_timing_context(
    req: GuestWordTimingContextRequest, ws: WordTimingContextWorkspace
) -> Mapping[str, Any]:
    with _guest_call("review word timing"):
        return guest_word_timing_context(
            ws,
            target=req.target.model_dump(),
            expected_text=req.expected_word.text,
            expected_start=req.expected_word.start,
            expected_end=req.expected_word.end,
        )


@router.post(
    "/api/review/{token}/daw/transcript/export",
    response_model=rr.GuestTranscriptExportResponse,
)
def post_daw_transcript_export(
    req: GuestTranscriptExportRequest, who: TranscriptExportActor
) -> GuestExportTranscriptView:
    """Writes into the project's export folder; a write waits for no more than two at once."""
    with _guest_call("review transcript export"):
        return guest_export_transcript(
            who.ws,
            str(who.source),
            formats=req.formats,
            dry_run=req.dry_run,
            with_text=req.with_text,
        )


@router.post(
    "/api/review/{token}/daw/speaker/split",
    status_code=202,
    response_model=rr.GuestJobEnvelopeResponse,
)
def post_daw_speaker_split(
    request: Request, token: str, req: GuestSpeakerSplitRequest, who: SpeakerSplitActor
) -> GuestJobEnvelope:
    """Splits one of the project's tracks; a missing model is the fixed 409, never a download."""
    with _guest_call("review speaker split"):
        return guest_start_speaker_split(
            request.app.state.jobs,
            who.ws,
            who.source,
            track_id=req.track_id,
            speaker_count=req.speaker_count,
            names=req.names,
            enrollment=req.enrollment,
            token=token,
        )


@router.get("/api/review/{token}/daw/speaker/status", response_model=rr.GuestJobsStatus)
def get_daw_speaker_status(request: Request, ws: SpeakerStatusWorkspace) -> GuestJobsStatus:
    with guest_boundary(log, "review speaker status"):
        return guest_job_status_view(request.app.state.jobs, ws, GUEST_SPEAKER_KINDS)


@router.get(
    "/api/review/{token}/daw/speaker/jobs/{job_id}",
    response_model=rr.GuestJobEnvelopeResponse,
)
def get_daw_speaker_job(scope: SpeakerJobScope) -> GuestJobEnvelope:
    return _projected(scope.job, scope)


@router.get("/api/review/{token}/daw/speaker/jobs/{job_id}/events")
def get_daw_speaker_job_events(token: str, scope: SpeakerEventsScope) -> StreamingResponse:
    return _job_events(token, scope)


@router.post(
    "/api/review/{token}/daw/speaker/jobs/{job_id}/cancel",
    response_model=rr.GuestJobEnvelopeResponse,
)
def post_daw_speaker_job_cancel(request: Request, scope: SpeakerCancelScope) -> GuestJobEnvelope:
    return _cancelled(request, scope, "review speaker cancel")


@router.post(
    "/api/review/{token}/daw/speaker/move-lane-span",
    response_model=rr.SpeakerMoveLaneSpanResponse,
    response_model_exclude_unset=True,
)
def post_daw_speaker_move_lane_span(
    req: GuestSpeakerMoveLaneSpanRequest, who: SpeakerMoveLaneSpanActor
) -> GuestMoveLaneSpanResult:
    with _guest_call("review speaker move"):
        return guest_move_lane_span(
            who.ws,
            who.source,
            from_lane=req.from_lane,
            to_lane=req.to_lane,
            timeline_start=req.timeline_start,
            timeline_end=req.timeline_end,
        )


@router.get(
    "/api/review/{token}/daw/edit-impact",
    response_model=rr.GuestEditImpactResponse | rr.GuestEditImpactMarkdownResponse,
    response_model_exclude_unset=True,
)
def get_daw_edit_impact(
    req: Annotated[GuestEditImpactRequest, Query()], scope: EditImpactScope
) -> GuestEditImpactResult:
    """The host's edit impact report, without a field that can name a host path."""
    row, ws = scope
    with guest_boundary(log, "review edit impact"):
        return guest_edit_impact_view(ws, markdown=req.markdown, row=row)


@router.get(
    "/api/review/{token}/daw/social-clips",
    response_model=rr.GuestSocialClipsResponse,
)
def get_daw_social_clips(
    req: Annotated[GuestSocialClipsRequest, Query()], scope: SocialClipsScope
) -> GuestSocialClipsView:
    """The project's social clip candidates; an exported clip says so and never where."""
    row, ws = scope
    with guest_boundary(log, "review social clips"):
        return guest_social_clip_view(
            ws, approved=req.approved, review_required=req.review_required, row=row
        )


@router.get(
    "/api/review/{token}/daw/deliver/status",
    response_model=rr.GuestDeliverStatusResponse,
)
def get_daw_deliver_status(scope: DeliverStatusScope) -> Mapping[str, Any]:
    """Deliver output status rows, skips, and Next for an Editor link (omits listen and clips)."""
    row, ws = scope
    with guest_boundary(log, "review deliver status"):
        return guest_deliver_status_view(ws, row=row)


def check_guest_router(router: APIRouter, registry: Mapping[str, GuestRoute]) -> None:
    """Refuse a router with a route that lacks a registered ``guest_route`` or differs from its
    row, and a row with no route."""
    mounted: set[str] = set()
    for route in router.routes:
        if not isinstance(route, APIRoute):
            raise RuntimeError(
                f"{getattr(route, 'path', route)} has no registered guest_route dependency"
            )
        names = [
            name
            for dep in route.dependant.dependencies
            if (name := getattr(dep.call, "guest_route_name", None))
        ]
        if len(names) != 1 or names[0] not in registry:
            raise RuntimeError(f"{route.path} has no registered guest_route dependency")
        row = registry[names[0]]
        if route.path != row.path or route.methods != {row.method}:
            raise RuntimeError(f"{route.path} does not match the {row.name} row")
        mounted.add(names[0])
    if mounted != set(registry):
        raise RuntimeError(f"guest routes without a handler: {sorted(set(registry) - mounted)}")


check_guest_router(router, GUEST_OWNER_ROUTES)
