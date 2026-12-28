"""Pre-POST fencing, claim lifecycle, and receipt polling for the diagnostics outbox."""

from __future__ import annotations

import logging
import os
import secrets
from collections.abc import Callable
from pathlib import Path

from podcast_mcp.services.support.outbox_store import (
    CLAIM_LEASE_SECONDS,
    OUTBOX_LOCK_TIMEOUT_SEC,
    OUTBOX_PAYLOADS_DIR_NAME,
    RECEIPT_TTL_SECONDS,
    ClaimedOutboxEntry,
    PrivacyGuard,
    _OutboxEntryModel,
    backoff_seconds,
    current_relay_origin_or_none,
    ensure_private_root,
    iso_utc,
    load_manifest_unlocked,
    purge_entry_payloads,
    read_bundle_bytes,
    save_manifest_unlocked,
    sweep_entries_unlocked,
    verify_payloads_dir,
)
from podcast_mcp.services.support.report_submission import (
    ReportReceipt,
    ReportStatusUpdate,
    ReportSubmissionError,
)
from podcast_mcp.util.diagnostics_bundle_contract import (
    canonical_report_payload_digest,
    is_valid_idempotency_key,
)
from podcast_mcp.util.file_locks import hold_shared_file_lock
from podcast_mcp.util.registry_privacy import registry_privacy

log = logging.getLogger(__name__)


def _mark_needs_attention(
    entry: _OutboxEntryModel,
    *,
    error_code: str,
    now: float,
    purged: bool = False,
) -> None:
    entry.state = "needs_attention"
    entry.last_error_code = error_code
    if purged:
        entry.local_payload_purged = True
    entry.next_attempt_at = None
    entry.updated_at = now
    entry.updated_at_iso = iso_utc(now)


def _try_claim_candidate(
    payloads_dir: Path,
    entry: _OutboxEntryModel,
    *,
    current_relay: str | None,
    now: float,
    privacy: PrivacyGuard,
) -> tuple[ClaimedOutboxEntry | None, bool]:
    """Validate and lease one candidate entry; returns ``(claimed, manifest_mutated)``."""
    if current_relay != entry.relay_origin:
        _mark_needs_attention(entry, error_code="relay_origin_changed", now=now)
        return None, True

    zip_name = f"{entry.id}.zip"
    txt_name = f"{entry.id}.txt"
    zip_path = payloads_dir / zip_name
    txt_path = payloads_dir / txt_name
    if not os.path.lexists(zip_path) or not os.path.lexists(txt_path):
        _mark_needs_attention(entry, error_code="outbox_payload_missing", now=now, purged=True)
        return None, True

    verify_payloads_dir(payloads_dir, (zip_name, txt_name), privacy=privacy)
    bundle_bytes = read_bundle_bytes(zip_path)
    description = txt_path.read_text(encoding="utf-8")
    digest = canonical_report_payload_digest(description, bundle_bytes)
    if digest != entry.payload_digest:
        _mark_needs_attention(entry, error_code="outbox_payload_changed", now=now)
        return None, True

    claim_token = secrets.token_hex(16)
    previously_started = entry.post_started
    entry.state = "sending"
    entry.claim_token = claim_token
    entry.claim_expires_at = now + CLAIM_LEASE_SECONDS
    entry.attempts += 1
    entry.last_attempt_at = now
    entry.updated_at = now
    entry.updated_at_iso = iso_utc(now)
    assert entry.idempotency_key is not None
    return (
        ClaimedOutboxEntry(
            entry_id=entry.id,
            claim_token=claim_token,
            relay_origin=entry.relay_origin,
            idempotency_key=entry.idempotency_key,
            description=description,
            bundle_bytes=bundle_bytes,
            attempts=entry.attempts,
            previously_post_started=previously_started,
        ),
        True,
    )


def claim_next_due(
    root: Path,
    lock_path: Path,
    *,
    now: float,
    privacy: PrivacyGuard = registry_privacy,
) -> ClaimedOutboxEntry | None:
    """Atomically sweep, recover stale leases, verify integrity, and claim one due entry."""
    if not os.path.lexists(root):
        return None
    ensure_private_root(root, create_lock=True, privacy=privacy)

    with hold_shared_file_lock(lock_path, timeout=OUTBOX_LOCK_TIMEOUT_SEC):
        manifest = load_manifest_unlocked(root, privacy=privacy)
        changed = sweep_entries_unlocked(root, manifest, now=now, privacy=privacy)

        # Enforce max_concurrency = 1 across workers/processes.
        if any(
            item.state == "sending"
            and item.claim_expires_at is not None
            and now < item.claim_expires_at
            for item in manifest.entries
        ):
            if changed:
                save_manifest_unlocked(root, manifest, privacy=privacy)
            return None

        current_relay = current_relay_origin_or_none()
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
            claimed, mutated = _try_claim_candidate(
                payloads_dir,
                entry,
                current_relay=current_relay,
                now=now,
                privacy=privacy,
            )
            changed = changed or mutated
            if claimed is not None:
                break

        if changed:
            save_manifest_unlocked(root, manifest, privacy=privacy)
        return claimed


