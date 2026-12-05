"""Host-only diagnostics bundle routes (never on the guest/share allowlist)."""

from __future__ import annotations

import logging
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from filelock import Timeout
from pydantic import BaseModel, Field

from podcast_mcp.config.distribution import runtime_distribution_metadata
from podcast_mcp.gui.response_schemas_ops import (
    DiagnosticsBundleResponse,
    DiagnosticsMetaResponse,
    DiagnosticsOutboxDeleteResponse,
    DiagnosticsOutboxEntryResponse,
    DiagnosticsOutboxListResponse,
    DiagnosticsReportStatusResponse,
    DiagnosticsSubmitResponse,
)
from podcast_mcp.gui.routes.deps import (
    ERROR_CODE_HEADER,
    PROJECT_NOT_FOUND_CODE,
    coded_exception_error,
    coded_http_error,
    resolve_project,
)
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs import JobManager
from podcast_mcp.services.media import TranscriptContextBusyError
from podcast_mcp.services.support import (
    MAX_BUNDLE_BYTES,
    DiagnosticsOutboxService,
    DiagnosticsOutboxWorker,
    DiagnosticsService,
    EpisodeOpenCode,
    OutboxEntrySummary,
    OutboxError,
    ReportStatusResult,
    ReportSubmissionError,
    SubmitBundleResult,
    UnopenedEpisode,
    default_bundle_dir,
    get_report_status,
    is_allowed_bundle_name,
    is_known_report_status_url,
    preview_bundle,
    report_relay_url,
    resolve_bundle_file,
    submit_bundle,
)

router = APIRouter()
log = logging.getLogger(__name__)
_BUNDLES_LOCK = threading.Lock()


class DiagnosticsSubmitRequest(BaseModel):
    filename: str
    description: str
    consent: bool


class DiagnosticsOutboxEnqueueRequest(BaseModel):
    filename: str
    description: str
    consent: bool
    deferred_consent: bool


class DiagnosticsBundleRequest(BaseModel):
    out_dir: str | None = Field(default=None)
    path: str | None = Field(default=None, description="Optional episode.sharecut")


def _outbox_service(request: Request) -> DiagnosticsOutboxService:
    worker = getattr(request.app.state, "diagnostics_outbox_worker", None)
    if isinstance(worker, DiagnosticsOutboxWorker):
        return worker.service
    return DiagnosticsOutboxService()


def _outbox_http_error(exc: OutboxError) -> HTTPException:
    status_by_code = {
        "outbox_entry_not_found": 404,
        "outbox_payload_unavailable": 404,
        "outbox_invalid_state": 409,
        "outbox_full": 409,
        "relay_legacy_unsupported": 409,
        "outbox_storage_not_private": 500,
        "outbox_corrupt": 500,
        "report_consent_required": 400,
        "report_description_length": 400,
        "report_bundle_too_large": 400,
        "report_bundle_invalid": 400,
        "report_relay_not_configured": 502,
        "report_relay_not_https": 502,
    }
    return coded_http_error(status_by_code.get(exc.code, 400), str(exc), code=exc.code)


def _summary_payload(summary: OutboxEntrySummary) -> dict[str, Any]:
    return asdict(summary)


def _jobs(request: Request) -> JobManager | None:
    return getattr(request.app.state, "jobs", None)


def _job_snapshots(request: Request) -> list[dict[str, Any]]:
    mgr = _jobs(request)
    if mgr is None:
        return []
    return [dict(snap) for snap in mgr.recent_snapshots(limit=10)]


def _bundle_registry_unlocked(request: Request) -> dict[str, str]:
    """Initialize registry while the caller holds ``_BUNDLES_LOCK``."""
    registry = getattr(request.app.state, "diagnostics_bundles", None)
    if not isinstance(registry, dict):
        registry = {}
        request.app.state.diagnostics_bundles = registry
    return registry


def _bundle_registry(request: Request) -> dict[str, str]:
    with _BUNDLES_LOCK:
        return _bundle_registry_unlocked(request)


