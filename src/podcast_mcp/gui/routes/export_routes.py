"""Host export / bounce HTTP adapters over BounceService + PipelineService."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from starlette.responses import Response

from podcast_mcp.export.daw_format import DawFormat
from podcast_mcp.export.part import PartRequest
from podcast_mcp.gui.response_schemas_media import (
    DawExportFormatsResponse,
    ExportDeliverablesStatusResponse,
    ExportFileRevealResponse,
    ExportFileSaveCopyResponse,
    ExportFilesListResponse,
    ExportJobStartedResponse,
    TranscriptExportResponse,
)
from podcast_mcp.gui.routes import export_ticket
from podcast_mcp.gui.routes.deps import (
    coded_exception_error,
    coded_http_error,
    host_gate,
    refuse_relayed,
    require_host,
    resolve_project,
)
from podcast_mcp.gui.routes.export_files import (
    download_export_archive,
    download_exported_file,
    export_folder_label,
    list_exported_files,
    reveal_exported_file,
    save_exported_file_copy,
)
from podcast_mcp.gui.schemas import (
    BounceRequestBody,
    DawExportRequest,
    DawExportStarted,
    ExportDeliverablesRequest,
    ExportRevealRequest,
    ExportSettingsAvailable,
    ExportSettingsUnavailable,
    TranscriptExportRequest,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import export_slot
from podcast_mcp.services.document import ExportBusyError, TranscriptEmptyError, TranscriptService
from podcast_mcp.services.jobs import JobManager
from podcast_mcp.services.media import daw_format_blocker
from podcast_mcp.services.pipeline import (
    deliver_export_status,
    read_export_settings,
    validate_part_request,
)
from podcast_mcp.util.coded_error import CodedPermissionError
from podcast_mcp.util.write_failure import project_write_failed

router = APIRouter()
_HOST_GATE = [Depends(host_gate)]


def _jobs(request: Request) -> JobManager:
    return request.app.state.jobs


# Host-only gate for export jobs (bounce + deliverables): `require_host` refuses
# relay-tunneled requests even on loopback, and (under strict authz) requires
# PODCAST_SESSION_TOKEN for remote peers. See issue #219, #393 and
# docs/host-online-relay.md § Security notes.


@router.post(
    "/api/export/bounce",
    dependencies=_HOST_GATE,
    response_model=ExportJobStartedResponse,
)
def export_bounce(
    body: BounceRequestBody,
    request: Request,
) -> dict[str, Any]:
    project_path = resolve_project(body.path, request)
    try:
        job = _jobs(request).start_bounce(
            project_path,
            track_ids=body.track_ids,
            start_s=body.start_s,
            end_s=body.end_s,
            formats=body.formats,
            exact_range=body.exact_range,
        )
    except RuntimeError as exc:
        raise coded_exception_error(409, exc, code="export_job_conflict") from exc
    except (ValueError, FileNotFoundError) as exc:
        raise coded_exception_error(400, exc, code="export_request_invalid") from exc
    snap = job.snapshot()
    return {"job_id": job.id, "job": snap}


@router.get(
    "/api/export/daw/formats",
    dependencies=_HOST_GATE,
    response_model=DawExportFormatsResponse,
)
def daw_export_formats() -> dict[DawFormat, str | None]:
    return {format: daw_format_blocker(format) for format in DawFormat}


@router.post("/api/export/daw", dependencies=_HOST_GATE)
def export_daw(body: DawExportRequest, request: Request) -> DawExportStarted:
    project_path = resolve_project(body.path, request)
    try:
        job = _jobs(request).start_daw_export(project_path, body.format)
    except RuntimeError as exc:
        raise coded_exception_error(409, exc, code="export_job_conflict") from exc
    except ValueError as exc:
        raise coded_exception_error(400, exc, code="export_request_invalid") from exc
    return DawExportStarted(job_id=job.id, job=dict(job.snapshot()))


_PART_NAME_CONFLICTS = frozenset({"export_part_name_exists", "export_part_name_reserved"})


def _validated_range(body: ExportDeliverablesRequest, project_path: Path) -> PartRequest | None:
    """The request's Part, or ``None``; 400 when it has a target, a bad name or leaves the
    timeline, 409 when its name is taken (``export_part_name_exists``) or the episode's own."""
    if body.range is None:
        return None
    rng = body.range
    try:
        name = validate_part_request(
            project_path, rng.start_s, rng.end_s, body.target, rng.name, rng.overwrite
        )
    except (ValueError, FileExistsError) as exc:
        status = 409 if getattr(exc, "code", None) in _PART_NAME_CONFLICTS else 400
        raise coded_exception_error(status, exc, code="export_range_invalid") from exc
    return PartRequest(rng.start_s, rng.end_s, name, rng.overwrite)


@router.post(
    "/api/export/deliverables",
    dependencies=_HOST_GATE,
    response_model=ExportJobStartedResponse,
)
def export_deliverables(
    body: ExportDeliverablesRequest,
    request: Request,
) -> dict[str, Any]:
    project_path = resolve_project(body.path, request)
    part_range = _validated_range(body, project_path)
    try:
        job = _jobs(request).start_export(
            project_path, formats=body.formats, target=body.target, range=part_range
        )
    except RuntimeError as exc:
        raise coded_exception_error(409, exc, code="export_job_conflict") from exc
    except (ValueError, FileNotFoundError) as exc:
        raise coded_exception_error(400, exc, code="export_request_invalid") from exc
    snap = job.snapshot()
    return {"job_id": job.id, "job": snap}