def _settle_cancelled_entry(
    root: Path,
    entry: _OutboxEntryModel,
    *,
    privacy: PrivacyGuard,
) -> None:
    if entry.post_started:
        entry.state = "uncertain"
        entry.cancelled_in_flight = True
    else:
        entry.state = "cancelled"
        entry.idempotency_key = None
    purge_entry_payloads(root, entry.id, privacy=privacy)
    entry.local_payload_purged = True
    entry.next_attempt_at = None


def release_before_post(
    root: Path,
    lock_path: Path,
    claimed: ClaimedOutboxEntry,
    *,
    now: float,
    error_code: str,
    legacy: bool = False,
    retry_after: float | None = None,
    privacy: PrivacyGuard = registry_privacy,
) -> None:
    """Release an entry lease when capability probe refuses before HTTP POST."""
    with hold_shared_file_lock(lock_path, timeout=OUTBOX_LOCK_TIMEOUT_SEC):
        manifest = load_manifest_unlocked(root, privacy=privacy)
        entry = next((item for item in manifest.entries if item.id == claimed.entry_id), None)
        if entry is None or entry.claim_token != claimed.claim_token:
            return
        entry.claim_token = None
        entry.claim_expires_at = None
        entry.updated_at = now
        entry.updated_at_iso = iso_utc(now)
        if now >= entry.expires_at:
            purge_entry_payloads(root, entry.id, privacy=privacy)
            entry.state = "expired"
            entry.local_payload_purged = True
            entry.idempotency_key = None
            entry.next_attempt_at = None
        elif entry.cancel_requested:
            _settle_cancelled_entry(root, entry, privacy=privacy)
        elif legacy:
            entry.state = "needs_attention"
            entry.last_error_code = error_code
            entry.next_attempt_at = None
        else:
            entry.state = "uncertain" if entry.post_started else "saved"
            entry.last_error_code = error_code
            entry.next_attempt_at = now + backoff_seconds(claimed.attempts, retry_after=retry_after)
        save_manifest_unlocked(root, manifest, privacy=privacy)


def enter_post_fence(
    root: Path,
    lock_path: Path,
    claimed: ClaimedOutboxEntry,
    *,
    now: float,
    privacy: PrivacyGuard = registry_privacy,
) -> bool:
    """Re-verify claim, cancel, expiry, and relay origin under lock before firing POST."""
    with hold_shared_file_lock(lock_path, timeout=OUTBOX_LOCK_TIMEOUT_SEC):
        manifest = load_manifest_unlocked(root, privacy=privacy)
        entry = next((item for item in manifest.entries if item.id == claimed.entry_id), None)
        if entry is None or entry.claim_token != claimed.claim_token:
            return False
        if now >= entry.expires_at:
            purge_entry_payloads(root, entry.id, privacy=privacy)
            entry.state = "expired"
            entry.local_payload_purged = True
            entry.idempotency_key = None
            entry.claim_token = None
            entry.claim_expires_at = None
            entry.next_attempt_at = None
            entry.updated_at = now
            entry.updated_at_iso = iso_utc(now)
            save_manifest_unlocked(root, manifest, privacy=privacy)
            return False
        if entry.cancel_requested or entry.local_payload_purged or entry.state != "sending":
            entry.claim_token = None
            entry.claim_expires_at = None
            entry.next_attempt_at = None
            entry.updated_at = now
            entry.updated_at_iso = iso_utc(now)
            if entry.cancel_requested:
                _settle_cancelled_entry(root, entry, privacy=privacy)
            save_manifest_unlocked(root, manifest, privacy=privacy)
            return False
        if current_relay_origin_or_none() != entry.relay_origin:
            entry.claim_token = None
            entry.claim_expires_at = None
            _mark_needs_attention(entry, error_code="relay_origin_changed", now=now)
            save_manifest_unlocked(root, manifest, privacy=privacy)
            return False
        entry.post_started = True
        entry.updated_at = now
        entry.updated_at_iso = iso_utc(now)
        save_manifest_unlocked(root, manifest, privacy=privacy)
        return True


