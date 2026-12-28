"""Private app-data offline diagnostics outbox with explicit opt-in, atomic cancel, and expiry."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import secrets
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from filelock import Timeout

from podcast_mcp.services.support.outbox_delivery import (
    claim_next_due as _claim_next_due,
)
from podcast_mcp.services.support.outbox_delivery import (
    commit_post_failure as _commit_post_failure_op,
)
from podcast_mcp.services.support.outbox_delivery import (
    commit_post_success as _commit_post_success_op,
)
from podcast_mcp.services.support.outbox_delivery import (
    enter_post_fence as _enter_post_fence_op,
)
from podcast_mcp.services.support.outbox_delivery import (
    refresh_received_statuses as _refresh_received_statuses,
)
from podcast_mcp.services.support.outbox_delivery import (
    release_before_post as _release_before_post_op,
)
from podcast_mcp.services.support.outbox_store import (
    CLAIM_LEASE_SECONDS,
    MAX_OUTBOX_BYTES,
    MAX_PENDING_ENTRIES,
    MAX_TOTAL_ENTRIES,
    OUTBOX_DIR_NAME,
    OUTBOX_LOCK_NAME,
    OUTBOX_LOCK_TIMEOUT_SEC,
    OUTBOX_MANIFEST_NAME,
    OUTBOX_PAYLOADS_DIR_NAME,
    PENDING_OUTBOX_STATES,
    PENDING_TTL_SECONDS,
    RECEIPT_TTL_SECONDS,
    STATUS_REFRESH_INTERVAL_SECONDS,
    TERMINAL_NO_RETRY_ERRORS,
    WORKER_POLL_SECONDS,
    ClaimedOutboxEntry,
    ConsentRecord,
    OutboxBundleDownload,
    OutboxEntrySummary,
    OutboxError,
    OutboxListSnapshot,
    OutboxState,
    _ConsentModel,
    _OutboxEntryModel,
    _OutboxManifestModel,
    can_delete,
    ensure_private_payloads_dir,
    ensure_private_root,
    iso_utc,
    load_manifest_unlocked,
    outbox_root,
    purge_entry_payloads,
    read_bundle_bytes,
    save_manifest_unlocked,
    sweep_entries_unlocked,
    to_summary,
    used_outbox_bytes,
    validate_entry_id,
    verify_existing_root,
    verify_payloads_dir,
    write_private_bytes,
)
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
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.diagnostics_bundle_contract import (
    MAX_BUNDLE_BYTES,
    canonical_report_payload_digest,
    generate_idempotency_key,
    validate_diagnostics_bundle,
)
from podcast_mcp.util.file_locks import hold_shared_file_lock
from podcast_mcp.util.registry_privacy import registry_privacy

log = logging.getLogger(__name__)

__all__ = [
    "CLAIM_LEASE_SECONDS",
    "MAX_OUTBOX_BYTES",
    "MAX_PENDING_ENTRIES",
    "MAX_TOTAL_ENTRIES",
    "OUTBOX_DIR_NAME",
    "OUTBOX_LOCK_NAME",
    "OUTBOX_LOCK_TIMEOUT_SEC",
    "OUTBOX_MANIFEST_NAME",
    "OUTBOX_PAYLOADS_DIR_NAME",
    "PENDING_OUTBOX_STATES",
    "PENDING_TTL_SECONDS",
    "RECEIPT_TTL_SECONDS",
    "ClaimedOutboxEntry",
    "ConsentRecord",
    "DiagnosticsOutboxService",
    "DiagnosticsOutboxWorker",
    "OutboxBundleDownload",
    "OutboxEntrySummary",
    "OutboxError",
    "OutboxListSnapshot",
    "OutboxState",
    "outbox_root",
    "registry_privacy",
]


def _check_outbox_capacity_unlocked(
    root: Path,
    manifest: _OutboxManifestModel,
    *,
    payload_bytes: int,
) -> None:
    pending_total = sum(1 for item in manifest.entries if item.state in PENDING_OUTBOX_STATES)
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
    if used_outbox_bytes(root, manifest) + payload_bytes > MAX_OUTBOX_BYTES:
        raise OutboxError(
            "Saved reports have reached the local storage limit. Cancel or delete an older report before saving another.",
            code="outbox_full",
        )


def _apply_retry_unlocked(
    entry: _OutboxEntryModel,
    *,
    now: float,
) -> tuple[bool, bool, bool]:
    """Validate and apply an in-lock retry transition.

    Returns ``(should_refresh_status, should_wake, manifest_mutated)``.
    """
    if entry.state == "received" and entry.status_url is not None:
        return True, False, False
    if entry.state in {"saved", "uncertain"} and not entry.cancel_requested:
        if entry.local_payload_purged:
            if entry.status_url is not None:
                return True, False, False
            raise OutboxError(
                "This report no longer has local files to retry.",
                code="outbox_invalid_state",
            )
        entry.next_attempt_at = now
        entry.last_error_code = None
        entry.updated_at = now
        entry.updated_at_iso = iso_utc(now)
        return False, True, True
    if entry.state == "uncertain" and entry.cancel_requested and entry.status_url is not None:
        return True, False, False
    if (
        entry.state == "needs_attention"
        and not entry.local_payload_purged
        and entry.last_error_code not in TERMINAL_NO_RETRY_ERRORS
    ):
        entry.state = "uncertain" if entry.post_started else "saved"
        entry.next_attempt_at = now
        entry.last_error_code = None
        entry.updated_at = now
        entry.updated_at_iso = iso_utc(now)
        return False, True, True
    raise OutboxError("This report cannot be retried.", code="outbox_invalid_state")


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
        manifest = self._read_manifest(root)
        now = self._now()
        return sum(
            1
            for entry in manifest.entries
            if entry.state in PENDING_OUTBOX_STATES and now < entry.expires_at
        )

    def _read_manifest(self, root: Path) -> _OutboxManifestModel:
        """The manifest of an existing outbox, without creating a lock file that isn't there."""
        verify_existing_root(root, locked=False, privacy=registry_privacy)
        lock_path = self._lock_path(root)
        if not os.path.lexists(lock_path):
            return load_manifest_unlocked(root, privacy=registry_privacy)
        with hold_shared_file_lock(lock_path, timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            return load_manifest_unlocked(root, privacy=registry_privacy)

    def is_known_status_url(self, status_url: str) -> bool:
        """Return True when *status_url* belongs to a durable outbox record."""
        root = self._root()
        if not os.path.lexists(root) or not os.path.lexists(root / OUTBOX_MANIFEST_NAME):
            return False
        try:
            manifest = self._read_manifest(root)
        except (OutboxError, OSError):
            return False
        return any(entry.status_url == status_url for entry in manifest.entries)

    def list_entries(self) -> OutboxListSnapshot:
        """Return sanitized summaries + pending count; sweeps expiry when storage exists."""
        root = self._root()
        if not os.path.lexists(root):
            return OutboxListSnapshot(entries=(), pending_count=0)
        ensure_private_root(root, create_lock=True, privacy=registry_privacy)
        now = self._now()
        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = load_manifest_unlocked(root, privacy=registry_privacy)
            if sweep_entries_unlocked(root, manifest, now=now, privacy=registry_privacy):
                save_manifest_unlocked(root, manifest, privacy=registry_privacy)
            ordered = sorted(manifest.entries, key=lambda item: item.queued_at, reverse=True)
            summaries = tuple(to_summary(root, entry) for entry in ordered)
        pending = sum(1 for item in summaries if item.state in PENDING_OUTBOX_STATES)
        return OutboxListSnapshot(entries=summaries, pending_count=pending)

    def sweep(self) -> int:
        """Recover stale leases, enforce 7d/30d expiry, and purge orphan payloads."""
        root = self._root()
        if not os.path.lexists(root):
            return 0
        ensure_private_root(root, create_lock=True, privacy=registry_privacy)
        now = self._now()
        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = load_manifest_unlocked(root, privacy=registry_privacy)
            if sweep_entries_unlocked(root, manifest, now=now, privacy=registry_privacy):
                save_manifest_unlocked(root, manifest, privacy=registry_privacy)
            return len(manifest.entries)

    def _validate_enqueue_inputs(
        self,
        bundle_path: Path,
        *,
        description: str,
        consent: bool,
        deferred_consent: bool,
        probe_relay: bool,
    ) -> tuple[str, bytes, str, str]:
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
        bundle_bytes = read_bundle_bytes(bundle_path)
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
        return stripped, bundle_bytes, preview.app_version, relay_url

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
        stripped, bundle_bytes, app_version, relay_url = self._validate_enqueue_inputs(
            bundle_path,
            description=description,
            consent=consent,
            deferred_consent=deferred_consent,
            probe_relay=probe_relay,
        )
        desc_bytes = stripped.encode("utf-8")
        payload_digest = canonical_report_payload_digest(stripped, bundle_bytes)
        idempotency_key = generate_idempotency_key()
        entry_id = f"outbox-{secrets.token_hex(12)}"

        root = self._root()
        ensure_private_root(root, create_lock=True, privacy=registry_privacy)
        now = self._now()

        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = load_manifest_unlocked(root, privacy=registry_privacy)
            sweep_entries_unlocked(root, manifest, now=now, privacy=registry_privacy)
            _check_outbox_capacity_unlocked(
                root, manifest, payload_bytes=len(bundle_bytes) + len(desc_bytes)
            )

            zip_name = f"{entry_id}.zip"
            txt_name = f"{entry_id}.txt"
            payloads_dir = ensure_private_payloads_dir(root, zip_name, privacy=registry_privacy)
            try:
                write_private_bytes(payloads_dir / zip_name, bundle_bytes)
                write_private_bytes(payloads_dir / txt_name, desc_bytes)
                verify_payloads_dir(payloads_dir, (zip_name, txt_name), privacy=registry_privacy)
            except OutboxError:
                with contextlib.suppress(OSError):
                    (payloads_dir / zip_name).unlink(missing_ok=True)
                    (payloads_dir / txt_name).unlink(missing_ok=True)
                raise

            expires_at = now + PENDING_TTL_SECONDS
            now_iso = iso_utc(now)
            record = _OutboxEntryModel(
                id=entry_id,
                state="saved",
                queued_at=now,
                queued_at_iso=now_iso,
                expires_at=expires_at,
                expires_at_iso=iso_utc(expires_at),
                updated_at=now,
                updated_at_iso=now_iso,
                relay_origin=relay_url,
                payload_digest=payload_digest,
                bundle_size_bytes=len(bundle_bytes),
                description_size_bytes=len(desc_bytes),
                app_version=app_version,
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
            save_manifest_unlocked(root, manifest, privacy=registry_privacy)
            summary = to_summary(root, record)

        self._wake()
        return summary

    def claim_next_due(self) -> ClaimedOutboxEntry | None:
        """Atomically sweep, recover stale leases, verify integrity, and claim one due entry."""
        root = self._root()
        return _claim_next_due(
            root, self._lock_path(root), now=self._now(), privacy=registry_privacy
        )

    def _release_before_post(
        self,
        claimed: ClaimedOutboxEntry,
        *,
        error_code: str,
        legacy: bool = False,
        retry_after: float | None = None,
    ) -> None:
        root = self._root()
        _release_before_post_op(
            root,
            self._lock_path(root),
            claimed,
            now=self._now(),
            error_code=error_code,
            legacy=legacy,
            retry_after=retry_after,
            privacy=registry_privacy,
        )

    def _enter_post_fence(self, claimed: ClaimedOutboxEntry) -> bool:
        """Re-verify claim, cancel, expiry, and relay origin under lock before firing POST."""
        root = self._root()
        return _enter_post_fence_op(
            root, self._lock_path(root), claimed, now=self._now(), privacy=registry_privacy
        )

    def _commit_post_success(self, claimed: ClaimedOutboxEntry, receipt: ReportReceipt) -> None:
        root = self._root()
        _commit_post_success_op(
            root,
            self._lock_path(root),
            claimed,
            receipt,
            now=self._now(),
            privacy=registry_privacy,
        )

    def _commit_post_failure(self, claimed: ClaimedOutboxEntry, exc: ReportSubmissionError) -> None:
        root = self._root()
        _commit_post_failure_op(
            root,
            self._lock_path(root),
            claimed,
            exc,
            now=self._now(),
            privacy=registry_privacy,
        )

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
        return _refresh_received_statuses(
            root,
            self._lock_path(root),
            clock=self._clock,
            fetch_status=self._fetch_status,
            entry_id=entry_id,
            privacy=registry_privacy,
        )

    @contextmanager
    def _swept_entry(
        self, entry_id: str
    ) -> Iterator[tuple[Path, _OutboxManifestModel, _OutboxEntryModel, float]]:
        valid_id = validate_entry_id(entry_id)
        root = self._root()
        if not os.path.lexists(root):
            raise OutboxError("Report not found.", code="outbox_entry_not_found")
        ensure_private_root(root, create_lock=True, privacy=registry_privacy)
        now = self._now()
        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = load_manifest_unlocked(root, privacy=registry_privacy)
            sweep_entries_unlocked(root, manifest, now=now, privacy=registry_privacy)
            entry = next((item for item in manifest.entries if item.id == valid_id), None)
            if entry is None:
                raise OutboxError("Report not found.", code="outbox_entry_not_found")
            yield root, manifest, entry, now

    def cancel(self, entry_id: str) -> OutboxEntrySummary:
        """Atomically cancel a pending upload or stop future retries if already in flight."""
        with self._swept_entry(entry_id) as (root, manifest, entry, now):
            if entry.state in {"received", "published", "cancelled", "expired"}:
                raise OutboxError(
                    "This report can no longer be cancelled.", code="outbox_invalid_state"
                )
            now_iso = iso_utc(now)
            purge_entry_payloads(root, entry.id, privacy=registry_privacy)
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
            save_manifest_unlocked(root, manifest, privacy=registry_privacy)
            return to_summary(root, entry)

    def discard_local_payload(self, entry_id: str) -> OutboxEntrySummary:
        """Purge local ZIP and description while keeping minimal reconciliation metadata."""
        with self._swept_entry(entry_id) as (root, manifest, entry, now):
            if entry.state not in {"uncertain", "needs_attention"}:
                raise OutboxError(
                    "Local files can only be discarded for reports that need attention or could not be confirmed.",
                    code="outbox_invalid_state",
                )
            purge_entry_payloads(root, entry.id, privacy=registry_privacy)
            entry.local_payload_purged = True
            entry.idempotency_key = None
            entry.next_attempt_at = None
            entry.updated_at = now
            entry.updated_at_iso = iso_utc(now)
            save_manifest_unlocked(root, manifest, privacy=registry_privacy)
            return to_summary(root, entry)

    def retry_now(self, entry_id: str) -> OutboxEntrySummary:
        """Schedule an eligible entry for immediate retry or refresh a received receipt."""
        valid_id = validate_entry_id(entry_id)
        root = self._root()
        if not os.path.lexists(root):
            raise OutboxError("Report not found.", code="outbox_entry_not_found")
        ensure_private_root(root, create_lock=True, privacy=registry_privacy)
        now = self._now()

        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = load_manifest_unlocked(root, privacy=registry_privacy)
            swept = sweep_entries_unlocked(root, manifest, now=now, privacy=registry_privacy)
            entry = next((item for item in manifest.entries if item.id == valid_id), None)
            if entry is None:
                if swept:
                    save_manifest_unlocked(root, manifest, privacy=registry_privacy)
                raise OutboxError("Report not found.", code="outbox_entry_not_found")
            if entry.state == "expired":
                if swept:
                    save_manifest_unlocked(root, manifest, privacy=registry_privacy)
                return to_summary(root, entry)
            try:
                should_refresh_status, should_wake, mutated = _apply_retry_unlocked(entry, now=now)
            except OutboxError:
                if swept:
                    save_manifest_unlocked(root, manifest, privacy=registry_privacy)
                raise
            if mutated:
                save_manifest_unlocked(root, manifest, privacy=registry_privacy)
            summary = to_summary(root, entry)

        if should_refresh_status:
            self.refresh_received_statuses(entry_id=valid_id)
            with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
                manifest = load_manifest_unlocked(root, privacy=registry_privacy)
                entry = next((item for item in manifest.entries if item.id == valid_id), None)
                if entry is None:
                    raise OutboxError("Report not found.", code="outbox_entry_not_found")
                return to_summary(root, entry)
        if should_wake:
            self._wake()
        return summary

    def delete_entry(self, entry_id: str) -> None:
        """Remove a settled report record from outbox.json and purge any lingering files."""
        with self._swept_entry(entry_id) as (root, manifest, entry, _):
            if not can_delete(entry):
                raise OutboxError(
                    "Cancel this pending report before deleting it.",
                    code="outbox_invalid_state",
                )
            purge_entry_payloads(root, entry.id, privacy=registry_privacy)
            manifest.entries = [item for item in manifest.entries if item.id != entry.id]
            save_manifest_unlocked(root, manifest, privacy=registry_privacy)

    def bundle_download(self, entry_id: str) -> OutboxBundleDownload:
        """Resolve a verified private local ZIP payload for manual download fallback."""
        valid_id = validate_entry_id(entry_id)
        root = self._root()
        if not os.path.lexists(root):
            raise OutboxError("Report not found.", code="outbox_entry_not_found")
        ensure_private_root(root, create_lock=True, privacy=registry_privacy)
        with hold_shared_file_lock(self._lock_path(root), timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = load_manifest_unlocked(root, privacy=registry_privacy)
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
        verify_payloads_dir(payloads_dir, (zip_name,), privacy=registry_privacy)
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
        poll_seconds: float = WORKER_POLL_SECONDS,
        status_refresh_seconds: float = STATUS_REFRESH_INTERVAL_SECONDS,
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
