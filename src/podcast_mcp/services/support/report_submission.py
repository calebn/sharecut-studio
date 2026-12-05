"""Host-only forwarding of a user-approved, registered diagnostics bundle."""

from __future__ import annotations

import base64
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import httpx

from podcast_mcp import settings
from podcast_mcp.services.support.results import ReportStatusResult, SubmitBundleResult
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.diagnostics_bundle_contract import (
    IDEMPOTENCY_TOMBSTONE_DAYS,
    REPORT_RETENTION_DAYS,
    VALID_REPORT_STATUSES,
    BundlePreview,
    canonical_report_payload_digest,
    generate_idempotency_key,
    is_valid_idempotency_key,
    is_valid_support_reference,
    validate_diagnostics_bundle,
)
from podcast_mcp.util.file_locks import hold_shared_file_lock

log = logging.getLogger(__name__)

SubmissionOutcome = Literal["retryable", "terminal", "ambiguous"]
_LEDGER_FILENAME = "diagnostics_submissions.json"
_LEDGER_LOCK_NAME = ".diagnostics_submissions.lock"
_MAX_LEDGER_ENTRIES = 50
_LEDGER_TTL_SECONDS = (REPORT_RETENTION_DAYS + IDEMPOTENCY_TOMBSTONE_DAYS) * 86400
_RETENTION_SECONDS = REPORT_RETENTION_DAYS * 86400
_LEDGER_LOCK_TIMEOUT_SEC = 10.0