def _register_bundle(request: Request, filename: str, directory: Path) -> None:
    with _BUNDLES_LOCK:
        _bundle_registry_unlocked(request)[filename] = str(directory)


def _load_project(
    request: Request, path: str | None
) -> tuple[EpisodeProject | None, UnopenedEpisode | None]:
    """The opened episode, or what is known about one that will not open (no counts are read from it)."""
    raw = (path or "").strip()
    served = getattr(request.app.state, "served_project", None)
    if not raw:
        if served is None:
            return None, None
        raw = str(served)
    try:
        project_path = resolve_project(raw, request)
    except HTTPException as exc:
        if (
            exc.status_code != 404
            or (exc.headers or {}).get(ERROR_CODE_HEADER) != PROJECT_NOT_FOUND_CODE
            or served is None
            or Path(raw).expanduser().resolve() != Path(served).resolve()
        ):
            raise
        return None, _unopened(EpisodeOpenCode.NOT_FOUND, Path(raw).expanduser().resolve())
    try:
        return ProjectWorkspace.open(project_path).project, None
    except Exception as exc:
        # The export exists for the day the episode is broken, so whatever stopped the open
        # (a damaged history index, a file the app may not read, a lock held elsewhere) still
        # gets a bundle with no project counts (its job messages and logs are sanitized as always).
        # Only a fixed code is kept.
        return None, _unopened(_failure_code(exc), project_path, exc)


def _failure_code(exc: Exception) -> EpisodeOpenCode:
    if isinstance(exc, Timeout | TranscriptContextBusyError):
        return EpisodeOpenCode.BUSY
    code = getattr(exc, "code", None)
    if not isinstance(code, str):
        return EpisodeOpenCode.FAILED
    try:
        return EpisodeOpenCode(code)
    except ValueError:
        return EpisodeOpenCode.FAILED


def _unopened(
    code: EpisodeOpenCode, project_file: Path, exc: Exception | None = None
) -> UnopenedEpisode:
    # The exception's class and the code only: its message can hold the episode's own words.
    cause = type(exc).__name__ if exc is not None else "none"
    log.warning("diagnostics bundle for an episode that did not open (%s, %s)", cause, code)
    return UnopenedEpisode(code=code, workspace=project_file.parent)


@router.get("/api/diagnostics", response_model=DiagnosticsMetaResponse)
def diagnostics_meta(request: Request) -> dict[str, Any]:
    metadata = runtime_distribution_metadata()
    try:
        report_relay_url()
        report_available = True
    except ValueError:
        report_available = False
    try:
        pending_reports_count = _outbox_service(request).pending_count()
    except OutboxError:
        pending_reports_count = 0
    return {
        "report_available": report_available,
        "pending_reports_count": pending_reports_count,
        "support_url": metadata.support_url,
        "privacy_url": metadata.privacy_url,
        "repository_url": metadata.repository_url,
        "release_manifest_url": metadata.release_manifest_url,
    }


@router.post("/api/diagnostics/bundle", response_model=DiagnosticsBundleResponse)
def create_diagnostics_bundle(
    body: DiagnosticsBundleRequest,
    request: Request,
) -> dict[str, Any]:
    out_dir = default_bundle_dir()
    project, unopened = _load_project(request, body.path)
    try:
        report = DiagnosticsService().build_bundle(
            project,
            out_dir=out_dir,
            job_snapshots=_job_snapshots(request),
            unopened=unopened,
        )
    except OSError:
        log.exception("diagnostics bundle write failed")
        raise coded_http_error(
            400, "could not write diagnostics bundle", code="bundle_write_failed"
        ) from None
    except RuntimeError as exc:
        raise coded_exception_error(500, exc, code="bundle_build_failed") from exc
    preview = preview_bundle(report.path)
    _register_bundle(request, report.filename, report.path.parent)
    return {
        "files": list(preview.files),
        "app_version": preview.app_version,
        "created_at": preview.created_at,
        "path": str(report.path),
        "filename": report.filename,
        "support_url": report.support_url,
        "size_bytes": report.size_bytes,
    }


