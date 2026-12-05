"""Private app-data offline diagnostics outbox with explicit opt-in, atomic cancel, and expiry."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from filelock import Timeout
from pydantic import BaseModel, Field, ValidationError

from podcast_mcp import settings
from podcast_mcp.services.support.report_submission import (
    RelayCapabilities,
    ReportReceipt,
    ReportStatusUpdate,
    ReportSubmissionError,
    fetch_report_status,
    get_relay_capabilities,
    report_relay_url,
    send_diagnostics_report_attempt,
)
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.diagnostics_bundle_contract import (
    MAX_BUNDLE_BYTES,
    canonical_report_payload_digest,
    generate_idempotency_key,
    is_valid_idempotency_key,
    validate_diagnostics_bundle,
)
from podcast_mcp.util.file_locks import hold_shared_file_lock
from podcast_mcp.util.registry_backup import _anchor_path
from podcast_mcp.util.registry_privacy import registry_privacy
from podcast_mcp.util.registry_privacy_error import RegistryPrivacyError

log = logging.getLogger(__name__)

OUTBOX_DIR_NAME = "diagnostics_outbox"
OUTBOX_MANIFEST_NAME = "outbox.json"
OUTBOX_LOCK_NAME = ".outbox.lock"
OUTBOX_PAYLOADS_DIR_NAME = "payloads"

PENDING_TTL_SECONDS = 7 * 86400
RECEIPT_TTL_SECONDS = 30 * 86400
MAX_PENDING_ENTRIES = 10
MAX_TOTAL_ENTRIES = 50
MAX_OUTBOX_BYTES = 25 * 1024 * 1024
CLAIM_LEASE_SECONDS = 120.0
OUTBOX_LOCK_TIMEOUT_SEC = 10.0

_BASE_BACKOFF_SECONDS = 15.0
_MAX_BACKOFF_SECONDS = 3600.0
_WORKER_POLL_SECONDS = 5.0
_STATUS_REFRESH_INTERVAL_SECONDS = 15.0
_ENTRY_ID_PATTERN = re.compile(r"^outbox-[0-9a-f]{24}$")

OutboxState = Literal[
    "saved",
    "sending",
    "received",
    "published",
    "uncertain",
    "needs_attention",
    "expired",
    "cancelled",
]

PENDING_OUTBOX_STATES: frozenset[str] = frozenset({"saved", "sending", "uncertain"})
_TERMINAL_NO_RETRY_ERRORS: frozenset[str] = frozenset(
    {
        "outbox_payload_changed",
        "outbox_payload_missing",
        "report_idempotency_conflict",
        "report_idempotency_expired",
        "report_submit_rejected",
    }
)


class OutboxError(CodedValueError):
    """Typed diagnostics outbox failure with a stable API error code."""


@dataclass(frozen=True)
class ConsentRecord:
    scope: Literal["public_deferred_diagnostics"]
    consented_at: str
    consent_version: int
    relay_origin: str


@dataclass(frozen=True)
class OutboxEntrySummary:
    """Sanitized view of an outbox record (never carries idempotency keys or local paths)."""

    id: str
    state: OutboxState
    queued_at: str
    expires_at: str
    updated_at: str
    app_version: str
    bundle_size_bytes: int
    attempts: int
    has_local_payload: bool
    cancelled_in_flight: bool
    can_retry: bool
    can_cancel: bool
    can_discard_local: bool
    can_delete: bool
    last_error_code: str | None
    support_reference: str | None
    status_url: str | None
    report_status: str | None
    issue_url: str | None
    accepted_at: str | None
    receipt_expires_at: str | None


@dataclass(frozen=True)
class OutboxListSnapshot:
    entries: tuple[OutboxEntrySummary, ...]
    pending_count: int


@dataclass(frozen=True)
class OutboxBundleDownload:
    entry_id: str
    path: Path
    filename: str


@dataclass(frozen=True)
class ClaimedOutboxEntry:
    entry_id: str
    claim_token: str
    relay_origin: str
    idempotency_key: str
    description: str
    bundle_bytes: bytes
    attempts: int
    previously_post_started: bool


class _ConsentModel(BaseModel):
    scope: Literal["public_deferred_diagnostics"] = "public_deferred_diagnostics"
    consented_at: str
    consent_version: int = 1
    relay_origin: str


class _OutboxEntryModel(BaseModel):
    id: str
    state: OutboxState
    queued_at: float
    queued_at_iso: str
    expires_at: float
    expires_at_iso: str
    updated_at: float
    updated_at_iso: str
    relay_origin: str
    payload_digest: str
    bundle_size_bytes: int
    description_size_bytes: int = 0
    app_version: str
    consent: _ConsentModel
    idempotency_key: str | None = None
    attempts: int = 0
    next_attempt_at: float | None = None
    last_attempt_at: float | None = None
    claim_token: str | None = None
    claim_expires_at: float | None = None
    post_started: bool = False
    cancel_requested: bool = False
    cancelled_in_flight: bool = False
    local_payload_purged: bool = False
    last_error_code: str | None = None
    support_reference: str | None = None
    status_url: str | None = None
    report_status: str | None = None
    issue_url: str | None = None
    accepted_at: float | None = None
    accepted_at_iso: str | None = None
    receipt_expires_at: float | None = None
    receipt_expires_at_iso: str | None = None


class _OutboxManifestModel(BaseModel):
    version: int = 1
    entries: list[_OutboxEntryModel] = Field(default_factory=list)


def _iso_utc(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _config_dir() -> Path:
    configured = settings.text("PODCAST_CONFIG_DIR")
    if configured:
        return Path(configured).expanduser()
    return host_platform.data_roots().config


def outbox_root(root: Path | None = None) -> Path:
    target = root if root is not None else (_config_dir() / OUTBOX_DIR_NAME)
    return _anchor_path(target)


def _validate_entry_id(entry_id: str) -> str:
    if not _ENTRY_ID_PATTERN.fullmatch(entry_id):
        raise OutboxError("Report not found.", code="outbox_entry_not_found")
    return entry_id


def _privacy_failure(exc: BaseException) -> OutboxError:
    if isinstance(exc, RegistryPrivacyError):
        log.warning("diagnostics outbox private storage check refused (%s)", exc.reason.value)
    else:
        log.warning("diagnostics outbox private storage check failed (%s)", type(exc).__name__)
    return OutboxError(
        "Private report storage could not be verified on this computer.",
        code="outbox_storage_not_private",
    )


def _existing_control_names(root: Path) -> tuple[str, ...]:
    return tuple(
        name for name in (OUTBOX_MANIFEST_NAME, OUTBOX_LOCK_NAME) if os.path.lexists(root / name)
    )


def _verify_existing_root(root: Path) -> None:
    """Verify an existing outbox directory and control files fail-closed (never tightens)."""
    try:
        names = _existing_control_names(root)
        with registry_privacy(root, names, create=False):
            pass
    except (RegistryPrivacyError, OSError) as exc:
        raise _privacy_failure(exc) from None


def _ensure_private_root(root: Path, *, create_lock: bool = True) -> None:
    """Verify existing outbox storage or initialize a new private directory + lock file."""
    if os.path.lexists(root):
        _verify_existing_root(root)
        if create_lock and not os.path.lexists(root / OUTBOX_LOCK_NAME):
            try:
                with registry_privacy(root, (OUTBOX_LOCK_NAME,), create=True):
                    pass
            except (RegistryPrivacyError, OSError) as exc:
                raise _privacy_failure(exc) from None
        return
    try:
        names = (OUTBOX_LOCK_NAME,) if create_lock else ()
        with registry_privacy(root, names, create=True):
            pass
    except (RegistryPrivacyError, OSError) as exc:
        raise _privacy_failure(exc) from None


def _verify_payloads_dir(payloads_dir: Path, names: tuple[str, ...] = ()) -> None:
    """Verify an existing payloads directory and optional member files fail-closed."""
    if not os.path.lexists(payloads_dir):
        return
    try:
        if names:
            check_names = tuple(name for name in names if os.path.lexists(payloads_dir / name))
        elif payloads_dir.is_dir() and not payloads_dir.is_symlink():
            check_names = tuple(sorted(os.listdir(payloads_dir)))
        else:
            check_names = ()
        with registry_privacy(payloads_dir, check_names, create=False):
            pass
    except (RegistryPrivacyError, OSError) as exc:
        raise _privacy_failure(exc) from None


def _ensure_private_payloads_dir(root: Path, initial_file: str) -> Path:
    payloads_dir = root / OUTBOX_PAYLOADS_DIR_NAME
    if os.path.lexists(payloads_dir):
        _verify_payloads_dir(payloads_dir)
        return payloads_dir
    _verify_existing_root(root)
    try:
        with registry_privacy(payloads_dir, (initial_file,), create=True):
            pass
    except (RegistryPrivacyError, OSError) as exc:
        raise _privacy_failure(exc) from None
    return payloads_dir


def _write_private_bytes(path: Path, data: bytes) -> None:
    atomic_write(
        path,
        lambda handle: handle.write(data),
        mode=0o600,
        creation_mode=0o600,
    )


def _purge_entry_payloads(root: Path, entry_id: str) -> None:
    payloads_dir = root / OUTBOX_PAYLOADS_DIR_NAME
    if not os.path.lexists(payloads_dir):
        return
    _verify_payloads_dir(payloads_dir, (f"{entry_id}.zip", f"{entry_id}.txt"))
    for ext in (".zip", ".txt"):
        target = payloads_dir / f"{entry_id}{ext}"
        with contextlib.suppress(FileNotFoundError):
            target.unlink()


def _purge_orphan_payloads(root: Path, entries: list[_OutboxEntryModel]) -> None:
    payloads_dir = root / OUTBOX_PAYLOADS_DIR_NAME
    if not os.path.lexists(payloads_dir):
        return
    _verify_payloads_dir(payloads_dir)
    keep_ids = {
        entry.id
        for entry in entries
        if not entry.local_payload_purged
        and entry.state not in {"received", "published", "cancelled", "expired"}
    }
    for name in os.listdir(payloads_dir):
        if name.endswith(".tmp"):
            continue
        stem, ext = os.path.splitext(name)
        if ext in {".zip", ".txt"} and stem in keep_ids:
            continue
        with contextlib.suppress(FileNotFoundError):
            (payloads_dir / name).unlink()


def _load_manifest_unlocked(root: Path) -> _OutboxManifestModel:
    manifest_path = root / OUTBOX_MANIFEST_NAME
    if not os.path.lexists(manifest_path):
        return _OutboxManifestModel()
    _verify_existing_root(root)
    try:
        raw = manifest_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _OutboxManifestModel()
    except OSError as exc:
        raise OutboxError(
            "Report storage could not be read on this computer.", code="outbox_corrupt"
        ) from exc
    if not raw.strip():
        return _OutboxManifestModel()
    try:
        return _OutboxManifestModel.model_validate_json(raw)
    except ValidationError:
        log.warning("diagnostics outbox manifest unreadable; starting empty")
        return _OutboxManifestModel()


def _save_manifest_unlocked(root: Path, manifest: _OutboxManifestModel) -> None:
    _verify_existing_root(root)
    manifest_path = root / OUTBOX_MANIFEST_NAME
    write_text_atomic(
        manifest_path,
        manifest.model_dump_json(indent=2) + "\n",
        mode=0o600,
        creation_mode=0o600,
    )
    _verify_existing_root(root)


def _backoff_seconds(attempts: int, *, retry_after: float | None = None) -> float:
    exponent = max(0, attempts - 1)
    base = min(_MAX_BACKOFF_SECONDS, _BASE_BACKOFF_SECONDS * (2**exponent))
    jitter = 0.8 + (secrets.randbelow(401) / 1000.0)
    delay = min(_MAX_BACKOFF_SECONDS, base * jitter)
    if retry_after is not None and retry_after > 0:
        return min(_MAX_BACKOFF_SECONDS, max(delay, retry_after))
    return delay


def _read_bundle_bytes(path: Path) -> bytes:
    with path.open("rb") as source:
        data = source.read(MAX_BUNDLE_BYTES + 1)
    if len(data) > MAX_BUNDLE_BYTES:
        raise OutboxError(
            "diagnostics bundle must be at most 5 MiB", code="report_bundle_too_large"
        )
    return data


def _current_relay_origin_or_none() -> str | None:
    try:
        return report_relay_url()
    except ValueError:
        return None


def _sweep_entries_unlocked(root: Path, manifest: _OutboxManifestModel, *, now: float) -> bool:
    """Enforce 7d pending expiry, 30d receipt/history expiry, stale leases, and orphan purge."""
    changed = False
    kept: list[_OutboxEntryModel] = []
    for entry in manifest.entries:
        # 1. Accepted receipt 30-day retention.
        if entry.state in {"received", "published"}:
            if not entry.local_payload_purged:
                _purge_entry_payloads(root, entry.id)
                entry.local_payload_purged = True
                entry.idempotency_key = None
                changed = True
            if entry.receipt_expires_at is not None and now >= entry.receipt_expires_at:
                _purge_entry_payloads(root, entry.id)
                changed = True
                continue
            kept.append(entry)
            continue

        # 2. Settled cancelled / expired 30-day history retention.
        if entry.state in {"cancelled", "expired"}:
            if not entry.local_payload_purged:
                _purge_entry_payloads(root, entry.id)
                entry.local_payload_purged = True
                entry.idempotency_key = None
                changed = True
            if (now - entry.queued_at) >= RECEIPT_TTL_SECONDS:
                _purge_entry_payloads(root, entry.id)
                changed = True
                continue
            kept.append(entry)
            continue

        # 3. Stale lease recovery on dead/crashed workers.
        if entry.state == "sending" and (
            entry.claim_expires_at is None or now >= entry.claim_expires_at
        ):
            entry.claim_token = None
            entry.claim_expires_at = None
            entry.updated_at = now
            entry.updated_at_iso = _iso_utc(now)
            if entry.cancel_requested:
                if entry.post_started:
                    entry.state = "uncertain"
                    entry.cancelled_in_flight = True
                    entry.next_attempt_at = None
                else:
                    entry.state = "cancelled"
                    entry.idempotency_key = None
                    entry.next_attempt_at = None
                _purge_entry_payloads(root, entry.id)
                entry.local_payload_purged = True
            elif entry.post_started:
                entry.state = "uncertain"
                entry.next_attempt_at = now
            else:
                entry.state = "saved"
                entry.next_attempt_at = now
            changed = True

        # 4. Enforce 7-day pending expiry (never refreshed by retries).
        if entry.state != "sending" and now >= entry.expires_at:
            _purge_entry_payloads(root, entry.id)
            entry.state = "expired"
            entry.local_payload_purged = True
            entry.idempotency_key = None
            entry.claim_token = None
            entry.claim_expires_at = None
            entry.next_attempt_at = None
            entry.updated_at = now
            entry.updated_at_iso = _iso_utc(now)
            changed = True

        kept.append(entry)

    if len(kept) != len(manifest.entries):
        manifest.entries = kept
        changed = True
    _purge_orphan_payloads(root, manifest.entries)
    return changed


def _can_retry(entry: _OutboxEntryModel) -> bool:
    if entry.state == "received":
        return entry.status_url is not None and entry.report_status not in {"published", "failed"}
    if entry.state in {"saved", "uncertain"}:
        if entry.cancel_requested:
            return entry.status_url is not None
        return not entry.local_payload_purged or entry.status_url is not None
    if entry.state == "needs_attention":
        return (
            not entry.local_payload_purged
            and entry.last_error_code not in _TERMINAL_NO_RETRY_ERRORS
        )
    return False


def _can_cancel(entry: _OutboxEntryModel) -> bool:
    if entry.state in {"saved", "sending", "needs_attention"}:
        return True
    return entry.state == "uncertain" and not entry.cancel_requested


def _can_discard_local(entry: _OutboxEntryModel) -> bool:
    return entry.state in {"uncertain", "needs_attention"} and not entry.local_payload_purged


def _can_delete(entry: _OutboxEntryModel) -> bool:
    if entry.state in {"received", "published", "cancelled", "expired", "needs_attention"}:
        return True
    return entry.state == "uncertain" and entry.local_payload_purged


def _to_summary(root: Path, entry: _OutboxEntryModel) -> OutboxEntrySummary:
    zip_path = root / OUTBOX_PAYLOADS_DIR_NAME / f"{entry.id}.zip"
    has_payload = not entry.local_payload_purged and zip_path.is_file()
    return OutboxEntrySummary(
        id=entry.id,
        state=entry.state,
        queued_at=entry.queued_at_iso,
        expires_at=entry.expires_at_iso,
        updated_at=entry.updated_at_iso,
        app_version=entry.app_version,
        bundle_size_bytes=entry.bundle_size_bytes,
        attempts=entry.attempts,
        has_local_payload=has_payload,
        cancelled_in_flight=entry.cancelled_in_flight,
        can_retry=_can_retry(entry),
        can_cancel=_can_cancel(entry),
        can_discard_local=_can_discard_local(entry) and has_payload,
        can_delete=_can_delete(entry),
        last_error_code=entry.last_error_code,
        support_reference=entry.support_reference,
        status_url=entry.status_url,
        report_status=entry.report_status,
        issue_url=entry.issue_url,
        accepted_at=entry.accepted_at_iso,
        receipt_expires_at=entry.receipt_expires_at_iso,
    )


def _used_outbox_bytes(root: Path, manifest: _OutboxManifestModel) -> int:
    total = 0
    payloads_dir = root / OUTBOX_PAYLOADS_DIR_NAME
    if payloads_dir.is_dir() and not payloads_dir.is_symlink():
        for entry in os.scandir(payloads_dir):
            with contextlib.suppress(OSError):
                if entry.is_file(follow_symlinks=False):
                    total += entry.stat(follow_symlinks=False).st_size
    if total == 0:
        for item in manifest.entries:
            if not item.local_payload_purged:
                total += item.bundle_size_bytes + item.description_size_bytes
    return total


class DiagnosticsOutboxService:
    """Private app-data store and atomic state transitions for offline diagnostics reports."""

    def __init__(
        self,
        *,
        root: Path | None = None,
        clock: Callable[[], float] | None = None,
        probe_capabilities: Callable[[str], RelayCapabilities] | None = None,
        send_attempt: Callable[..., ReportReceipt] | None = None,
        fetch_status: Callable[..., ReportStatusUpdate] | None = None,
        on_wake: Callable[[], None] | None = None,
    ) -> None:
        self._explicit_root = root
        self._clock = clock or time.time
        self._probe_capabilities = probe_capabilities or get_relay_capabilities
        self._send_attempt = send_attempt or send_diagnostics_report_attempt
        self._fetch_status = fetch_status or fetch_report_status
        self._on_wake = on_wake

    def _root(self) -> Path:
        return outbox_root(self._explicit_root)

    def _lock_path(self, root: Path) -> Path:
        return root / OUTBOX_LOCK_NAME

    def _now(self) -> float:
        return self._clock()

    def _wake(self) -> None:
        if self._on_wake is not None:
            self._on_wake()

    def pending_count(self) -> int:
        """Return durable pending count without creating storage when absent."""
        root = self._root()
        if not os.path.lexists(root):
            return 0
        _verify_existing_root(root)
        manifest_path = root / OUTBOX_MANIFEST_NAME
        if not os.path.lexists(manifest_path):
            return 0
        now = self._now()
        lock_path = self._lock_path(root)
        if os.path.lexists(lock_path):
            with hold_shared_file_lock(lock_path, timeout=OUTBOX_LOCK_TIMEOUT_SEC):
                manifest = _load_manifest_unlocked(root)
        else:
            manifest = _load_manifest_unlocked(root)
        return sum(
            1
            for entry in manifest.entries
            if entry.state in PENDING_OUTBOX_STATES and now < entry.expires_at
        )

    def is_known_status_url(self, status_url: str) -> bool:
        """Return True when *status_url* belongs to a durable outbox record."""
        root = self._root()
        if not os.path.lexists(root) or not os.path.lexists(root / OUTBOX_MANIFEST_NAME):
            return False
        try:
            _verify_existing_root(root)
        except OutboxError:
            return False
        manifest = _load_manifest_unlocked(root)
        return any(entry.status_url == status_url for entry in manifest.entries)

    def list_entries(self) -> OutboxListSnapshot:
        """Return sanitized summaries + pending count; sweeps expiry when storage exists."""
        root = self._root()
        if not os.path.lexists(root):
            return OutboxListSnapshot(entries=(), pending_count=0)
        _ensure_private_root(root, create_lock=True)
        now = self._now()
        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = _load_manifest_unlocked(root)
            if _sweep_entries_unlocked(root, manifest, now=now):
                _save_manifest_unlocked(root, manifest)
            ordered = sorted(manifest.entries, key=lambda item: item.queued_at, reverse=True)
            summaries = tuple(_to_summary(root, entry) for entry in ordered)
        pending = sum(1 for item in summaries if item.state in PENDING_OUTBOX_STATES)
        return OutboxListSnapshot(entries=summaries, pending_count=pending)

    def sweep(self) -> int:
        """Recover stale leases, enforce 7d/30d expiry, and purge orphan payloads."""
        root = self._root()
        if not os.path.lexists(root):
            return 0
        _ensure_private_root(root, create_lock=True)
        now = self._now()
        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = _load_manifest_unlocked(root)
            changed = _sweep_entries_unlocked(root, manifest, now=now)
            if changed:
                _save_manifest_unlocked(root, manifest)
            return len(manifest.entries)

    def enqueue(
        self,
        bundle_path: Path,
        *,
        description: str,
        consent: bool,
        deferred_consent: bool,
        probe_relay: bool = True,
    ) -> OutboxEntrySummary:
        """Persist an explicitly consented report into private app-data storage."""
        if not consent or not deferred_consent:
            raise OutboxError(
                "Explicit consent is required to save a report for sending later.",
                code="report_consent_required",
            )
        stripped = description.strip()
        if not 10 <= len(stripped) <= 4000:
            raise OutboxError(
                "description must be 10-4000 characters",
                code="report_description_length",
            )
        bundle_bytes = _read_bundle_bytes(bundle_path)
        try:
            preview = validate_diagnostics_bundle(bundle_bytes)
        except ValueError as exc:
            raise OutboxError(str(exc), code="report_bundle_invalid") from exc
        try:
            relay_url = report_relay_url()
        except CodedValueError as exc:
            raise OutboxError(str(exc), code=exc.code) from exc

        if probe_relay:
            try:
                caps = self._probe_capabilities(relay_url)
            except ReportSubmissionError:
                caps = None
            if caps is not None and not caps.idempotent_intake:
                raise OutboxError(
                    "This report service does not support automatic offline sending. Save the diagnostics ZIP and open support instead.",
                    code="relay_legacy_unsupported",
                )

        desc_bytes = stripped.encode("utf-8")
        payload_digest = canonical_report_payload_digest(stripped, bundle_bytes)
        idempotency_key = generate_idempotency_key()
        entry_id = f"outbox-{secrets.token_hex(12)}"

        root = self._root()
        _ensure_private_root(root, create_lock=True)
        now = self._now()

        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = _load_manifest_unlocked(root)
            _sweep_entries_unlocked(root, manifest, now=now)

            pending_total = sum(
                1 for item in manifest.entries if item.state in PENDING_OUTBOX_STATES
            )
            if pending_total >= MAX_PENDING_ENTRIES:
                raise OutboxError(
                    "Too many pending reports are saved on this computer. Cancel or wait for one before saving another.",
                    code="outbox_full",
                )
            if len(manifest.entries) >= MAX_TOTAL_ENTRIES:
                raise OutboxError(
                    "The saved reports list is full. Delete an older report before saving another.",
                    code="outbox_full",
                )
            used_bytes = _used_outbox_bytes(root, manifest)
            if used_bytes + len(bundle_bytes) + len(desc_bytes) > MAX_OUTBOX_BYTES:
                raise OutboxError(
                    "Saved reports have reached the local storage limit. Cancel or delete an older report before saving another.",
                    code="outbox_full",
                )

            zip_name = f"{entry_id}.zip"
            txt_name = f"{entry_id}.txt"
            payloads_dir = _ensure_private_payloads_dir(root, zip_name)
            try:
                _write_private_bytes(payloads_dir / zip_name, bundle_bytes)
                _write_private_bytes(payloads_dir / txt_name, desc_bytes)
                _verify_payloads_dir(payloads_dir, (zip_name, txt_name))
            except OutboxError:
                with contextlib.suppress(OSError):
                    (payloads_dir / zip_name).unlink(missing_ok=True)
                    (payloads_dir / txt_name).unlink(missing_ok=True)
                raise

            expires_at = now + PENDING_TTL_SECONDS
            now_iso = _iso_utc(now)
            record = _OutboxEntryModel(
                id=entry_id,
                state="saved",
                queued_at=now,
                queued_at_iso=now_iso,
                expires_at=expires_at,
                expires_at_iso=_iso_utc(expires_at),
                updated_at=now,
                updated_at_iso=now_iso,
                relay_origin=relay_url,
                payload_digest=payload_digest,
                bundle_size_bytes=len(bundle_bytes),
                description_size_bytes=len(desc_bytes),
                app_version=preview.app_version,
                consent=_ConsentModel(
                    scope="public_deferred_diagnostics",
                    consented_at=now_iso,
                    consent_version=1,
                    relay_origin=relay_url,
                ),
                idempotency_key=idempotency_key,
                attempts=0,
                next_attempt_at=now,
            )
            manifest.entries.append(record)
            _save_manifest_unlocked(root, manifest)
            summary = _to_summary(root, record)

        self._wake()
        return summary

    def claim_next_due(self) -> ClaimedOutboxEntry | None:
        """Atomically sweep, recover stale leases, verify integrity, and claim one due entry."""
        root = self._root()
        if not os.path.lexists(root):
            return None
        _ensure_private_root(root, create_lock=True)
        now = self._now()

        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = _load_manifest_unlocked(root)
            changed = _sweep_entries_unlocked(root, manifest, now=now)

            # Enforce max_concurrency = 1 across workers/processes.
            if any(
                item.state == "sending"
                and item.claim_expires_at is not None
                and now < item.claim_expires_at
                for item in manifest.entries
            ):
                if changed:
                    _save_manifest_unlocked(root, manifest)
                return None

            current_relay = _current_relay_origin_or_none()
            candidates = sorted(
                (
                    item
                    for item in manifest.entries
                    if item.state in {"saved", "uncertain"}
                    and not item.cancel_requested
                    and not item.local_payload_purged
                    and item.idempotency_key is not None
                    and is_valid_idempotency_key(item.idempotency_key)
                    and now < item.expires_at
                    and (item.next_attempt_at is None or item.next_attempt_at <= now)
                ),
                key=lambda item: item.queued_at,
            )

            claimed: ClaimedOutboxEntry | None = None
            payloads_dir = root / OUTBOX_PAYLOADS_DIR_NAME
            for entry in candidates:
                if current_relay != entry.relay_origin:
                    entry.state = "needs_attention"
                    entry.last_error_code = "relay_origin_changed"
                    entry.next_attempt_at = None
                    entry.updated_at = now
                    entry.updated_at_iso = _iso_utc(now)
                    changed = True
                    continue

                zip_name = f"{entry.id}.zip"
                txt_name = f"{entry.id}.txt"
                zip_path = payloads_dir / zip_name
                txt_path = payloads_dir / txt_name
                if not os.path.lexists(zip_path) or not os.path.lexists(txt_path):
                    entry.state = "needs_attention"
                    entry.last_error_code = "outbox_payload_missing"
                    entry.local_payload_purged = True
                    entry.next_attempt_at = None
                    entry.updated_at = now
                    entry.updated_at_iso = _iso_utc(now)
                    changed = True
                    continue

                _verify_payloads_dir(payloads_dir, (zip_name, txt_name))
                bundle_bytes = _read_bundle_bytes(zip_path)
                description = txt_path.read_text(encoding="utf-8")
                digest = canonical_report_payload_digest(description, bundle_bytes)
                if digest != entry.payload_digest:
                    entry.state = "needs_attention"
                    entry.last_error_code = "outbox_payload_changed"
                    entry.next_attempt_at = None
                    entry.updated_at = now
                    entry.updated_at_iso = _iso_utc(now)
                    changed = True
                    continue

                claim_token = secrets.token_hex(16)
                previously_started = entry.post_started
                entry.state = "sending"
                entry.claim_token = claim_token
                entry.claim_expires_at = now + CLAIM_LEASE_SECONDS
                entry.attempts += 1
                entry.last_attempt_at = now
                entry.updated_at = now
                entry.updated_at_iso = _iso_utc(now)
                changed = True
                assert entry.idempotency_key is not None
                claimed = ClaimedOutboxEntry(
                    entry_id=entry.id,
                    claim_token=claim_token,
                    relay_origin=entry.relay_origin,
                    idempotency_key=entry.idempotency_key,
                    description=description,
                    bundle_bytes=bundle_bytes,
                    attempts=entry.attempts,
                    previously_post_started=previously_started,
                )
                break

            if changed:
                _save_manifest_unlocked(root, manifest)
            return claimed

    def _release_before_post(
        self,
        claimed: ClaimedOutboxEntry,
        *,
        error_code: str,
        legacy: bool = False,
        retry_after: float | None = None,
    ) -> None:
        root = self._root()
        now = self._now()
        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = _load_manifest_unlocked(root)
            entry = next((item for item in manifest.entries if item.id == claimed.entry_id), None)
            if entry is None or entry.claim_token != claimed.claim_token:
                return
            entry.claim_token = None
            entry.claim_expires_at = None
            entry.updated_at = now
            entry.updated_at_iso = _iso_utc(now)
            if now >= entry.expires_at:
                _purge_entry_payloads(root, entry.id)
                entry.state = "expired"
                entry.local_payload_purged = True
                entry.idempotency_key = None
                entry.next_attempt_at = None
            elif entry.cancel_requested:
                if entry.post_started:
                    entry.state = "uncertain"
                    entry.cancelled_in_flight = True
                else:
                    entry.state = "cancelled"
                    entry.idempotency_key = None
                _purge_entry_payloads(root, entry.id)
                entry.local_payload_purged = True
                entry.next_attempt_at = None
            elif legacy:
                entry.state = "needs_attention"
                entry.last_error_code = error_code
                entry.next_attempt_at = None
            else:
                entry.state = "uncertain" if entry.post_started else "saved"
                entry.last_error_code = error_code
                entry.next_attempt_at = now + _backoff_seconds(
                    claimed.attempts, retry_after=retry_after
                )
            _save_manifest_unlocked(root, manifest)

    def _enter_post_fence(self, claimed: ClaimedOutboxEntry) -> bool:
        """Re-verify claim, cancel, expiry, and relay origin under lock before firing POST."""
        root = self._root()
        now = self._now()
        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = _load_manifest_unlocked(root)
            entry = next((item for item in manifest.entries if item.id == claimed.entry_id), None)
            if entry is None or entry.claim_token != claimed.claim_token:
                return False
            if now >= entry.expires_at:
                _purge_entry_payloads(root, entry.id)
                entry.state = "expired"
                entry.local_payload_purged = True
                entry.idempotency_key = None
                entry.claim_token = None
                entry.claim_expires_at = None
                entry.next_attempt_at = None
                entry.updated_at = now
                entry.updated_at_iso = _iso_utc(now)
                _save_manifest_unlocked(root, manifest)
                return False
            if entry.cancel_requested or entry.local_payload_purged or entry.state != "sending":
                entry.claim_token = None
                entry.claim_expires_at = None
                entry.next_attempt_at = None
                entry.updated_at = now
                entry.updated_at_iso = _iso_utc(now)
                if entry.cancel_requested:
                    if entry.post_started:
                        entry.state = "uncertain"
                        entry.cancelled_in_flight = True
                    else:
                        entry.state = "cancelled"
                        entry.idempotency_key = None
                    _purge_entry_payloads(root, entry.id)
                    entry.local_payload_purged = True
                _save_manifest_unlocked(root, manifest)
                return False
            if _current_relay_origin_or_none() != entry.relay_origin:
                entry.state = "needs_attention"
                entry.last_error_code = "relay_origin_changed"
                entry.claim_token = None
                entry.claim_expires_at = None
                entry.next_attempt_at = None
                entry.updated_at = now
                entry.updated_at_iso = _iso_utc(now)
                _save_manifest_unlocked(root, manifest)
                return False
            entry.post_started = True
            entry.updated_at = now
            entry.updated_at_iso = _iso_utc(now)
            _save_manifest_unlocked(root, manifest)
            return True

    def _commit_post_success(self, claimed: ClaimedOutboxEntry, receipt: ReportReceipt) -> None:
        root = self._root()
        now = self._now()
        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = _load_manifest_unlocked(root)
            entry = next((item for item in manifest.entries if item.id == claimed.entry_id), None)
            if entry is None or entry.claim_token != claimed.claim_token:
                return
            _purge_entry_payloads(root, entry.id)
            now_iso = _iso_utc(now)
            receipt_expires = now + RECEIPT_TTL_SECONDS
            entry.state = "published" if receipt.status == "published" else "received"
            entry.support_reference = receipt.support_reference
            entry.status_url = receipt.status_url
            entry.report_status = receipt.status
            entry.issue_url = receipt.issue_url
            entry.accepted_at = now
            entry.accepted_at_iso = now_iso
            entry.receipt_expires_at = receipt_expires
            entry.receipt_expires_at_iso = _iso_utc(receipt_expires)
            entry.local_payload_purged = True
            entry.idempotency_key = None
            entry.claim_token = None
            entry.claim_expires_at = None
            entry.next_attempt_at = None
            entry.last_error_code = None
            entry.updated_at = now
            entry.updated_at_iso = now_iso
            _save_manifest_unlocked(root, manifest)

    def _commit_post_failure(self, claimed: ClaimedOutboxEntry, exc: ReportSubmissionError) -> None:
        root = self._root()
        now = self._now()
        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = _load_manifest_unlocked(root)
            entry = next((item for item in manifest.entries if item.id == claimed.entry_id), None)
            if entry is None or entry.claim_token != claimed.claim_token:
                return
            entry.claim_token = None
            entry.claim_expires_at = None
            entry.last_error_code = exc.code
            entry.updated_at = now
            entry.updated_at_iso = _iso_utc(now)
            if entry.cancel_requested:
                entry.state = "uncertain" if entry.post_started else "cancelled"
                if entry.state == "cancelled":
                    entry.idempotency_key = None
                else:
                    entry.cancelled_in_flight = True
                _purge_entry_payloads(root, entry.id)
                entry.local_payload_purged = True
                entry.next_attempt_at = None
            elif exc.outcome == "terminal":
                entry.state = "needs_attention"
                entry.next_attempt_at = None
            elif exc.outcome == "ambiguous":
                entry.state = "uncertain"
                entry.next_attempt_at = now + _backoff_seconds(
                    claimed.attempts, retry_after=exc.retry_after
                )
            else:
                if not claimed.previously_post_started:
                    entry.post_started = False
                    entry.state = "saved"
                else:
                    entry.state = "uncertain"
                entry.next_attempt_at = now + _backoff_seconds(
                    claimed.attempts, retry_after=exc.retry_after
                )
            _save_manifest_unlocked(root, manifest)

    def process_once(
        self,
        *,
        before_post_fence: Callable[[ClaimedOutboxEntry], None] | None = None,
        before_send_post: Callable[[ClaimedOutboxEntry], None] | None = None,
    ) -> bool:
        """Claim and attempt at most one due report. Returns True if an item was claimed."""
        claimed = self.claim_next_due()
        if claimed is None:
            return False

        try:
            caps = self._probe_capabilities(claimed.relay_origin)
        except ReportSubmissionError as exc:
            self._release_before_post(
                claimed,
                error_code=exc.code,
                retry_after=exc.retry_after,
            )
            return True

        if not caps.idempotent_intake:
            self._release_before_post(
                claimed,
                error_code="relay_legacy_unsupported",
                legacy=True,
            )
            return True

        if before_post_fence is not None:
            before_post_fence(claimed)

        if not self._enter_post_fence(claimed):
            return True

        if before_send_post is not None:
            before_send_post(claimed)

        try:
            receipt = self._send_attempt(
                relay_url=claimed.relay_origin,
                description=claimed.description,
                bundle_bytes=claimed.bundle_bytes,
                idempotency_key=claimed.idempotency_key,
            )
        except ReportSubmissionError as exc:
            self._commit_post_failure(claimed, exc)
            return True

        self._commit_post_success(claimed, receipt)
        return True

    def refresh_received_statuses(self, *, entry_id: str | None = None) -> int:
        """Poll read-only status for accepted entries until published or failed."""
        root = self._root()
        if not os.path.lexists(root):
            return 0
        _ensure_private_root(root, create_lock=True)
        now = self._now()
        targets: list[tuple[str, str, str]] = []
        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = _load_manifest_unlocked(root)
            if _sweep_entries_unlocked(root, manifest, now=now):
                _save_manifest_unlocked(root, manifest)
            for item in manifest.entries:
                if entry_id is not None and item.id != entry_id:
                    continue
                if item.status_url is None:
                    continue
                if (
                    item.state == "received" and item.report_status not in {"published", "failed"}
                ) or (entry_id is not None and item.state == "uncertain"):
                    targets.append((item.id, item.status_url, item.relay_origin))

        updated_count = 0
        for target_id, status_url, relay_origin in targets:
            try:
                update = self._fetch_status(status_url, relay_url=relay_origin)
            except Exception as exc:
                log.debug(
                    "Diagnostics status poll failed for entry %s (%s)",
                    target_id,
                    type(exc).__name__,
                )
                continue
            now = self._now()
            with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
                manifest = _load_manifest_unlocked(root)
                entry = next((item for item in manifest.entries if item.id == target_id), None)
                if entry is None:
                    continue
                entry.report_status = update.status
                if update.support_reference is not None:
                    entry.support_reference = update.support_reference
                if update.issue_url is not None:
                    entry.issue_url = update.issue_url
                if update.status == "published":
                    entry.state = "published"
                elif entry.state == "uncertain":
                    entry.state = "received"
                entry.updated_at = now
                entry.updated_at_iso = _iso_utc(now)
                _save_manifest_unlocked(root, manifest)
                updated_count += 1
        return updated_count

    def cancel(self, entry_id: str) -> OutboxEntrySummary:
        """Atomically cancel a pending upload or stop future retries if already in flight."""
        valid_id = _validate_entry_id(entry_id)
        root = self._root()
        if not os.path.lexists(root):
            raise OutboxError("Report not found.", code="outbox_entry_not_found")
        _ensure_private_root(root, create_lock=True)
        now = self._now()

        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = _load_manifest_unlocked(root)
            _sweep_entries_unlocked(root, manifest, now=now)
            entry = next((item for item in manifest.entries if item.id == valid_id), None)
            if entry is None:
                raise OutboxError("Report not found.", code="outbox_entry_not_found")
            if entry.state in {"received", "published", "cancelled", "expired"}:
                raise OutboxError(
                    "This report can no longer be cancelled.", code="outbox_invalid_state"
                )
            now_iso = _iso_utc(now)
            _purge_entry_payloads(root, entry.id)
            entry.local_payload_purged = True
            entry.cancel_requested = True
            entry.next_attempt_at = None
            entry.updated_at = now
            entry.updated_at_iso = now_iso
            if entry.state in {"saved", "needs_attention"} and not entry.post_started:
                entry.state = "cancelled"
                entry.cancelled_in_flight = False
                entry.claim_token = None
                entry.claim_expires_at = None
                entry.idempotency_key = None
            else:
                entry.cancelled_in_flight = True
                entry.state = "uncertain"
                entry.idempotency_key = None
                # Keep claim_token when a worker is actively in-flight so HTTP 200 acceptance
                # can still commit the truthful receipt instead of pretending it was deleted.
            _save_manifest_unlocked(root, manifest)
            return _to_summary(root, entry)

    def discard_local_payload(self, entry_id: str) -> OutboxEntrySummary:
        """Purge local ZIP and description while keeping minimal reconciliation metadata."""
        valid_id = _validate_entry_id(entry_id)
        root = self._root()
        if not os.path.lexists(root):
            raise OutboxError("Report not found.", code="outbox_entry_not_found")
        _ensure_private_root(root, create_lock=True)
        now = self._now()

        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = _load_manifest_unlocked(root)
            _sweep_entries_unlocked(root, manifest, now=now)
            entry = next((item for item in manifest.entries if item.id == valid_id), None)
            if entry is None:
                raise OutboxError("Report not found.", code="outbox_entry_not_found")
            if entry.state not in {"uncertain", "needs_attention"}:
                raise OutboxError(
                    "Local files can only be discarded for reports that need attention or could not be confirmed.",
                    code="outbox_invalid_state",
                )
            _purge_entry_payloads(root, entry.id)
            entry.local_payload_purged = True
            entry.idempotency_key = None
            entry.next_attempt_at = None
            entry.updated_at = now
            entry.updated_at_iso = _iso_utc(now)
            _save_manifest_unlocked(root, manifest)
            return _to_summary(root, entry)

    def retry_now(self, entry_id: str) -> OutboxEntrySummary:
        """Schedule an eligible entry for immediate retry or refresh a received receipt."""
        valid_id = _validate_entry_id(entry_id)
        root = self._root()
        if not os.path.lexists(root):
            raise OutboxError("Report not found.", code="outbox_entry_not_found")
        _ensure_private_root(root, create_lock=True)
        now = self._now()
        should_refresh_status = False
        should_wake = False

        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = _load_manifest_unlocked(root)
            swept = _sweep_entries_unlocked(root, manifest, now=now)
            entry = next((item for item in manifest.entries if item.id == valid_id), None)
            if entry is None:
                if swept:
                    _save_manifest_unlocked(root, manifest)
                raise OutboxError("Report not found.", code="outbox_entry_not_found")
            if entry.state == "expired":
                if swept:
                    _save_manifest_unlocked(root, manifest)
                return _to_summary(root, entry)
            if entry.state == "received" and entry.status_url is not None:
                should_refresh_status = True
            elif entry.state in {"saved", "uncertain"} and not entry.cancel_requested:
                if entry.local_payload_purged:
                    if entry.status_url is not None:
                        should_refresh_status = True
                    else:
                        raise OutboxError(
                            "This report no longer has local files to retry.",
                            code="outbox_invalid_state",
                        )
                else:
                    entry.next_attempt_at = now
                    entry.last_error_code = None
                    entry.updated_at = now
                    entry.updated_at_iso = _iso_utc(now)
                    _save_manifest_unlocked(root, manifest)
                    should_wake = True
            elif (
                entry.state == "uncertain"
                and entry.cancel_requested
                and entry.status_url is not None
            ):
                should_refresh_status = True
            elif (
                entry.state == "needs_attention"
                and not entry.local_payload_purged
                and entry.last_error_code not in _TERMINAL_NO_RETRY_ERRORS
            ):
                entry.state = "uncertain" if entry.post_started else "saved"
                entry.next_attempt_at = now
                entry.last_error_code = None
                entry.updated_at = now
                entry.updated_at_iso = _iso_utc(now)
                _save_manifest_unlocked(root, manifest)
                should_wake = True
            else:
                if swept:
                    _save_manifest_unlocked(root, manifest)
                raise OutboxError("This report cannot be retried.", code="outbox_invalid_state")
            summary = _to_summary(root, entry)

        if should_refresh_status:
            self.refresh_received_statuses(entry_id=valid_id)
            with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
                manifest = _load_manifest_unlocked(root)
                entry = next((item for item in manifest.entries if item.id == valid_id), None)
                if entry is None:
                    raise OutboxError("Report not found.", code="outbox_entry_not_found")
                return _to_summary(root, entry)
        if should_wake:
            self._wake()
        return summary

    def delete_entry(self, entry_id: str) -> None:
        """Remove a settled report record from outbox.json and purge any lingering files."""
        valid_id = _validate_entry_id(entry_id)
        root = self._root()
        if not os.path.lexists(root):
            raise OutboxError("Report not found.", code="outbox_entry_not_found")
        _ensure_private_root(root, create_lock=True)
        now = self._now()

        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = _load_manifest_unlocked(root)
            _sweep_entries_unlocked(root, manifest, now=now)
            entry = next((item for item in manifest.entries if item.id == valid_id), None)
            if entry is None:
                raise OutboxError("Report not found.", code="outbox_entry_not_found")
            if not _can_delete(entry):
                raise OutboxError(
                    "Cancel this pending report before deleting it.",
                    code="outbox_invalid_state",
                )
            _purge_entry_payloads(root, entry.id)
            manifest.entries = [item for item in manifest.entries if item.id != valid_id]
            _save_manifest_unlocked(root, manifest)

    def bundle_download(self, entry_id: str) -> OutboxBundleDownload:
        """Resolve a verified private local ZIP payload for manual download fallback."""
        valid_id = _validate_entry_id(entry_id)
        root = self._root()
        if not os.path.lexists(root):
            raise OutboxError("Report not found.", code="outbox_entry_not_found")
        _ensure_private_root(root, create_lock=True)
        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = _load_manifest_unlocked(root)
            entry = next((item for item in manifest.entries if item.id == valid_id), None)
            if entry is None:
                raise OutboxError("Report not found.", code="outbox_entry_not_found")
            if entry.local_payload_purged:
                raise OutboxError(
                    "The local diagnostics ZIP has already been removed.",
                    code="outbox_payload_unavailable",
                )
        payloads_dir = root / OUTBOX_PAYLOADS_DIR_NAME
        zip_name = f"{valid_id}.zip"
        zip_path = payloads_dir / zip_name
        if not os.path.lexists(zip_path):
            raise OutboxError(
                "The local diagnostics ZIP is no longer available.",
                code="outbox_payload_unavailable",
            )
        _verify_payloads_dir(payloads_dir, (zip_name,))
        try:
            size = zip_path.stat(follow_symlinks=False).st_size
        except OSError as exc:
            raise OutboxError(
                "The local diagnostics ZIP is no longer available.",
                code="outbox_payload_unavailable",
            ) from exc
        if size > MAX_BUNDLE_BYTES:
            raise OutboxError(
                "The local diagnostics ZIP exceeds the size limit.",
                code="outbox_payload_unavailable",
            )
        return OutboxBundleDownload(
            entry_id=valid_id,
            path=zip_path,
            filename=f"sharecut-diagnostics-{valid_id}.zip",
        )


class DiagnosticsOutboxWorker:
    """Single-concurrency background uploader and status refresher for the host GUI lifespan."""

    def __init__(
        self,
        service: DiagnosticsOutboxService | None = None,
        *,
        poll_seconds: float = _WORKER_POLL_SECONDS,
        status_refresh_seconds: float = _STATUS_REFRESH_INTERVAL_SECONDS,
    ) -> None:
        self._wake_event = threading.Event()
        self.service = service or DiagnosticsOutboxService(on_wake=self.wake)
        self._poll_seconds = poll_seconds
        self._status_refresh_seconds = status_refresh_seconds

    def wake(self) -> None:
        self._wake_event.set()

    def _run(self, stop: threading.Event) -> None:
        last_status_refresh = 0.0
        try:
            self.service.sweep()
        except Exception:
            log.warning("diagnostics outbox startup sweep failed", exc_info=True)

        while not stop.is_set():
            self._wake_event.clear()
            try:
                if os.path.lexists(self.service._root()):
                    while not stop.is_set() and self.service.process_once():
                        pass
                    now = time.monotonic()
                    if (
                        not stop.is_set()
                        and (now - last_status_refresh) >= self._status_refresh_seconds
                    ):
                        self.service.refresh_received_statuses()
                        last_status_refresh = now
            except Timeout:
                pass
            except Exception:
                log.warning("diagnostics outbox worker cycle failed", exc_info=True)

            if stop.is_set():
                return
            self._wake_event.wait(self._poll_seconds)

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        stop = threading.Event()
        self._wake_event.clear()
        thread = threading.Thread(
            target=self._run,
            args=(stop,),
            name="diagnostics-outbox-worker",
            daemon=True,
        )
        thread.start()
        try:
            yield
        finally:
            stop.set()
            self._wake_event.set()
            await asyncio.to_thread(thread.join)