class ReportSubmissionError(CodedValueError):
    """Typed diagnostics submission failure with retry/recovery classification."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        outcome: SubmissionOutcome,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message, code=code)
        self.outcome = outcome
        self.retry_after = retry_after


@dataclass(frozen=True)
class RelayCapabilities:
    intake_version: int
    idempotent_intake: bool
    support_reference: bool
    retention_days: int
    idempotency_tombstone_days: int


@dataclass(frozen=True)
class ReportReceipt:
    """Normalized submission receipt returned by the diagnostics relay."""

    status: str
    status_url: str
    support_reference: str | None
    issue_url: str | None


@dataclass(frozen=True)
class ReportStatusUpdate:
    """Validated read-only status returned by the diagnostics relay."""

    status: str
    issue_url: str | None
    support_reference: str | None


@dataclass(frozen=True)
class _LedgerEntry:
    """Typed view over a persisted diagnostics submission ledger record."""

    relay_url: str
    payload_digest: str
    created_at: float
    idempotency_key: str | None
    relay_supports_idempotency: bool
    state: str | None
    status_url: str | None
    support_reference: str | None
    status: str | None
    issue_url: str | None
    raw: dict[str, Any]


@dataclass(frozen=True)
class _LedgerDecision:
    receipt: ReportReceipt | None = None
    idempotency_key: str | None = None
    relay_supports_idempotency: bool = False
    needs_probe: bool = False


def _parse_retry_after(header: str | None) -> float | None:
    if header is None:
        return None
    try:
        value = float(header.strip())
    except ValueError:
        return None
    return value if value >= 0 else None


def _read_bundle(path: Path) -> bytes:
    from podcast_mcp.util.diagnostics_bundle_contract import MAX_BUNDLE_BYTES

    with path.open("rb") as source:
        data = source.read(MAX_BUNDLE_BYTES + 1)
    if len(data) > MAX_BUNDLE_BYTES:
        raise CodedValueError(
            "diagnostics bundle must be at most 5 MiB", code="report_bundle_too_large"
        )
    return data


def preview_bundle(path: Path) -> BundlePreview:
    return validate_diagnostics_bundle(_read_bundle(path))


def report_relay_url() -> str:
    url = settings.text("PODCAST_REPORT_RELAY_URL").rstrip("/")
    parsed = urlparse(url)
    if (
        not url
        or parsed.path
        or parsed.query
        or parsed.fragment
        or parsed.username
        or parsed.password
    ):
        raise CodedValueError("report relay is not configured", code="report_relay_not_configured")
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    ):
        raise CodedValueError("report relay must use HTTPS", code="report_relay_not_https")
    return url


def _config_dir() -> Path:
    configured = settings.text("PODCAST_CONFIG_DIR")
    if configured:
        return Path(configured).expanduser()
    return host_platform.data_roots().config


def _submission_ledger_path() -> Path:
    return _config_dir() / _LEDGER_FILENAME


def _submission_ledger_lock_path(ledger_path: Path) -> Path:
    return ledger_path.with_name(_LEDGER_LOCK_NAME)


def _prune_entries(entries: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    cutoff = now - _LEDGER_TTL_SECONDS
    valid = [
        entry
        for entry in entries
        if isinstance(entry, dict)
        and isinstance(entry.get("relay_url"), str)
        and isinstance(entry.get("payload_digest"), str)
        and isinstance(entry.get("created_at"), (int, float))
        and float(entry["created_at"]) >= cutoff
    ]
    valid.sort(key=lambda item: float(item["created_at"]), reverse=True)
    return valid[:_MAX_LEDGER_ENTRIES]


def _read_ledger_entries_unlocked(ledger_path: Path, now: float) -> list[dict[str, Any]]:
    try:
        raw = load_json_object(ledger_path)
    except ValueError:
        log.warning("diagnostics submissions ledger unreadable; starting fresh")
        return []
    if raw is None:
        return []
    entries = raw.get("entries")
    if not isinstance(entries, list):
        return []
    return _prune_entries(entries, now)


def _write_ledger_entries_unlocked(
    ledger_path: Path, entries: list[dict[str, Any]], now: float
) -> None:
    pruned = _prune_entries(entries, now)
    write_json_atomic(
        ledger_path,
        {"version": 1, "entries": pruned},
        mode=0o600,
        creation_mode=0o600,
    )


def _find_matching_entry(
    entries: list[dict[str, Any]], *, relay_url: str, payload_digest: str
) -> _LedgerEntry | None:
    for entry in entries:
        if entry.get("relay_url") == relay_url and entry.get("payload_digest") == payload_digest:
            return _LedgerEntry(
                relay_url=str(entry["relay_url"]),
                payload_digest=str(entry["payload_digest"]),
                created_at=float(entry["created_at"]),
                idempotency_key=(
                    entry["idempotency_key"]
                    if isinstance(entry.get("idempotency_key"), str)
                    else None
                ),
                relay_supports_idempotency=bool(entry.get("relay_supports_idempotency")),
                state=entry["state"] if isinstance(entry.get("state"), str) else None,
                status_url=(
                    entry["status_url"] if isinstance(entry.get("status_url"), str) else None
                ),
                support_reference=(
                    entry["support_reference"]
                    if isinstance(entry.get("support_reference"), str)
                    else None
                ),
                status=entry["status"] if isinstance(entry.get("status"), str) else None,
                issue_url=entry["issue_url"] if isinstance(entry.get("issue_url"), str) else None,
                raw=entry,
            )
    return None


def _upsert_entry(entries: list[dict[str, Any]], record: dict[str, Any]) -> list[dict[str, Any]]:
    relay_url = record["relay_url"]
    payload_digest = record["payload_digest"]
    filtered = [
        entry
        for entry in entries
        if not (
            entry.get("relay_url") == relay_url and entry.get("payload_digest") == payload_digest
        )
    ]
    return [record, *filtered]


def _receipt_from_entry(entry: _LedgerEntry) -> ReportReceipt:
    status = (
        entry.status
        if entry.status is not None and entry.status in VALID_REPORT_STATUSES
        else "queued"
    )
    if entry.status_url is None:
        raise ReportSubmissionError(
            "saved submission receipt is missing a status URL",
            code="report_relay_response_invalid",
            outcome="ambiguous",
        )
    return ReportReceipt(
        status=status,
        status_url=entry.status_url,
        support_reference=entry.support_reference,
        issue_url=entry.issue_url,
    )


def _evaluate_existing_entry(existing: _LedgerEntry | None, *, now: float) -> _LedgerDecision:
    if existing is None or (now - existing.created_at) >= _LEDGER_TTL_SECONDS:
        return _LedgerDecision(needs_probe=True)
    if existing.state == "ambiguous" and not existing.relay_supports_idempotency:
        raise ReportSubmissionError(
            "previous submission could not be confirmed on a legacy relay",
            code="report_submission_ambiguous",
            outcome="ambiguous",
        )
    if (
        existing.state in {"pending_post", "ambiguous"}
        and existing.relay_supports_idempotency
        and existing.idempotency_key is not None
        and is_valid_idempotency_key(existing.idempotency_key)
    ):
        return _LedgerDecision(
            idempotency_key=existing.idempotency_key,
            relay_supports_idempotency=True,
        )
    if (now - existing.created_at) >= _RETENTION_SECONDS:
        return _LedgerDecision(needs_probe=True)
    if existing.state == "accepted" and existing.status_url is not None:
        return _LedgerDecision(receipt=_receipt_from_entry(existing))
    return _LedgerDecision(needs_probe=True)


def _report_id_segment(status_url: str, relay_url: str) -> str:
    prefix = f"{relay_url}/api/reports/"
    return status_url.removeprefix(prefix).split("/", 1)[0].split("?", 1)[0]


def _validate_support_reference_field(
    value: object, *, report_id: str, idempotency_key: str | None = None
) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not is_valid_support_reference(value):
        raise ReportSubmissionError(
            "report relay returned an invalid response",
            code="report_relay_response_invalid",
            outcome="ambiguous",
        )
    if value == report_id or (idempotency_key is not None and value == idempotency_key):
        raise ReportSubmissionError(
            "report relay returned an invalid response",
            code="report_relay_response_invalid",
            outcome="ambiguous",
        )
    return value


def _validate_issue_url(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.startswith("https://github.com/"):
        raise ReportSubmissionError(
            "report relay returned an invalid response",
            code="report_relay_response_invalid",
            outcome="ambiguous",
        )
    return value


def get_relay_capabilities(url: str, *, client: httpx.Client | None = None) -> RelayCapabilities:
    """Probe the relay's diagnostics intake capabilities (404/legacy falls back cleanly)."""
    base_url = url.rstrip("/")
    try:
        if client is not None:
            response = client.get(f"{base_url}/api/reports/capabilities")
        else:
            with httpx.Client(timeout=10.0, follow_redirects=False) as temp_client:
                response = temp_client.get(f"{base_url}/api/reports/capabilities")
    except (OSError, httpx.HTTPError) as exc:
        raise ReportSubmissionError(
            "report relay unavailable; use the download fallback",
            code="report_relay_unavailable",
            outcome="retryable",
        ) from exc

    if response.status_code == 404:
        return RelayCapabilities(
            intake_version=1,
            idempotent_intake=False,
            support_reference=False,
            retention_days=REPORT_RETENTION_DAYS,
            idempotency_tombstone_days=0,
        )
    if response.status_code == 429:
        raise ReportSubmissionError(
            "report relay rate limited; try again later",
            code="report_relay_rate_limited",
            outcome="retryable",
            retry_after=_parse_retry_after(response.headers.get("Retry-After")),
        )
    if response.status_code >= 500 or response.status_code >= 400:
        raise ReportSubmissionError(
            "report relay unavailable; use the download fallback",
            code="report_relay_unavailable",
            outcome="retryable",
            retry_after=_parse_retry_after(response.headers.get("Retry-After")),
        )
    try:
        payload = response.json()
    except ValueError:
        return RelayCapabilities(
            intake_version=1,
            idempotent_intake=False,
            support_reference=False,
            retention_days=REPORT_RETENTION_DAYS,
            idempotency_tombstone_days=0,
        )
    if not isinstance(payload, dict) or payload.get("idempotent_intake") is not True:
        return RelayCapabilities(
            intake_version=1,
            idempotent_intake=False,
            support_reference=False,
            retention_days=REPORT_RETENTION_DAYS,
            idempotency_tombstone_days=0,
        )
    intake_version = payload.get("intake_version")
    return RelayCapabilities(
        intake_version=intake_version if isinstance(intake_version, int) else 2,
        idempotent_intake=True,
        support_reference=bool(payload.get("support_reference")),
        retention_days=(
            payload["retention_days"]
            if isinstance(payload.get("retention_days"), int)
            else REPORT_RETENTION_DAYS
        ),
        idempotency_tombstone_days=(
            payload["idempotency_tombstone_days"]
            if isinstance(payload.get("idempotency_tombstone_days"), int)
            else IDEMPOTENCY_TOMBSTONE_DAYS
        ),
    )