@router.get("/api/diagnostics/bundle/{name}")
def download_diagnostics_bundle(
    name: str,
    request: Request,
) -> FileResponse:
    if not is_allowed_bundle_name(name):
        raise coded_http_error(400, "invalid bundle filename", code="bundle_filename_invalid")
    registered = _bundle_registry(request).get(name)
    if not registered:
        raise coded_http_error(404, "bundle not found", code="bundle_not_found")
    path = resolve_bundle_file(name, extra_dirs=[Path(registered)])
    if path is None:
        raise coded_http_error(404, "bundle not found", code="bundle_not_found")
    try:
        size = path.stat().st_size
    except OSError:
        raise coded_http_error(404, "bundle not found", code="bundle_not_found") from None
    if size > MAX_BUNDLE_BYTES:
        raise coded_http_error(404, "bundle not found", code="bundle_not_found")
    return FileResponse(
        path,
        media_type="application/zip",
        filename=name,
        headers={"Cache-Control": "no-store"},
    )


def _submission_http_error(exc: ReportSubmissionError) -> HTTPException:
    status_by_code = {
        "report_idempotency_conflict": 409,
        "report_idempotency_expired": 410,
        "report_relay_rate_limited": 429,
        "report_submission_ambiguous": 504,
        "report_submit_rejected": 400,
        "report_description_length": 400,
        "report_bundle_too_large": 400,
        "report_relay_not_configured": 502,
        "report_relay_not_https": 502,
        "report_relay_unavailable": 502,
        "report_relay_response_invalid": 502,
        "report_relay_status_url_invalid": 502,
    }
    status_code = status_by_code.get(
        exc.code, 504 if exc.outcome == "ambiguous" else (400 if exc.outcome == "terminal" else 502)
    )
    headers = (
        {"Retry-After": str(int(max(1.0, exc.retry_after)))}
        if exc.retry_after is not None and exc.retry_after > 0
        else None
    )
    return coded_http_error(status_code, str(exc), code=exc.code, headers=headers)


@router.post("/api/diagnostics/submit", response_model=DiagnosticsSubmitResponse)
def submit_diagnostics_report(
    body: DiagnosticsSubmitRequest,
    request: Request,
) -> SubmitBundleResult:
    if not body.consent:
        raise coded_http_error(
            400, "public upload consent is required", code="report_consent_required"
        )
    if not is_allowed_bundle_name(body.filename):
        raise coded_http_error(400, "invalid bundle filename", code="bundle_filename_invalid")
    directory = _bundle_registry(request).get(body.filename)
    if not directory:
        raise coded_http_error(404, "bundle not found", code="bundle_not_found")
    path = resolve_bundle_file(body.filename, extra_dirs=[Path(directory)])
    if path is None:
        raise coded_http_error(404, "bundle not found", code="bundle_not_found")
    try:
        result = submit_bundle(path, description=body.description)
        statuses: set[str] = getattr(request.app.state, "diagnostics_report_statuses", set())
        status_url = result.get("status_url")
        if isinstance(status_url, str):
            statuses.add(status_url)
        request.app.state.diagnostics_report_statuses = statuses
        return result
    except ReportSubmissionError as exc:
        raise _submission_http_error(exc) from exc
    except ValueError as exc:
        raise coded_exception_error(400, exc, code="report_submit_invalid") from exc
    except (OSError, httpx.HTTPError):
        log.exception("diagnostics report forwarding failed")
        raise coded_http_error(
            502,
            "report relay unavailable; use the download fallback",
            code="report_relay_unavailable",
        ) from None


@router.get("/api/diagnostics/report-status", response_model=DiagnosticsReportStatusResponse)
def diagnostics_report_status(
    request: Request,
    url: str,
) -> ReportStatusResult:
    statuses: set[str] = getattr(request.app.state, "diagnostics_report_statuses", set())
    if (
        url not in statuses
        and not is_known_report_status_url(url)
        and not _outbox_service(request).is_known_status_url(url)
    ):
        raise coded_http_error(404, "report not found", code="report_not_found")
    try:
        return get_report_status(url)
    except (ValueError, httpx.HTTPError):
        raise coded_http_error(
            502, "report status unavailable", code="report_status_unavailable"
        ) from None


