"""Durable storage models, privacy verification, and manifest sweep helpers for the diagnostics outbox."""

from __future__ import annotations

import contextlib
import logging
import os
import re
import secrets
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from podcast_mcp import settings
from podcast_mcp.services.support.report_submission import report_relay_url
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.diagnostics_bundle_contract import MAX_BUNDLE_BYTES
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

BASE_BACKOFF_SECONDS = 15.0
MAX_BACKOFF_SECONDS = 3600.0
WORKER_POLL_SECONDS = 5.0
STATUS_REFRESH_INTERVAL_SECONDS = 15.0
_ENTRY_ID_PATTERN = re.compile(r"^outbox-[0-9a-f]{24}$")

PrivacyGuard = Callable[..., AbstractContextManager[object]]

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
TERMINAL_NO_RETRY_ERRORS: frozenset[str] = frozenset(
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


def iso_utc(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _config_dir() -> Path:
    configured = settings.text("PODCAST_CONFIG_DIR")
    if configured:
        return Path(configured).expanduser()
    return host_platform.data_roots().config


def outbox_root(root: Path | None = None) -> Path:
    """Return the anchored root directory for the private diagnostics outbox."""
    target = root if root is not None else (_config_dir() / OUTBOX_DIR_NAME)
    return _anchor_path(target)


def validate_entry_id(entry_id: str) -> str:
    """Validate an outbox entry ID or raise OutboxError('outbox_entry_not_found')."""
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


def verify_existing_root(
    root: Path,
    *,
    locked: bool = True,
    privacy: PrivacyGuard = registry_privacy,
) -> None:
    """Verify an existing outbox directory and control files fail-closed (never tightens).

    Without the lock the manifest is left to the reader that takes it: a save that replaces the
    manifest during the check reads as a file somebody swapped, and Windows deletes the lock file
    each time a holder lets go of it.
    """
    names = (OUTBOX_MANIFEST_NAME, OUTBOX_LOCK_NAME) if locked else (OUTBOX_LOCK_NAME,)
    try:
        existing = tuple(name for name in names if os.path.lexists(root / name))
        try:
            with privacy(root, existing, create=False):
                pass
        except FileNotFoundError:
            if locked:
                raise
            with privacy(root, (), create=False):
                pass
    except (RegistryPrivacyError, OSError) as exc:
        raise _privacy_failure(exc) from None


def ensure_private_root(
    root: Path,
    *,
    create_lock: bool = True,
    privacy: PrivacyGuard = registry_privacy,
) -> None:
    """Verify existing outbox storage or initialize a new private directory + lock file."""
    if os.path.lexists(root):
        verify_existing_root(root, locked=False, privacy=privacy)
        if create_lock and not os.path.lexists(root / OUTBOX_LOCK_NAME):
            try:
                with privacy(root, (OUTBOX_LOCK_NAME,), create=True):
                    pass
            except (RegistryPrivacyError, OSError) as exc:
                raise _privacy_failure(exc) from None
        return
    try:
        names = (OUTBOX_LOCK_NAME,) if create_lock else ()
        with privacy(root, names, create=True):
            pass
    except (RegistryPrivacyError, OSError) as exc:
        raise _privacy_failure(exc) from None


def verify_payloads_dir(
    payloads_dir: Path,
    names: tuple[str, ...] = (),
    *,
    privacy: PrivacyGuard = registry_privacy,
) -> None:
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
        with privacy(payloads_dir, check_names, create=False):
            pass
    except (RegistryPrivacyError, OSError) as exc:
        raise _privacy_failure(exc) from None


def ensure_private_payloads_dir(
    root: Path,
    initial_file: str,
    *,
    privacy: PrivacyGuard = registry_privacy,
) -> Path:
    """Ensure payloads subdirectory exists with verified private permissions."""
    payloads_dir = root / OUTBOX_PAYLOADS_DIR_NAME
    if os.path.lexists(payloads_dir):
        verify_payloads_dir(payloads_dir, privacy=privacy)
        return payloads_dir
    verify_existing_root(root, privacy=privacy)
    try:
        with privacy(payloads_dir, (initial_file,), create=True):
            pass
    except (RegistryPrivacyError, OSError) as exc:
        raise _privacy_failure(exc) from None
    return payloads_dir


def write_private_bytes(path: Path, data: bytes) -> None:
    """Atomically write bytes with 0600 permissions."""
    atomic_write(
        path,
        lambda handle: handle.write(data),
        mode=0o600,
        creation_mode=0o600,
    )


def purge_entry_payloads(
    root: Path,
    entry_id: str,
    *,
    privacy: PrivacyGuard = registry_privacy,
) -> None:
    """Delete local ZIP and description payloads for *entry_id* after verifying storage."""
    payloads_dir = root / OUTBOX_PAYLOADS_DIR_NAME
    if not os.path.lexists(payloads_dir):
        return
    verify_payloads_dir(payloads_dir, (f"{entry_id}.zip", f"{entry_id}.txt"), privacy=privacy)
    for ext in (".zip", ".txt"):
        target = payloads_dir / f"{entry_id}{ext}"
        with contextlib.suppress(FileNotFoundError):
            target.unlink()


def purge_orphan_payloads(
    root: Path,
    entries: list[_OutboxEntryModel],
    *,
    privacy: PrivacyGuard = registry_privacy,
) -> None:
    """Remove leftover payload files not belonging to an active pending entry."""
    payloads_dir = root / OUTBOX_PAYLOADS_DIR_NAME
    if not os.path.lexists(payloads_dir):
        return
    verify_payloads_dir(payloads_dir, privacy=privacy)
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


def load_manifest_unlocked(
    root: Path,
    *,
    privacy: PrivacyGuard = registry_privacy,
) -> _OutboxManifestModel:
    """Read and validate outbox.json assuming caller already holds or opted out of the lock."""
    manifest_path = root / OUTBOX_MANIFEST_NAME
    if not os.path.lexists(manifest_path):
        return _OutboxManifestModel()
    verify_existing_root(root, privacy=privacy)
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


def save_manifest_unlocked(
    root: Path,
    manifest: _OutboxManifestModel,
    *,
    privacy: PrivacyGuard = registry_privacy,
) -> None:
    """Atomically write outbox.json under lock with privacy re-verification."""
    verify_existing_root(root, privacy=privacy)
    manifest_path = root / OUTBOX_MANIFEST_NAME
    write_text_atomic(
        manifest_path,
        manifest.model_dump_json(indent=2) + "\n",
        mode=0o600,
        creation_mode=0o600,
    )
    verify_existing_root(root, privacy=privacy)


def backoff_seconds(attempts: int, *, retry_after: float | None = None) -> float:
    """Compute jittered exponential retry delay capped at MAX_BACKOFF_SECONDS."""
    exponent = max(0, attempts - 1)
    base = min(MAX_BACKOFF_SECONDS, BASE_BACKOFF_SECONDS * (2**exponent))
    jitter = 0.8 + (secrets.randbelow(401) / 1000.0)
    delay = min(MAX_BACKOFF_SECONDS, base * jitter)
    if retry_after is not None and retry_after > 0:
        return min(MAX_BACKOFF_SECONDS, max(delay, retry_after))
    return delay


def read_bundle_bytes(path: Path) -> bytes:
    """Read bundle bytes enforcing MAX_BUNDLE_BYTES without slurping unbounded input."""
    with path.open("rb") as source:
        data = source.read(MAX_BUNDLE_BYTES + 1)
    if len(data) > MAX_BUNDLE_BYTES:
        raise OutboxError(
            "diagnostics bundle must be at most 5 MiB", code="report_bundle_too_large"
        )
    return data


def current_relay_origin_or_none() -> str | None:
    """Return configured report relay URL or None when unset/invalid."""
    try:
        return report_relay_url()
    except ValueError:
        return None


def _sweep_entry_unlocked(
    root: Path,
    entry: _OutboxEntryModel,
    *,
    now: float,
    privacy: PrivacyGuard,
) -> tuple[bool, bool]:
    """Return ``(keep_entry, mutated)`` for a single manifest entry during sweep."""
    changed = False
    if entry.state in {"received", "published"}:
        if not entry.local_payload_purged:
            purge_entry_payloads(root, entry.id, privacy=privacy)
            entry.local_payload_purged = True
            entry.idempotency_key = None
            changed = True
        if entry.receipt_expires_at is not None and now >= entry.receipt_expires_at:
            purge_entry_payloads(root, entry.id, privacy=privacy)
            return False, True
        return True, changed

    if entry.state in {"cancelled", "expired"}:
        if not entry.local_payload_purged:
            purge_entry_payloads(root, entry.id, privacy=privacy)
            entry.local_payload_purged = True
            entry.idempotency_key = None
            changed = True
        if (now - entry.queued_at) >= RECEIPT_TTL_SECONDS:
            purge_entry_payloads(root, entry.id, privacy=privacy)
            return False, True
        return True, changed

    if entry.state == "sending" and (
        entry.claim_expires_at is None or now >= entry.claim_expires_at
    ):
        entry.claim_token = None
        entry.claim_expires_at = None
        entry.updated_at = now
        entry.updated_at_iso = iso_utc(now)
        if entry.cancel_requested:
            if entry.post_started:
                entry.state = "uncertain"
                entry.cancelled_in_flight = True
            else:
                entry.state = "cancelled"
                entry.idempotency_key = None
            entry.next_attempt_at = None
            purge_entry_payloads(root, entry.id, privacy=privacy)
            entry.local_payload_purged = True
        elif entry.post_started:
            entry.state = "uncertain"
            entry.next_attempt_at = now
        else:
            entry.state = "saved"
            entry.next_attempt_at = now
        changed = True

    if entry.state != "sending" and now >= entry.expires_at:
        purge_entry_payloads(root, entry.id, privacy=privacy)
        entry.state = "expired"
        entry.local_payload_purged = True
        entry.idempotency_key = None
        entry.claim_token = None
        entry.claim_expires_at = None
        entry.next_attempt_at = None
        entry.updated_at = now
        entry.updated_at_iso = iso_utc(now)
        changed = True

    return True, changed


def sweep_entries_unlocked(
    root: Path,
    manifest: _OutboxManifestModel,
    *,
    now: float,
    privacy: PrivacyGuard = registry_privacy,
) -> bool:
    """Enforce 7d pending expiry, 30d receipt/history expiry, stale leases, and orphan purge."""
    changed = False
    kept: list[_OutboxEntryModel] = []
    for entry in manifest.entries:
        keep, mutated = _sweep_entry_unlocked(root, entry, now=now, privacy=privacy)
        if mutated:
            changed = True
        if keep:
            kept.append(entry)
    if len(kept) != len(manifest.entries):
        manifest.entries = kept
        changed = True
    purge_orphan_payloads(root, manifest.entries, privacy=privacy)
    return changed


def can_retry(entry: _OutboxEntryModel) -> bool:
    if entry.state == "received":
        return entry.status_url is not None and entry.report_status not in {"published", "failed"}
    if entry.state in {"saved", "uncertain"}:
        if entry.cancel_requested:
            return entry.status_url is not None
        return not entry.local_payload_purged or entry.status_url is not None
    if entry.state == "needs_attention":
        return (
            not entry.local_payload_purged and entry.last_error_code not in TERMINAL_NO_RETRY_ERRORS
        )
    return False


def can_cancel(entry: _OutboxEntryModel) -> bool:
    if entry.state in {"saved", "sending", "needs_attention"}:
        return True
    return entry.state == "uncertain" and not entry.cancel_requested


def can_discard_local(entry: _OutboxEntryModel) -> bool:
    return entry.state in {"uncertain", "needs_attention"} and not entry.local_payload_purged


def can_delete(entry: _OutboxEntryModel) -> bool:
    if entry.state in {"received", "published", "cancelled", "expired", "needs_attention"}:
        return True
    return entry.state == "uncertain" and entry.local_payload_purged


def to_summary(root: Path, entry: _OutboxEntryModel) -> OutboxEntrySummary:
    """Build sanitized OutboxEntrySummary without exposing keys or local paths."""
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
        can_retry=can_retry(entry),
        can_cancel=can_cancel(entry),
        can_discard_local=can_discard_local(entry) and has_payload,
        can_delete=can_delete(entry),
        last_error_code=entry.last_error_code,
        support_reference=entry.support_reference,
        status_url=entry.status_url,
        report_status=entry.report_status,
        issue_url=entry.issue_url,
        accepted_at=entry.accepted_at_iso,
        receipt_expires_at=entry.receipt_expires_at_iso,
    )


def used_outbox_bytes(root: Path, manifest: _OutboxManifestModel) -> int:
    """Measure local outbox payload footprint in bytes."""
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