def _update_ledger_state(
    ledger_path: Path,
    lock_path: Path,
    *,
    relay_url: str,
    payload_digest: str,
    state: str,
    status_url: str | None = None,
    support_reference: str | None = None,
    status: str | None = None,
    issue_url: str | None = None,
) -> None:
    now = time.time()
    with hold_shared_file_lock(lock_path, timeout=_LEDGER_LOCK_TIMEOUT_SEC):
        entries = _read_ledger_entries_unlocked(ledger_path, now)
        existing = _find_matching_entry(entries, relay_url=relay_url, payload_digest=payload_digest)
        if existing is None:
            return
        updated = {
            **existing.raw,
            "state": state,
            "status_url": status_url if status_url is not None else existing.status_url,
            "support_reference": (
                support_reference if support_reference is not None else existing.support_reference
            ),
            "status": status if status is not None else existing.status,
            "issue_url": issue_url if issue_url is not None else existing.issue_url,
        }
        _write_ledger_entries_unlocked(ledger_path, _upsert_entry(entries, updated), now)


def _map_http_failure(response: httpx.Response) -> ReportSubmissionError:
    code_status = response.status_code
    retry_after = _parse_retry_after(response.headers.get("Retry-After"))
    if code_status == 409:
        return ReportSubmissionError(
            "idempotency key already used with a different report",
            code="report_idempotency_conflict",
            outcome="terminal",
        )
    if code_status == 410:
        return ReportSubmissionError(
            "submission key expired",
            code="report_idempotency_expired",
            outcome="terminal",
        )
    if code_status == 429:
        return ReportSubmissionError(
            "report relay rate limited; try again later",
            code="report_relay_rate_limited",
            outcome="retryable",
            retry_after=retry_after,
        )
    if code_status in {400, 413, 422} or (400 <= code_status < 500):
        return ReportSubmissionError(
            "report submission was rejected",
            code="report_submit_rejected",
            outcome="terminal",
        )
    return ReportSubmissionError(
        "report relay unavailable; use the download fallback",
        code="report_relay_unavailable",
        outcome="retryable",
        retry_after=retry_after,
    )