@router.post(
    "/api/export/deliverables/settings",
    dependencies=_HOST_GATE,
    response_model=ExportSettingsAvailable | ExportSettingsUnavailable,
)
def export_settings(
    body: ExportDeliverablesRequest,
    request: Request,
    response: Response,
) -> Mapping[str, object]:
    project_path = resolve_project(body.path, request)
    response.headers["Cache-Control"] = "no-store"
    return read_export_settings(project_path, body.formats, body.target)


@router.get(
    "/api/export/deliverables/status",
    dependencies=_HOST_GATE,
    response_model=ExportDeliverablesStatusResponse,
)
def deliverables_export_status(
    request: Request,
    response: Response,
    path: str = Query(...),
) -> Mapping[str, object]:
    ws = ProjectWorkspace.open(resolve_project(path, request), adopt=False)
    response.headers["Cache-Control"] = "no-store"
    return deliver_export_status(ws, server_export_running=_jobs(request).server_export_running(ws))


@router.post(
    "/api/transcript/export",
    dependencies=_HOST_GATE,
    response_model=TranscriptExportResponse,
)
def export_transcript(
    body: TranscriptExportRequest,
    request: Request,
) -> dict[str, Any]:
    """Write (or, with ``dry_run``, preview) the edited transcript. Synchronous, not a job."""
    ws = ProjectWorkspace.open(resolve_project(body.path, request))
    try:
        with export_slot(guest=False, active=not body.dry_run):
            result = TranscriptService(ws).export(
                body.formats, dry_run=body.dry_run, with_text=body.with_text
            )
    except ExportBusyError as exc:
        raise coded_exception_error(503, exc, code="export_busy") from exc
    except TranscriptEmptyError as exc:
        raise coded_exception_error(409, exc, code=exc.code) from exc
    except ValueError as exc:
        raise coded_exception_error(400, exc, code="export_request_invalid") from exc
    except CodedPermissionError as exc:
        raise coded_exception_error(409, exc, code=exc.code) from exc
    except OSError as exc:
        failed = project_write_failed(exc, ws.path.parent)
        if failed is None:
            raise
        raise coded_http_error(failed.status, str(failed), code=failed.code) from exc
    return asdict(result)


@router.get(
    "/api/export/files",
    dependencies=_HOST_GATE,
    response_model=ExportFilesListResponse,
    response_model_exclude_unset=True,
)
def list_export_files(
    request: Request,
    path: str = Query(...),
) -> dict[str, Any]:
    """Every file the export folder holds that an export wrote, by id; no host paths.

    ``folder`` names the export folder by its parent's name (``Field Notes/export``), never a
    full path; the Editor listing has none, and neither does a root workspace.
    """
    ws = ProjectWorkspace.open(resolve_project(path, request), adopt=False)
    listed = list_exported_files(ws, ticketed=True, host_files=True)
    folder = export_folder_label(ws)
    return listed if folder is None else {**listed, "folder": folder}


def _ticket_or_host(request: Request, path: str, ticket: str | None, subject: str) -> str | None:
    """The version a ticket for *subject* was minted at, or ``None`` after the host check passes."""
    if ticket is None:
        require_host(request)
        return None
    refuse_relayed(request)
    return export_ticket.verified_version(ticket, path, subject)


@router.head("/api/export/archive", include_in_schema=False)
@router.get("/api/export/archive")
def download_export_archive_route(
    request: Request,
    path: str = Query(...),
    ticket: str | None = Query(None),
) -> Response:
    """A ticket from the listing stands in for the host session token, for this archive only."""
    ticket_version = _ticket_or_host(request, path, ticket, export_ticket.ARCHIVE_SUBJECT)
    ws = ProjectWorkspace.open(resolve_project(path, request), adopt=False)
    return download_export_archive(request, ws, ticket_version=ticket_version)


@router.head("/api/export/files/{file_id:path}", include_in_schema=False)
@router.get("/api/export/files/{file_id:path}")
def download_export_file(
    file_id: str,
    request: Request,
    path: str = Query(...),
    ticket: str | None = Query(None),
) -> Response:
    """Download one listed file as an attachment. The id is checked against the listing.

    A ticket from the listing stands in for the host session token, for this file only.
    """
    ticket_version = None
    if ticket is None:
        require_host(request)
    else:
        refuse_relayed(request)
        ticket_version = export_ticket.verified_version(ticket, path, file_id)
    ws = ProjectWorkspace.open(resolve_project(path, request), adopt=False)
    return download_exported_file(
        request, ws, file_id, ticket_version=ticket_version, host_files=True
    )


@router.post(
    "/api/export/files/reveal",
    dependencies=_HOST_GATE,
    response_model=ExportFileRevealResponse,
)
def reveal_export_file(
    body: ExportRevealRequest,
    request: Request,
) -> dict[str, bool]:
    """Show one listed file in this computer's file manager (the desktop app's Reveal)."""
    ws = ProjectWorkspace.open(resolve_project(body.path, request), adopt=False)
    return reveal_exported_file(request, ws, body.id)


@router.post(
    "/api/export/files/save-copy",
    dependencies=_HOST_GATE,
    response_model=ExportFileSaveCopyResponse,
)
def save_export_file_copy(body: ExportRevealRequest, request: Request) -> dict[str, bool]:
    """Save a copy of one listed file to a chosen path; loopback peers only."""
    ws = ProjectWorkspace.open(resolve_project(body.path, request), adopt=False)
    return save_exported_file_copy(request, ws, body.id)
