"""Local idempotency and status ledger for diagnostics report submissions."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from podcast_mcp import settings
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.diagnostics_bundle_contract import (
    IDEMPOTENCY_TOMBSTONE_DAYS,
    REPORT_RETENTION_DAYS,
    VALID_REPORT_STATUSES,
    is_valid_idempotency_key,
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


@dataclass(frozen=True, slots=True)
class _LedgerRef:
    ledger_path: Path
    lock_path: Path
    relay_url: str
    payload_digest: str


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


def check_ledger_decision(ref: _LedgerRef, *, now: float) -> _LedgerDecision:
    """Inspect any saved submission entry for ``ref`` under the shared ledger lock."""
    with hold_shared_file_lock(ref.lock_path, timeout=_LEDGER_LOCK_TIMEOUT_SEC):
        entries = _read_ledger_entries_unlocked(ref.ledger_path, now)
        return _evaluate_existing_entry(
            _find_matching_entry(
                entries, relay_url=ref.relay_url, payload_digest=ref.payload_digest
            ),
            now=now,
        )


def stage_pending_submission(
    ref: _LedgerRef,
    *,
    now: float,
    candidate_key: str | None,
    relay_supports_idempotency: bool,
) -> _LedgerDecision:
    """Recheck the ledger under lock and persist a ``pending_post`` entry if needed."""
    with hold_shared_file_lock(ref.lock_path, timeout=_LEDGER_LOCK_TIMEOUT_SEC):
        entries = _read_ledger_entries_unlocked(ref.ledger_path, now)
        rechecked = _evaluate_existing_entry(
            _find_matching_entry(
                entries, relay_url=ref.relay_url, payload_digest=ref.payload_digest
            ),
            now=now,
        )
        if rechecked.receipt is not None or not rechecked.needs_probe:
            return rechecked
        record = {
            "relay_url": ref.relay_url,
            "payload_digest": ref.payload_digest,
            "idempotency_key": candidate_key,
            "relay_supports_idempotency": relay_supports_idempotency,
            "state": "pending_post",
            "created_at": now,
            "status_url": None,
            "support_reference": None,
            "status": None,
            "issue_url": None,
        }
        _write_ledger_entries_unlocked(ref.ledger_path, _upsert_entry(entries, record), now)
        return _LedgerDecision(
            idempotency_key=candidate_key,
            relay_supports_idempotency=relay_supports_idempotency,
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
    now_fn: Callable[[], float] | None = None,
) -> None:
    import time

    now = (now_fn or time.time)()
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


def _record_status_update(
    status_url: str,
    status: str,
    issue_url: str | None,
    support_reference: str | None,
    *,
    now: float,
) -> None:
    ledger_path = _submission_ledger_path()
    if not ledger_path.is_file():
        return
    lock_path = _submission_ledger_lock_path(ledger_path)
    with hold_shared_file_lock(lock_path, timeout=_LEDGER_LOCK_TIMEOUT_SEC):
        entries = _read_ledger_entries_unlocked(ledger_path, now)
        changed = False
        updated_entries: list[dict[str, Any]] = []
        for entry in entries:
            if entry.get("state") == "accepted" and entry.get("status_url") == status_url:
                updated_entries.append(
                    {
                        **entry,
                        "status": status,
                        "issue_url": issue_url,
                        "support_reference": (
                            support_reference
                            if support_reference is not None
                            else entry.get("support_reference")
                        ),
                    }
                )
                changed = True
            else:
                updated_entries.append(entry)
        if changed:
            _write_ledger_entries_unlocked(ledger_path, updated_entries, now)


def status_url_in_ledger(status_url: str, *, now: float) -> bool:
    """Return True if *status_url* is recorded as an accepted submission in the local ledger."""
    ledger_path = _submission_ledger_path()
    if not ledger_path.is_file():
        return False
    lock_path = _submission_ledger_lock_path(ledger_path)
    with hold_shared_file_lock(lock_path, timeout=_LEDGER_LOCK_TIMEOUT_SEC):
        entries = _read_ledger_entries_unlocked(ledger_path, now)
    return any(
        entry.get("state") == "accepted" and entry.get("status_url") == status_url
        for entry in entries
    )