def _parse_submit_success(
    response: httpx.Response, *, relay_url: str, idempotency_key: str | None
) -> ReportReceipt:
    try:
        result = response.json()
    except ValueError as exc:
        raise ReportSubmissionError(
            "report relay returned an invalid response",
            code="report_relay_response_invalid",
            outcome="ambiguous",
        ) from exc
    if not isinstance(result, dict):
        raise ReportSubmissionError(
            "report relay returned an invalid response",
            code="report_relay_response_invalid",
            outcome="ambiguous",
        )
    status = result.get("status")
    status_url = result.get("status_url")
    if (
        not isinstance(status, str)
        or status not in VALID_REPORT_STATUSES
        or not isinstance(status_url, str)
    ):
        raise ReportSubmissionError(
            "report relay returned an invalid response",
            code="report_relay_response_invalid",
            outcome="ambiguous",
        )
    if not status_url.startswith(f"{relay_url}/api/reports/"):
        raise ReportSubmissionError(
            "report relay returned an invalid status URL",
            code="report_relay_status_url_invalid",
            outcome="ambiguous",
        )
    report_id = _report_id_segment(status_url, relay_url)
    support_reference = _validate_support_reference_field(
        result.get("support_reference"),
        report_id=report_id,
        idempotency_key=idempotency_key,
    )
    issue_url = _validate_issue_url(result.get("issue_url"))
    return ReportReceipt(
        status=status,
        status_url=status_url,
        support_reference=support_reference,
        issue_url=issue_url,
    )


def _send_submit_post(
    *,
    relay_url: str,
    stripped_description: str,
    encoded_bundle: str,
    idempotency_key: str | None,
) -> httpx.Response:
    body: dict[str, Any] = {
        "description": stripped_description,
        "bundle": encoded_bundle,
        "consent": True,
    }
    if idempotency_key is not None:
        body["idempotency_key"] = idempotency_key
    with httpx.Client(timeout=30.0, follow_redirects=False) as client:
        return client.post(f"{relay_url}/api/reports", json=body)


def send_diagnostics_report_attempt(
    *,
    relay_url: str,
    description: str,
    bundle_bytes: bytes,
    idempotency_key: str,
) -> ReportReceipt:
    """Send one idempotent diagnostics POST attempt and classify the response."""
    encoded_bundle = base64.b64encode(bundle_bytes).decode("ascii")
    try:
        response = _send_submit_post(
            relay_url=relay_url.rstrip("/"),
            stripped_description=description.strip(),
            encoded_bundle=encoded_bundle,
            idempotency_key=idempotency_key,
        )
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        raise ReportSubmissionError(
            "report relay unavailable; use the download fallback",
            code="report_relay_unavailable",
            outcome="retryable",
        ) from exc
    except (OSError, httpx.HTTPError) as exc:
        raise ReportSubmissionError(
            "submission outcome could not be confirmed",
            code="report_submission_ambiguous",
            outcome="ambiguous",
        ) from exc
    if response.status_code != 200:
        raise _map_http_failure(response)
    return _parse_submit_success(
        response,
        relay_url=relay_url.rstrip("/"),
        idempotency_key=idempotency_key,
    )


