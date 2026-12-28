"""Host diagnostics session orchestration, bundle lookup, and unopened-episode handling."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, MutableMapping
from pathlib import Path
from typing import Any

from filelock import Timeout

from podcast_mcp.config.distribution import runtime_distribution_metadata
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs import JobManager, JobSnapshot
from podcast_mcp.services.media import TranscriptContextBusyError
from podcast_mcp.services.support.diagnostics import (
    MAX_BUNDLE_BYTES,
    DiagnosticsService,
    EpisodeOpenCode,
    UnopenedEpisode,
    default_bundle_dir,
    is_allowed_bundle_name,
    resolve_bundle_file,
)
from podcast_mcp.services.support.diagnostics_outbox import (
    DiagnosticsOutboxService,
    OutboxEntrySummary,
    OutboxError,
)
from podcast_mcp.services.support.report_submission import (
    ReportStatusResult,
    SubmitBundleResult,
    get_report_status,
    is_known_report_status_url,
    preview_bundle,
    report_relay_url,
    submit_bundle,
)
from podcast_mcp.services.support.results import (
    DiagnosticsBundleResult,
    DiagnosticsMetaResult,
)
from podcast_mcp.util.coded_error import CodedValueError

log = logging.getLogger(__name__)
_BUNDLES_LOCK = threading.Lock()


def _bundle_registry_unlocked(state: object) -> MutableMapping[str, str]:
    """Initialize bundle registry while the caller holds ``_BUNDLES_LOCK``."""
    registry = getattr(state, "diagnostics_bundles", None)
    if not isinstance(registry, dict):
        registry = {}
        state.diagnostics_bundles = registry  # type: ignore[attr-defined]
    return registry


def bundle_registry(state: object) -> MutableMapping[str, str]:
    """Return the host state's registered bundle map, initializing it thread-safely."""
    with _BUNDLES_LOCK:
        return _bundle_registry_unlocked(state)


def register_bundle(state: object, filename: str, directory: Path) -> None:
    """Record a generated diagnostics bundle directory on host state."""
    with _BUNDLES_LOCK:
        _bundle_registry_unlocked(state)[filename] = str(directory)


def resolve_registered_bundle(
    state: object,
    filename: str,
    *,
    max_bytes: int | None = None,
) -> Path:
    """Validate *filename*, verify its host registration, and resolve its zip path."""
    if not is_allowed_bundle_name(filename):
        raise CodedValueError("invalid bundle filename", code="bundle_filename_invalid")
    directory = bundle_registry(state).get(filename)
    if not directory:
        raise CodedValueError("bundle not found", code="bundle_not_found")
    path = resolve_bundle_file(filename, extra_dirs=[Path(directory)])
    if path is None:
        raise CodedValueError("bundle not found", code="bundle_not_found")
    if max_bytes is not None:
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise CodedValueError("bundle not found", code="bundle_not_found") from exc
        if size > max_bytes:
            raise CodedValueError("bundle not found", code="bundle_not_found")
    return path


def collect_job_snapshots(jobs: JobManager | None) -> list[JobSnapshot]:
    """Return recent job snapshots for diagnostics bundles when a job manager exists."""
    if jobs is None:
        return []
    return list(jobs.recent_snapshots(limit=10))


def classify_episode_open_failure(exc: Exception) -> EpisodeOpenCode:
    """Map an episode-open exception onto a fixed, privacy-safe ``EpisodeOpenCode``."""
    if isinstance(exc, Timeout | TranscriptContextBusyError):
        return EpisodeOpenCode.BUSY
    code = getattr(exc, "code", None)
    if not isinstance(code, str):
        return EpisodeOpenCode.FAILED
    try:
        return EpisodeOpenCode(code)
    except ValueError:
        return EpisodeOpenCode.FAILED


def build_unopened_episode(
    code: EpisodeOpenCode,
    project_file: Path,
    exc: Exception | None = None,
) -> UnopenedEpisode:
    """Build an ``UnopenedEpisode`` record and log only the exception class and code."""
    # The exception's class and the code only: its message can hold the episode's own words.
    cause = type(exc).__name__ if exc is not None else "none"
    log.warning("diagnostics bundle for an episode that did not open (%s, %s)", cause, code)
    return UnopenedEpisode(code=code, workspace=project_file.parent)


