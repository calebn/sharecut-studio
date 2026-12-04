"""Operator-only lookup of diagnostics report receipts in the relay SQLite store."""

from __future__ import annotations

import contextlib
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from podcast_mcp.util.diagnostics_bundle_contract import (
    REPORT_RETENTION_DAYS,
    is_valid_support_reference,
    normalize_support_reference,
)
from podcast_mcp.util.sqlite_open import open_sqlite

_RETENTION_SECONDS = REPORT_RETENTION_DAYS * 86400


def _iso_utc(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _with_empty_uri_authority(uri: str) -> str:
    prefix = "file://"
    if uri.startswith(prefix) and not uri.startswith("file:///"):
        return "file:////" + uri[len(prefix) :]
    return uri


def lookup_report_by_reference(
    root: Path, reference: str, *, now: float | None = None
) -> dict[str, Any]:
    """Resolve an operator support reference without creating DB files or taking a writer lock.

    Never returns internal ``report_id``, client IP, raw description, or idempotency key material.
    """
    normalized = normalize_support_reference(reference)
    if not is_valid_support_reference(normalized):
        return {
            "outcome": "invalid_reference",
            "support_reference": normalized,
            "message": "Support reference must match R-XXXX-XXXX.",
        }

    db_path = root / "reports.sqlite3"
    if not db_path.is_file():
        return {
            "outcome": "not_found",
            "support_reference": normalized,
            "message": (
                "No report store was found at this path. Reports expire after 30 days "
                "(tombstones after 37 days); if it was published, search GitHub issues "
                "for the support reference."
            ),
        }

    current_now = time.time() if now is None else now
    uri = f"{_with_empty_uri_authority(db_path.resolve().as_uri())}?mode=ro"
    with contextlib.closing(open_sqlite(uri, uri=True, busy_timeout_ms=10_000)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        report_row: tuple[str, str | None, float, int] | None = None
        if "reports" in tables:
            columns = {row[1] for row in db.execute("PRAGMA table_info(reports)")}
            if "support_reference" in columns:
                report_row = db.execute(
                    "SELECT state, issue_url, created, attempts FROM reports "
                    "WHERE support_reference = ?",
                    (normalized,),
                ).fetchone()

        key_row: tuple[float, float, float, int] | None = None
        if report_row is None and "idempotency_keys" in tables:
            key_row = db.execute(
                "SELECT created, expires_at, tombstone_until, expired FROM idempotency_keys "
                "WHERE support_reference = ?",
                (normalized,),
            ).fetchone()

    if report_row is not None:
        state, issue_url, created, attempts = report_row
        expires_at = created + _RETENTION_SECONDS
        if current_now - created < _RETENTION_SECONDS:
            mapped_status = "queued" if state == "publishing" else state
            return {
                "outcome": "found",
                "support_reference": normalized,
                "status": mapped_status,
                "internal_state": state,
                "created_at": _iso_utc(created),
                "expires_at": _iso_utc(expires_at),
                "issue_url": issue_url,
                "attempts": int(attempts),
            }
        return {
            "outcome": "expired",
            "support_reference": normalized,
            "created_at": _iso_utc(created),
            "expires_at": _iso_utc(expires_at),
            "issue_url": None,
            "message": (
                "This report expired after 30 days and its retained bundle/details are no "
                "longer active. If the report was published, search GitHub issues for the "
                "support reference."
            ),
        }

    if key_row is not None:
        key_created, key_expires_at, _tombstone_until, _expired = key_row
        return {
            "outcome": "expired",
            "support_reference": normalized,
            "created_at": _iso_utc(key_created),
            "expires_at": _iso_utc(key_expires_at),
            "issue_url": None,
            "message": (
                "This report expired after 30 days and its retained bundle/details were "
                "removed. If the report was published, search GitHub issues for the "
                "support reference."
            ),
        }

    return {
        "outcome": "not_found",
        "support_reference": normalized,
        "message": (
            "No active or tombstone record was found for this support reference. "
            "Reports expire after 30 days (tombstones after 37 days); if it was published, "
            "search GitHub issues for the support reference."
        ),
    }


def format_report_lookup(result: dict[str, Any]) -> str:
    """Format a lookup result dictionary into human-readable lines without secrets."""
    outcome = result["outcome"]
    ref = result["support_reference"]
    if outcome == "found":
        lines = [
            f"Support reference: {ref}",
            f"Status: {result['status']} (internal: {result['internal_state']})",
            f"Created: {result['created_at']}",
            f"Expires: {result['expires_at']}",
            f"Attempts: {result['attempts']}",
        ]
        if result.get("issue_url"):
            lines.append(f"Issue URL: {result['issue_url']}")
        return "\n".join(lines)
    if outcome == "expired":
        return (
            f"Support reference: {ref}\n"
            f"Status: expired\n"
            f"Created: {result['created_at']}\n"
            f"Expired: {result['expires_at']}\n"
            f"{result['message']}"
        )
    return f"Support reference: {ref}\nStatus: {outcome}\n{result['message']}"