def _submit_bundle_receipt(
    path: Path, *, description: str, allow_recovery_retry: bool
) -> ReportReceipt:
    url = report_relay_url()
    stripped = description.strip()
    if not 10 <= len(stripped) <= 4000:
        raise CodedValueError(
            "description must be 10-4000 characters", code="report_description_length"
        )
    data = _read_bundle(path)
    validate_diagnostics_bundle(data)
    payload_digest = canonical_report_payload_digest(stripped, data)
    ledger_path = _submission_ledger_path()
    lock_path = _submission_ledger_lock_path(ledger_path)

    now = time.time()
    with hold_shared_file_lock(lock_path, timeout=_LEDGER_LOCK_TIMEOUT_SEC):
        entries = _read_ledger_entries_unlocked(ledger_path, now)
        decision = _evaluate_existing_entry(
            _find_matching_entry(entries, relay_url=url, payload_digest=payload_digest),
            now=now,
        )
    if decision.receipt is not None:
        return decision.receipt

    idempotency_key = decision.idempotency_key
    relay_supports_idempotency = decision.relay_supports_idempotency

    if decision.needs_probe:
        caps = get_relay_capabilities(url)
        candidate_key = generate_idempotency_key() if caps.idempotent_intake else None
        now = time.time()
        with hold_shared_file_lock(lock_path, timeout=_LEDGER_LOCK_TIMEOUT_SEC):
            entries = _read_ledger_entries_unlocked(ledger_path, now)
            rechecked = _evaluate_existing_entry(
                _find_matching_entry(entries, relay_url=url, payload_digest=payload_digest),
                now=now,
            )
            if rechecked.receipt is not None:
                return rechecked.receipt
            if not rechecked.needs_probe:
                idempotency_key = rechecked.idempotency_key
                relay_supports_idempotency = rechecked.relay_supports_idempotency
            else:
                idempotency_key = candidate_key
                relay_supports_idempotency = caps.idempotent_intake
                record = {
                    "relay_url": url,
                    "payload_digest": payload_digest,
                    "idempotency_key": idempotency_key,
                    "relay_supports_idempotency": relay_supports_idempotency,
                    "state": "pending_post",
                    "created_at": now,
                    "status_url": None,
                    "support_reference": None,
                    "status": None,
                    "issue_url": None,
                }
                _write_ledger_entries_unlocked(ledger_path, _upsert_entry(entries, record), now)

    encoded_bundle = base64.b64encode(data).decode("ascii")
    try:
        response = _send_submit_post(
            relay_url=url,
            stripped_description=stripped,
            encoded_bundle=encoded_bundle,
            idempotency_key=idempotency_key if relay_supports_idempotency else None,
        )
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        raise ReportSubmissionError(
            "report relay unavailable; use the download fallback",
            code="report_relay_unavailable",
            outcome="retryable",
        ) from exc
    except (OSError, httpx.HTTPError) as exc:
        _update_ledger_state(
            ledger_path,
            lock_path,
            relay_url=url,
            payload_digest=payload_digest,
            state="ambiguous",
        )
        if not relay_supports_idempotency or not allow_recovery_retry:
            raise ReportSubmissionError(
                "submission outcome could not be confirmed",
                code="report_submission_ambiguous",
                outcome="ambiguous",
            ) from exc
        try:
            response = _send_submit_post(
                relay_url=url,
                stripped_description=stripped,
                encoded_bundle=encoded_bundle,
                idempotency_key=idempotency_key,
            )
        except (OSError, httpx.HTTPError) as retry_exc:
            raise ReportSubmissionError(
                "submission outcome could not be confirmed",
                code="report_submission_ambiguous",
                outcome="ambiguous",
            ) from retry_exc

    if response.status_code != 200:
        mapped = _map_http_failure(response)
        if mapped.outcome == "terminal":
            _update_ledger_state(
                ledger_path,
                lock_path,
                relay_url=url,
                payload_digest=payload_digest,
                state="terminal_failed",
            )
        raise mapped

    receipt = _parse_submit_success(
        response,
        relay_url=url,
        idempotency_key=idempotency_key if relay_supports_idempotency else None,
    )
    _update_ledger_state(
        ledger_path,
        lock_path,
        relay_url=url,
        payload_digest=payload_digest,
        state="accepted",
        status_url=receipt.status_url,
        support_reference=receipt.support_reference,
        status=receipt.status,
        issue_url=receipt.issue_url,
    )
    return receipt