def commit_post_success(
    root: Path,
    lock_path: Path,
    claimed: ClaimedOutboxEntry,
    receipt: ReportReceipt,
    *,
    now: float,
    privacy: PrivacyGuard = registry_privacy,
) -> None:
    """Record accepted relay receipt, purge local payloads, and clear the idempotency key."""
    with hold_shared_file_lock(lock_path, timeout=OUTBOX_LOCK_TIMEOUT_SEC):
        manifest = load_manifest_unlocked(root, privacy=privacy)
        entry = next((item for item in manifest.entries if item.id == claimed.entry_id), None)
        if entry is None or entry.claim_token != claimed.claim_token:
            return
        purge_entry_payloads(root, entry.id, privacy=privacy)
        now_iso = iso_utc(now)
        receipt_expires = now + RECEIPT_TTL_SECONDS
        entry.state = "published" if receipt.status == "published" else "received"
        entry.support_reference = receipt.support_reference
        entry.status_url = receipt.status_url
        entry.report_status = receipt.status
        entry.issue_url = receipt.issue_url
        entry.accepted_at = now
        entry.accepted_at_iso = now_iso
        entry.receipt_expires_at = receipt_expires
        entry.receipt_expires_at_iso = iso_utc(receipt_expires)
        entry.local_payload_purged = True
        entry.idempotency_key = None
        entry.claim_token = None
        entry.claim_expires_at = None
        entry.next_attempt_at = None
        entry.last_error_code = None
        entry.updated_at = now
        entry.updated_at_iso = now_iso
        save_manifest_unlocked(root, manifest, privacy=privacy)


def commit_post_failure(
    root: Path,
    lock_path: Path,
    claimed: ClaimedOutboxEntry,
    exc: ReportSubmissionError,
    *,
    now: float,
    privacy: PrivacyGuard = registry_privacy,
) -> None:
    """Transition an entry after a failed HTTP POST attempt under lock."""
    with hold_shared_file_lock(lock_path, timeout=OUTBOX_LOCK_TIMEOUT_SEC):
        manifest = load_manifest_unlocked(root, privacy=privacy)
        entry = next((item for item in manifest.entries if item.id == claimed.entry_id), None)
        if entry is None or entry.claim_token != claimed.claim_token:
            return
        entry.claim_token = None
        entry.claim_expires_at = None
        entry.last_error_code = exc.code
        entry.updated_at = now
        entry.updated_at_iso = iso_utc(now)
        if entry.cancel_requested:
            _settle_cancelled_entry(root, entry, privacy=privacy)
        elif exc.outcome == "terminal":
            entry.state = "needs_attention"
            entry.next_attempt_at = None
        elif exc.outcome == "ambiguous":
            entry.state = "uncertain"
            entry.next_attempt_at = now + backoff_seconds(
                claimed.attempts, retry_after=exc.retry_after
            )
        else:
            if not claimed.previously_post_started:
                entry.post_started = False
                entry.state = "saved"
            else:
                entry.state = "uncertain"
            entry.next_attempt_at = now + backoff_seconds(
                claimed.attempts, retry_after=exc.retry_after
            )
        save_manifest_unlocked(root, manifest, privacy=privacy)


def refresh_received_statuses(
    root: Path,
    lock_path: Path,
    *,
    clock: Callable[[], float],
    fetch_status: Callable[..., ReportStatusUpdate],
    entry_id: str | None = None,
    privacy: PrivacyGuard = registry_privacy,
) -> int:
    """Poll read-only status for accepted entries until published or failed."""
    if not os.path.lexists(root):
        return 0
    ensure_private_root(root, create_lock=True, privacy=privacy)
    now = clock()
    targets: list[tuple[str, str, str]] = []
    with hold_shared_file_lock(lock_path, timeout=OUTBOX_LOCK_TIMEOUT_SEC):
        manifest = load_manifest_unlocked(root, privacy=privacy)
        if sweep_entries_unlocked(root, manifest, now=now, privacy=privacy):
            save_manifest_unlocked(root, manifest, privacy=privacy)
        for item in manifest.entries:
            if entry_id is not None and item.id != entry_id:
                continue
            if item.status_url is None:
                continue
            if (item.state == "received" and item.report_status not in {"published", "failed"}) or (
                entry_id is not None and item.state == "uncertain"
            ):
                targets.append((item.id, item.status_url, item.relay_origin))

    updated_count = 0
    for target_id, status_url, relay_origin in targets:
        try:
            update = fetch_status(status_url, relay_url=relay_origin)
        except Exception as exc:
            log.debug(
                "Diagnostics status poll failed for entry %s (%s)",
                target_id,
                type(exc).__name__,
            )
            continue
        now = clock()
        with hold_shared_file_lock(lock_path, timeout=OUTBOX_LOCK_TIMEOUT_SEC):
            manifest = load_manifest_unlocked(root, privacy=privacy)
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
            entry.updated_at_iso = iso_utc(now)
            save_manifest_unlocked(root, manifest, privacy=privacy)
            updated_count += 1
    return updated_count