def load_diagnostics_episode(
    raw_path: str | None,
    *,
    served_project: Path | None,
    resolve_path: Callable[[str], Path | None],
) -> tuple[EpisodeProject | None, UnopenedEpisode | None]:
    """Return the opened episode, or redacted failure metadata when opening fails."""
    raw = (raw_path or "").strip()
    if not raw:
        if served_project is None:
            return None, None
        raw = str(served_project)
    project_path = resolve_path(raw)
    if project_path is None:
        return None, build_unopened_episode(
            EpisodeOpenCode.NOT_FOUND, Path(raw).expanduser().resolve()
        )
    try:
        return ProjectWorkspace.open(project_path).project, None
    except Exception as exc:
        # The export exists for the day the episode is broken, so whatever stopped the open
        # (a damaged history index, a file the app may not read, a lock held elsewhere) still
        # gets a bundle with no project counts (its job messages and logs are sanitized as always).
        # Only a fixed code is kept.
        code = classify_episode_open_failure(exc)
        log.warning(
            "diagnostics bundle for an episode that did not open (%s, %s)",
            type(exc).__name__,
            code,
        )
        return None, UnopenedEpisode(code=code, workspace=project_path.parent)


def collect_diagnostics_meta(outbox: DiagnosticsOutboxService) -> DiagnosticsMetaResult:
    """Collect distribution metadata, relay availability, and pending outbox count."""
    metadata = runtime_distribution_metadata()
    try:
        report_relay_url()
        report_available = True
    except ValueError:
        report_available = False
    try:
        pending_reports_count = outbox.pending_count()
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


def create_host_diagnostics_bundle(
    *,
    state: object,
    raw_path: str | None,
    served_project: Path | None,
    resolve_path: Callable[[str], Path | None],
    jobs: JobManager | None,
    out_dir: Path | None = None,
) -> DiagnosticsBundleResult:
    """Build, register, and preview a sanitized diagnostics zip bundle."""
    target_dir = out_dir if out_dir is not None else default_bundle_dir()
    project, unopened = load_diagnostics_episode(
        raw_path,
        served_project=served_project,
        resolve_path=resolve_path,
    )
    snapshots: list[dict[str, Any]] = [dict(snap) for snap in collect_job_snapshots(jobs)]
    report = DiagnosticsService().build_bundle(
        project,
        out_dir=target_dir,
        job_snapshots=snapshots,
        unopened=unopened,
    )
    preview = preview_bundle(report.path)
    register_bundle(state, report.filename, report.path.parent)
    return {
        "files": list(preview.files),
        "app_version": preview.app_version,
        "created_at": preview.created_at,
        "path": str(report.path),
        "filename": report.filename,
        "support_url": report.support_url,
        "size_bytes": report.size_bytes,
    }


def resolve_registered_bundle_download(state: object, filename: str) -> Path:
    """Resolve a registered bundle path and enforce the maximum bundle download cap."""
    return resolve_registered_bundle(state, filename, max_bytes=MAX_BUNDLE_BYTES)


def _record_status_url(state: object, status_url: object) -> None:
    statuses = getattr(state, "diagnostics_report_statuses", None)
    if not isinstance(statuses, set):
        statuses = set()
    if isinstance(status_url, str):
        statuses.add(status_url)
    state.diagnostics_report_statuses = statuses  # type: ignore[attr-defined]


def submit_host_diagnostics_report(
    *,
    state: object,
    filename: str,
    description: str,
    consent: bool,
) -> SubmitBundleResult:
    """Validate upload consent, resolve the registered bundle, and submit it."""
    if not consent:
        raise CodedValueError("public upload consent is required", code="report_consent_required")
    path = resolve_registered_bundle(state, filename)
    result = submit_bundle(path, description=description)
    _record_status_url(state, result.get("status_url"))
    return result


def check_host_report_status(
    *,
    state: object,
    outbox: DiagnosticsOutboxService,
    url: str,
) -> ReportStatusResult:
    """Authorize a known report status URL and fetch its live publication status."""
    statuses: set[str] = getattr(state, "diagnostics_report_statuses", set())
    if (
        url not in statuses
        and not is_known_report_status_url(url)
        and not outbox.is_known_status_url(url)
    ):
        raise CodedValueError("report not found", code="report_not_found")
    return get_report_status(url)


def enqueue_host_diagnostics_outbox(
    *,
    state: object,
    outbox: DiagnosticsOutboxService,
    filename: str,
    description: str,
    consent: bool,
    deferred_consent: bool,
) -> OutboxEntrySummary:
    """Validate deferred-upload consent, resolve the registered bundle, and enqueue it."""
    if not consent or not deferred_consent:
        raise CodedValueError(
            "explicit consent is required to save a report for sending later",
            code="report_consent_required",
        )
    path = resolve_registered_bundle(state, filename)
    return outbox.enqueue(
        path,
        description=description,
        consent=consent,
        deferred_consent=deferred_consent,
    )