def submit_bundle(
    path: Path, *, description: str, allow_recovery_retry: bool = True
) -> SubmitBundleResult:
    receipt = _submit_bundle_receipt(
        path, description=description, allow_recovery_retry=allow_recovery_retry
    )
    return {
        "status": receipt.status,
        "status_url": receipt.status_url,
        "support_reference": receipt.support_reference,
        "issue_url": receipt.issue_url,
    }


def _record_status_update(
    status_url: str, status: str, issue_url: str | None, support_reference: str | None
) -> None:
    ledger_path = _submission_ledger_path()
    if not ledger_path.is_file():
        return
    lock_path = _submission_ledger_lock_path(ledger_path)
    now = time.time()
    with hold_shared_file_lock(lock_path, timeout=_LEDGER_LOCK_TIMEOUT_SEC):
        entries = _read_ledger_entries_unlocked(ledger_path, now)
        changed = False
        updated_entries: list[dict[str, Any]] = []
        for entry in entries:
            if entry.get("state") == "accepted" and entry.get("status_url") == status_url:
                updated = {
                    **entry,
                    "status": status,
                    "issue_url": issue_url,
                    "support_reference": (
                        support_reference
                        if support_reference is not None
                        else entry.get("support_reference")
                    ),
                }
                updated_entries.append(updated)
                changed = True
            else:
                updated_entries.append(entry)
        if changed:
            _write_ledger_entries_unlocked(ledger_path, updated_entries, now)


def is_known_report_status_url(status_url: str) -> bool:
    """Return True if *status_url* is recorded as an accepted submission in the local ledger."""
    ledger_path = _submission_ledger_path()
    if not ledger_path.is_file():
        return False
    lock_path = _submission_ledger_lock_path(ledger_path)
    now = time.time()
    with hold_shared_file_lock(lock_path, timeout=_LEDGER_LOCK_TIMEOUT_SEC):
        entries = _read_ledger_entries_unlocked(ledger_path, now)
    return any(
        entry.get("state") == "accepted" and entry.get("status_url") == status_url
        for entry in entries
    )


def fetch_report_status(status_url: str, *, relay_url: str | None = None) -> ReportStatusUpdate:
    url = (relay_url or report_relay_url()).rstrip("/")
    if not status_url.startswith(f"{url}/api/reports/"):
        raise CodedValueError("invalid report status URL", code="report_status_url_invalid")
    with httpx.Client(timeout=10.0, follow_redirects=False) as client:
        response = client.get(status_url)
    response.raise_for_status()
    result = response.json()
    if not isinstance(result, dict):
        raise CodedValueError(
            "report relay returned an invalid status", code="report_relay_status_invalid"
        )
    status = result.get("status")
    issue_url = result.get("issue_url")
    if status not in VALID_REPORT_STATUSES or (
        issue_url is not None
        and (not isinstance(issue_url, str) or not issue_url.startswith("https://github.com/"))
    ):
        raise CodedValueError(
            "report relay returned an invalid status", code="report_relay_status_invalid"
        )
    report_id = _report_id_segment(status_url, url)
    raw_ref = result.get("support_reference")
    if raw_ref is not None and (
        not isinstance(raw_ref, str)
        or not is_valid_support_reference(raw_ref)
        or raw_ref == report_id
    ):
        raise CodedValueError(
            "report relay returned an invalid status", code="report_relay_status_invalid"
        )
    support_reference: str | None = raw_ref
    _record_status_update(status_url, status, issue_url, support_reference)
    return ReportStatusUpdate(
        status=status, issue_url=issue_url, support_reference=support_reference
    )


def get_report_status(status_url: str) -> ReportStatusResult:
    update = fetch_report_status(status_url)
    return {
        "status": update.status,
        "issue_url": update.issue_url,
        "support_reference": update.support_reference,
    }