@router.get("/api/diagnostics/outbox", response_model=DiagnosticsOutboxListResponse)
def list_diagnostics_outbox(request: Request) -> dict[str, Any]:
    try:
        snapshot = _outbox_service(request).list_entries()
    except OutboxError as exc:
        raise _outbox_http_error(exc) from exc
    return {
        "entries": [_summary_payload(entry) for entry in snapshot.entries],
        "pending_count": snapshot.pending_count,
    }


@router.post("/api/diagnostics/outbox", response_model=DiagnosticsOutboxEntryResponse)
def enqueue_diagnostics_outbox(
    body: DiagnosticsOutboxEnqueueRequest,
    request: Request,
) -> dict[str, Any]:
    if not body.consent or not body.deferred_consent:
        raise coded_http_error(
            400,
            "explicit consent is required to save a report for sending later",
            code="report_consent_required",
        )
    if not is_allowed_bundle_name(body.filename):
        raise coded_http_error(400, "invalid bundle filename", code="bundle_filename_invalid")
    directory = _bundle_registry(request).get(body.filename)
    if not directory:
        raise coded_http_error(404, "bundle not found", code="bundle_not_found")
    path = resolve_bundle_file(body.filename, extra_dirs=[Path(directory)])
    if path is None:
        raise coded_http_error(404, "bundle not found", code="bundle_not_found")
    try:
        summary = _outbox_service(request).enqueue(
            path,
            description=body.description,
            consent=body.consent,
            deferred_consent=body.deferred_consent,
        )
    except OutboxError as exc:
        raise _outbox_http_error(exc) from exc
    return _summary_payload(summary)


@router.post(
    "/api/diagnostics/outbox/{entry_id}/retry", response_model=DiagnosticsOutboxEntryResponse
)
def retry_diagnostics_outbox_entry(entry_id: str, request: Request) -> dict[str, Any]:
    try:
        summary = _outbox_service(request).retry_now(entry_id)
    except OutboxError as exc:
        raise _outbox_http_error(exc) from exc
    return _summary_payload(summary)


@router.post(
    "/api/diagnostics/outbox/{entry_id}/cancel", response_model=DiagnosticsOutboxEntryResponse
)
def cancel_diagnostics_outbox_entry(entry_id: str, request: Request) -> dict[str, Any]:
    try:
        summary = _outbox_service(request).cancel(entry_id)
    except OutboxError as exc:
        raise _outbox_http_error(exc) from exc
    return _summary_payload(summary)


@router.post(
    "/api/diagnostics/outbox/{entry_id}/discard-local",
    response_model=DiagnosticsOutboxEntryResponse,
)
def discard_diagnostics_outbox_local(entry_id: str, request: Request) -> dict[str, Any]:
    try:
        summary = _outbox_service(request).discard_local_payload(entry_id)
    except OutboxError as exc:
        raise _outbox_http_error(exc) from exc
    return _summary_payload(summary)


@router.delete("/api/diagnostics/outbox/{entry_id}", response_model=DiagnosticsOutboxDeleteResponse)
def delete_diagnostics_outbox_entry(entry_id: str, request: Request) -> dict[str, Any]:
    try:
        _outbox_service(request).delete_entry(entry_id)
    except OutboxError as exc:
        raise _outbox_http_error(exc) from exc
    return {"deleted": True, "id": entry_id}


@router.get("/api/diagnostics/outbox/{entry_id}/bundle")
def download_diagnostics_outbox_bundle(entry_id: str, request: Request) -> FileResponse:
    try:
        download = _outbox_service(request).bundle_download(entry_id)
    except OutboxError as exc:
        raise _outbox_http_error(exc) from exc
    return FileResponse(
        download.path,
        media_type="application/zip",
        filename=download.filename,
        headers={"Cache-Control": "no-store"},
    )
