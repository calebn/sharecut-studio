"""Host-only diagnostics bundle routes (never on the guest/share allowlist)."""

from __future__ import annotations

import logging
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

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
from podcast_mcp.services.jobs import JobManager
from podcast_mcp.services.support import (
    DiagnosticsBundleResult,
    DiagnosticsMetaResult,
    DiagnosticsOutboxService,
    DiagnosticsOutboxWorker,
    OutboxEntrySummary,
    OutboxError,
    ReportStatusResult,
    ReportSubmissionError,
    SubmitBundleResult,
    check_host_report_status,
    collect_diagnostics_meta,
    create_host_diagnostics_bundle,
    enqueue_host_diagnostics_outbox,
    resolve_registered_bundle_download,
    submit_host_diagnostics_report,
)
from podcast_mcp.util.coded_error import CodedValueError

router = APIRouter()
log = logging.getLogger(__name__)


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


def _coded_value_http_error(exc: CodedValueError) -> HTTPException:
    status_by_code = {
        "bundle_filename_invalid": 400,
        "bundle_not_found": 404,
        "report_consent_required": 400,
        "report_not_found": 404,
    }
    return coded_http_error(status_by_code.get(exc.code, 400), str(exc), code=exc.code)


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


def _summary_payload(summary: OutboxEntrySummary) -> dict[str, Any]:
    return asdict(summary)


def _jobs(request: Request) -> JobManager | None:
    return getattr(request.app.state, "jobs", None)


def _served_project(request: Request) -> Path | None:
    served = getattr(request.app.state, "served_project", None)
    return Path(served) if served is not None else None


def _resolve_diagnostics_path(request: Request, served: Path | None, raw: str) -> Path | None:
    try:
        return resolve_project(raw, request)
    except HTTPException as exc:
        if (
            exc.status_code != 404
            or (exc.headers or {}).get(ERROR_CODE_HEADER) != PROJECT_NOT_FOUND_CODE
            or served is None
            or Path(raw).expanduser().resolve() != served.resolve()
        ):
            raise
        return None


@router.get("/api/diagnostics", response_model=DiagnosticsMetaResponse)
def diagnostics_meta(request: Request) -> DiagnosticsMetaResult:
    return collect_diagnostics_meta(_outbox_service(request))


@router.post("/api/diagnostics/bundle", response_model=DiagnosticsBundleResponse)
def create_diagnostics_bundle(
    body: DiagnosticsBundleRequest,
    request: Request,
) -> DiagnosticsBundleResult:
    served = _served_project(request)
    try:
        return create_host_diagnostics_bundle(
            state=request.app.state,
            raw_path=body.path,
            served_project=served,
            resolve_path=lambda raw: _resolve_diagnostics_path(request, served, raw),
            jobs=_jobs(request),
        )
    except OSError:
        log.exception("diagnostics bundle write failed")
        raise coded_http_error(
            400, "could not write diagnostics bundle", code="bundle_write_failed"
        ) from None
    except RuntimeError as exc:
        raise coded_exception_error(500, exc, code="bundle_build_failed") from exc


@router.get("/api/diagnostics/bundle/{name}")
def download_diagnostics_bundle(
    name: str,
    request: Request,
) -> FileResponse:
    try:
        path = resolve_registered_bundle_download(request.app.state, name)
    except CodedValueError as exc:
        raise _coded_value_http_error(exc) from exc
    return FileResponse(
        path,
        media_type="application/zip",
        filename=name,
        headers={"Cache-Control": "no-store"},
    )


@router.post("/api/diagnostics/submit", response_model=DiagnosticsSubmitResponse)
def submit_diagnostics_report(
    body: DiagnosticsSubmitRequest,
    request: Request,
) -> SubmitBundleResult:
    try:
        return submit_host_diagnostics_report(
            state=request.app.state,
            filename=body.filename,
            description=body.description,
            consent=body.consent,
        )
    except ReportSubmissionError as exc:
        raise _submission_http_error(exc) from exc
    except CodedValueError as exc:
        raise _coded_value_http_error(exc) from exc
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
    try:
        return check_host_report_status(
            state=request.app.state,
            outbox=_outbox_service(request),
            url=url,
        )
    except CodedValueError as exc:
        raise _coded_value_http_error(exc) from exc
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
    try:
        summary = enqueue_host_diagnostics_outbox(
            state=request.app.state,
            outbox=_outbox_service(request),
            filename=body.filename,
            description=body.description,
            consent=body.consent,
            deferred_consent=body.deferred_consent,
        )
    except CodedValueError as exc:
        raise _coded_value_http_error(exc) from exc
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
