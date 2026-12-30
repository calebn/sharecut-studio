"""Public, opt-in diagnostics intake with durable local queue and issue publishing."""

from __future__ import annotations

import argparse
import base64
import binascii
import http.client
import json
import os
import secrets
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from podcast_mcp import settings
from podcast_mcp.util.diagnostics_bundle_contract import (
    IDEMPOTENCY_TOMBSTONE_DAYS,
    REPORT_INTAKE_VERSION,
    REPORT_RETENTION_DAYS,
    canonical_report_payload_digest,
    generate_support_reference,
    hash_idempotency_key,
    is_valid_idempotency_key,
    validate_diagnostics_bundle,
)
from podcast_mcp.util.file_locks import try_hold_flock
from podcast_mcp.util.relay_protocol.report_lookup import (
    format_report_lookup,
    lookup_report_by_reference,
)
from podcast_mcp.util.sqlite_open import open_sqlite
from podcast_mcp.util.sqlite_tx import immediate_transaction

router = APIRouter()
_BODY_LIMIT = 7 * 1024 * 1024  # Base64 overhead above the 5 MiB ZIP cap.
_RETENTION_SECONDS = REPORT_RETENTION_DAYS * 86400
_IDEMPOTENCY_TOMBSTONE_SECONDS = IDEMPOTENCY_TOMBSTONE_DAYS * 86400
_TITLE_LIMIT = 180


class PublishError(RuntimeError):
    def __init__(self, status: int, *, retryable: bool = False, retry_after: float = 0) -> None:
        super().__init__(f"GitHub issue creation failed ({status})")
        self.status = status
        self.retryable = retryable
        self.retry_after = retry_after


@contextmanager
def _publisher_lock(root: Path) -> Iterator[bool]:
    """Keep one publisher per store, including during slow GitHub reconciliation."""
    with try_hold_flock(root / "reports.publish.lock") as acquired:
        yield acquired


class ReportRequest(BaseModel):
    description: str = Field(min_length=10, max_length=4000)
    bundle: str = Field(min_length=1)
    consent: bool
    proof_of_work: str | None = Field(default=None, max_length=256)
    idempotency_key: str | None = Field(default=None, max_length=128)


def _settings() -> tuple[Path, str, str]:
    root = settings.text("PODCAST_REPORT_STORE")
    public = settings.value("PODCAST_REPORT_PUBLIC_BASE_URL").rstrip("/")
    token = settings.value("PODCAST_REPORT_GITHUB_TOKEN")
    parsed = urlparse(public)
    if (
        not root
        or not token
        or not parsed.netloc
        or (
            parsed.scheme != "https"
            and not (
                parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
            )
        )
    ):
        raise HTTPException(503, "report intake is not configured")
    return Path(root), public, token


@contextmanager
def _db(root: Path) -> Iterator[sqlite3.Connection]:
    root.mkdir(parents=True, exist_ok=True)
    db = open_sqlite(root / "reports.sqlite3", busy_timeout_ms=10_000)
    try:
        columns = {row[1] for row in db.execute("PRAGMA table_info(reports)")}
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        indexes = {
            row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='index'")
        }
        needs_migration = (
            not {"claim_token", "post_started", "support_reference"}.issubset(columns)
            or "idempotency_keys" not in tables
            or not {
                "idx_reports_support_reference",
                "idx_idempotency_tombstone",
                "idx_idempotency_report_id",
            }.issubset(indexes)
        )
        if needs_migration:
            with immediate_transaction(db):
                db.execute(
                    "CREATE TABLE IF NOT EXISTS reports (id TEXT PRIMARY KEY, created REAL NOT NULL, "
                    "day TEXT NOT NULL, ip TEXT NOT NULL, description TEXT NOT NULL, "
                    "state TEXT NOT NULL, issue_url TEXT, attempts INTEGER NOT NULL DEFAULT 0, "
                    "claimed REAL NOT NULL DEFAULT 0, next_attempt REAL NOT NULL DEFAULT 0, "
                    "claim_token TEXT, post_started INTEGER NOT NULL DEFAULT 0, "
                    "support_reference TEXT)"
                )
                columns = {row[1] for row in db.execute("PRAGMA table_info(reports)")}
                if "claim_token" not in columns:
                    db.execute("ALTER TABLE reports ADD COLUMN claim_token TEXT")
                if "post_started" not in columns:
                    db.execute(
                        "ALTER TABLE reports ADD COLUMN post_started INTEGER NOT NULL DEFAULT 0"
                    )
                if "support_reference" not in columns:
                    db.execute("ALTER TABLE reports ADD COLUMN support_reference TEXT")
                db.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_reports_support_reference "
                    "ON reports(support_reference) WHERE support_reference IS NOT NULL"
                )
                db.execute(
                    "CREATE TABLE IF NOT EXISTS idempotency_keys ("
                    "key_hash TEXT PRIMARY KEY, "
                    "payload_digest TEXT NOT NULL, "
                    "report_id TEXT NOT NULL, "
                    "support_reference TEXT NOT NULL, "
                    "created REAL NOT NULL, "
                    "expires_at REAL NOT NULL, "
                    "tombstone_until REAL NOT NULL, "
                    "expired INTEGER NOT NULL DEFAULT 0)"
                )
                db.execute(
                    "CREATE INDEX IF NOT EXISTS idx_idempotency_tombstone "
                    "ON idempotency_keys(tombstone_until)"
                )
                db.execute(
                    "CREATE INDEX IF NOT EXISTS idx_idempotency_report_id "
                    "ON idempotency_keys(report_id)"
                )
        yield db
    finally:
        db.close()


def _existing_issue(token: str, report_id: str, created: float) -> str | None:
    """Reconcile a crash after GitHub accepted an issue but before local commit."""
    marker = f"sharecut-report-id:{report_id}"
    conn = http.client.HTTPSConnection("api.github.com", timeout=15)
    try:
        for page in range(1, 21):
            conn.request(
                "GET",
                f"/repos/calebn/sharecut-studio/issues?state=all&labels=beta-report&per_page=100&page={page}",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                    "User-Agent": "sharecut-report-relay",
                },
            )
            response = conn.getresponse()
            body = response.read(1024 * 1024)
            if response.status != 200:
                raise RuntimeError(f"GitHub issue reconciliation failed ({response.status})")
            rows = json.loads(body)
            if not isinstance(rows, list):
                raise RuntimeError("GitHub returned invalid issue list")
            for row in rows:
                if marker in (row.get("body") or ""):
                    return str(row["html_url"])
            if not rows or len(rows) < 100:
                return None
            oldest = min(
                datetime.fromisoformat(row["created_at"].replace("Z", "+00:00")).timestamp()
                for row in rows
            )
            if oldest < created:
                return None
        raise RuntimeError("GitHub issue reconciliation page limit exceeded")
    finally:
        conn.close()


def _publish(
    token: str,
    description: str,
    bundle_url: str,
    version: str,
    report_id: str,
    created: float,
    before_post: Callable[[], None] | None = None,
    *,
    support_reference: str | None = None,
) -> str:
    existing = _existing_issue(token, report_id, created)
    if existing:
        return existing
    ref_section = f"\n\nSupport reference: {support_reference}" if support_reference else ""
    # GitHub's API takes no issue attachment, so the issue links to the bundle on this relay.
    body = json.dumps(
        {
            "title": f"[Beta report] ShareCut Studio {version}"[:_TITLE_LIMIT],
            "body": (
                f"{description}\n\n"
                f"Diagnostics ZIP (public for 30 days): {bundle_url}"
                f"{ref_section}\n\n"
                f"<!-- sharecut-report-id:{report_id} -->"
            ),
            "labels": ["beta-report"],
        }
    )
    conn = http.client.HTTPSConnection("api.github.com", timeout=15)
    try:
        if before_post is not None:
            before_post()
        conn.request(
            "POST",
            "/repos/calebn/sharecut-studio/issues",
            body=body.encode(),
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
                "User-Agent": "sharecut-report-relay",
            },
        )
        response = conn.getresponse()
        result = response.read(64 * 1024)
        if response.status != 201:
            retry_header = response.getheader("Retry-After")
            remaining = response.getheader("X-RateLimit-Remaining")
            message = result.decode("utf-8", errors="replace").lower()
            rate_limited = response.status == 429 or (
                response.status == 403
                and (retry_header is not None or remaining == "0" or "rate limit" in message)
            )
            try:
                retry_after = max(0.0, float(retry_header)) if retry_header else 0.0
            except ValueError:
                retry_after = 0.0
            raise PublishError(response.status, retryable=rate_limited, retry_after=retry_after)
        url = json.loads(result)["html_url"]
        if not isinstance(url, str) or not url.startswith(
            "https://github.com/calebn/sharecut-studio/issues/"
        ):
            raise RuntimeError("GitHub returned an invalid issue URL")
        return url
    finally:
        conn.close()


def process_queue(root: Path, public: str, token: str) -> None:
    """Publish one report at a time, fencing claims and ambiguous external writes."""
    with _publisher_lock(root) as acquired:
        if not acquired:
            return
        now = time.time()
        claim = secrets.token_urlsafe(24)
        with _db(root) as db, immediate_transaction(db):
            cutoff = now - _RETENTION_SECONDS
            expired = db.execute("SELECT id FROM reports WHERE created < ?", (cutoff,)).fetchall()
            db.execute(
                "UPDATE idempotency_keys SET expired = 1 "
                "WHERE expires_at <= ? OR report_id IN (SELECT id FROM reports WHERE created < ?)",
                (now, cutoff),
            )
            db.execute("DELETE FROM reports WHERE created < ?", (cutoff,))
            db.execute("DELETE FROM idempotency_keys WHERE tombstone_until < ?", (now,))
            row = db.execute(
                "SELECT id, description, attempts, created, state, post_started, support_reference "
                "FROM reports WHERE "
                "(state='queued' AND next_attempt<=?) OR state='publishing' OR "
                "(state='publish_uncertain' AND next_attempt<=?) "
                "ORDER BY created LIMIT 1",
                (now, now),
            ).fetchone()
            if row:
                db.execute(
                    "UPDATE reports SET state='publishing', attempts=attempts+1, "
                    "claimed=?, claim_token=? WHERE id=?",
                    (now, claim, row[0]),
                )
        for (expired_id,) in expired:
            (root / "bundles" / f"{expired_id}.zip").unlink(missing_ok=True)
        if not row:
            return
        (
            report_id,
            description,
            previous_attempts,
            created,
            prior_state,
            post_started,
            support_reference,
        ) = row
        bundle = root / "bundles" / f"{report_id}.zip"

        def update(
            state: str,
            *,
            issue_url: str | None = None,
            delay: float = 0,
            reset_post_started: bool = False,
        ) -> None:
            with _db(root) as db, immediate_transaction(db):
                db.execute(
                    "UPDATE reports SET state=?, issue_url=?, next_attempt=?, claimed=0, "
                    "claim_token=NULL, post_started=CASE WHEN ? THEN 0 ELSE post_started END "
                    "WHERE id=? AND state='publishing' AND claim_token=?",
                    (state, issue_url, time.time() + delay, reset_post_started, report_id, claim),
                )

        def mark_post_started() -> None:
            with _db(root) as db, immediate_transaction(db):
                changed = db.execute(
                    "UPDATE reports SET post_started=1 WHERE id=? AND state='publishing' "
                    "AND claim_token=?",
                    (report_id, claim),
                ).rowcount
                if changed != 1:
                    raise RuntimeError("report publishing claim was lost")

        try:
            if post_started or prior_state == "publish_uncertain":
                existing = _existing_issue(token, report_id, created)
                if existing:
                    update("published", issue_url=existing)
                else:
                    update("publish_uncertain", delay=3600)
                return
            preview = validate_diagnostics_bundle(bundle.read_bytes())
            if support_reference is not None:
                issue_url = _publish(
                    token,
                    description,
                    f"{public}/api/reports/bundles/{report_id}",
                    preview.app_version,
                    report_id,
                    created,
                    mark_post_started,
                    support_reference=support_reference,
                )
            else:
                issue_url = _publish(
                    token,
                    description,
                    f"{public}/api/reports/bundles/{report_id}",
                    preview.app_version,
                    report_id,
                    created,
                    mark_post_started,
                )
        except PublishError as exc:
            if exc.retryable:
                delay = min(3600, 30 * 2 ** min(previous_attempts + 1, 7))
                update("queued", delay=max(delay, exc.retry_after), reset_post_started=True)
            elif 400 <= exc.status < 500 and exc.status not in {408, 409}:
                update("failed")
            else:
                update("publish_uncertain", delay=3600)
            return
        except (
            OSError,
            RuntimeError,
            ValueError,
            KeyError,
            json.JSONDecodeError,
            http.client.HTTPException,
        ):
            with _db(root) as db:
                started = db.execute(
                    "SELECT post_started FROM reports WHERE id=? AND claim_token=?",
                    (report_id, claim),
                ).fetchone()
            if started and started[0]:
                update("publish_uncertain", delay=3600)
            else:
                update("queued", delay=min(3600, 30 * 2 ** min(previous_attempts + 1, 7)))
            return
        update("published", issue_url=issue_url)


def start_report_worker(
    stop: threading.Event | None = None, interval_sec: float = 30.0
) -> threading.Thread:
    """Retry queued reports until *stop* is set; returns the running worker thread."""
    stop_event = stop or threading.Event()

    def run() -> None:
        while not stop_event.is_set():
            try:
                root, public, token = _settings()
                process_queue(root, public, token)
            except (HTTPException, OSError, sqlite3.Error):
                pass
            if stop_event.wait(interval_sec):
                return

    thread = threading.Thread(target=run, name="report-publisher", daemon=True)
    thread.start()
    return thread


@router.get("/api/reports/capabilities")
def report_capabilities() -> dict[str, int | bool]:
    _settings()
    return {
        "intake_version": REPORT_INTAKE_VERSION,
        "idempotent_intake": True,
        "support_reference": True,
        "retention_days": REPORT_RETENTION_DAYS,
        "idempotency_tombstone_days": IDEMPOTENCY_TOMBSTONE_DAYS,
    }


def _allocate_support_reference(db: sqlite3.Connection) -> str:
    for _ in range(16):
        candidate = generate_support_reference()
        in_reports = db.execute(
            "SELECT 1 FROM reports WHERE support_reference = ?", (candidate,)
        ).fetchone()
        in_keys = db.execute(
            "SELECT 1 FROM idempotency_keys WHERE support_reference = ?", (candidate,)
        ).fetchone()
        if in_reports is None and in_keys is None:
            return candidate
    raise RuntimeError("could not allocate unique support reference")


@router.post("/api/reports")
async def submit_report(request: Request) -> dict[str, str | None]:
    root, public, _token = _settings()
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > _BODY_LIMIT:
            raise HTTPException(413, "report request too large")
    ip = request.client.host if request.client else "unknown"
    return await run_in_threadpool(_store_report, root, public, bytes(data), ip)


def _store_report(root: Path, public: str, data: bytes, ip: str) -> dict[str, str | None]:
    """Validate and durably queue outside the relay event loop."""
    try:
        payload = ReportRequest.model_validate_json(data)
    except ValueError:
        raise HTTPException(400, "invalid report request") from None
    if not payload.consent:
        raise HTTPException(400, "public upload consent is required")
    if payload.idempotency_key is not None and not is_valid_idempotency_key(
        payload.idempotency_key
    ):
        raise HTTPException(400, "invalid idempotency key")
    try:
        encoded = payload.bundle.encode("ascii")
        bundle = base64.b64decode(encoded, validate=True)
    except (UnicodeEncodeError, binascii.Error):
        raise HTTPException(400, "invalid diagnostics bundle") from None
    try:
        validate_diagnostics_bundle(bundle)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    payload_digest = canonical_report_payload_digest(payload.description, bundle)
    key_hash = (
        hash_idempotency_key(payload.idempotency_key)
        if payload.idempotency_key is not None
        else None
    )
    now = time.time()
    day = datetime.fromtimestamp(now, UTC).date().isoformat()
    report_id = secrets.token_urlsafe(24)
    target = root / "bundles" / f"{report_id}.zip"
    wrote_bundle = False
    try:
        with _db(root) as db, immediate_transaction(db):
            if key_hash is not None:
                key_row = db.execute(
                    "SELECT payload_digest, report_id, support_reference, expires_at, expired "
                    "FROM idempotency_keys WHERE key_hash = ?",
                    (key_hash,),
                ).fetchone()
                if key_row is not None:
                    existing_digest, existing_report_id, existing_ref, expires_at, expired = key_row
                    if existing_digest != payload_digest:
                        raise HTTPException(
                            409, "idempotency key already used with a different report"
                        )
                    if expired or now >= expires_at:
                        raise HTTPException(410, "submission key expired")
                    report_row = db.execute(
                        "SELECT state, issue_url, support_reference, created "
                        "FROM reports WHERE id = ?",
                        (existing_report_id,),
                    ).fetchone()
                    if report_row is None or now - report_row[3] >= _RETENTION_SECONDS:
                        raise HTTPException(410, "submission key expired")
                    state, issue_url, row_ref, _created = report_row
                    return {
                        "status": "queued" if state == "publishing" else state,
                        "status_url": f"{public}/api/reports/{existing_report_id}",
                        "support_reference": row_ref or existing_ref,
                        "issue_url": issue_url,
                    }

            if db.execute("SELECT COUNT(*) FROM reports WHERE day=?", (day,)).fetchone()[0] >= 100:
                raise HTTPException(429, "daily report limit reached")
            if (
                db.execute(
                    "SELECT COUNT(*) FROM reports WHERE day=? AND ip=?", (day, ip)
                ).fetchone()[0]
                >= 3
            ):
                raise HTTPException(429, "daily IP report limit reached")
            # Bound the backlog a GitHub outage can build up; each report holds a bundle on disk.
            if (
                db.execute(
                    "SELECT COUNT(*) FROM reports WHERE "
                    "state IN ('queued','publishing','publish_uncertain')"
                ).fetchone()[0]
                >= 1000
            ):
                raise HTTPException(503, "report queue full")
            support_reference = _allocate_support_reference(db)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as sink:
                wrote_bundle = True
                sink.write(bundle)
                sink.flush()
                os.fsync(sink.fileno())
            db.execute(
                "INSERT INTO reports(id,created,day,ip,description,state,support_reference) "
                "VALUES(?,?,?,?,?,'queued',?)",
                (report_id, now, day, ip, payload.description, support_reference),
            )
            if key_hash is not None:
                expires_at = now + _RETENTION_SECONDS
                tombstone_until = expires_at + _IDEMPOTENCY_TOMBSTONE_SECONDS
                db.execute(
                    "INSERT INTO idempotency_keys("
                    "key_hash,payload_digest,report_id,support_reference,"
                    "created,expires_at,tombstone_until,expired) "
                    "VALUES(?,?,?,?,?,?,?,0)",
                    (
                        key_hash,
                        payload_digest,
                        report_id,
                        support_reference,
                        now,
                        expires_at,
                        tombstone_until,
                    ),
                )
    except HTTPException:
        if wrote_bundle:
            target.unlink(missing_ok=True)
        raise
    except (OSError, sqlite3.Error, RuntimeError):
        if wrote_bundle:
            target.unlink(missing_ok=True)
        raise HTTPException(503, "report storage unavailable") from None
    return {
        "status": "queued",
        "status_url": f"{public}/api/reports/{report_id}",
        "support_reference": support_reference,
        "issue_url": None,
    }


@router.get("/api/reports/{report_id}")
def report_status(report_id: str) -> dict[str, str | None]:
    root, _public, _token = _settings()
    row = _report_row(root, report_id)
    return {
        "status": "queued" if row[0] == "publishing" else row[0],
        "issue_url": row[1],
        "support_reference": row[2],
    }


def _report_row(root: Path, report_id: str) -> tuple[str, str | None, str | None]:
    """Apply the same identifier and retention policy to status and downloads."""
    if (
        not report_id
        or len(report_id) > 64
        or not report_id.isascii()
        or not all(char.isalnum() or char in "-_" for char in report_id)
    ):
        raise HTTPException(404, "report not found")
    with _db(root) as db:
        row = db.execute(
            "SELECT state, issue_url, support_reference FROM reports WHERE id=? AND created>=?",
            (report_id, time.time() - _RETENTION_SECONDS),
        ).fetchone()
    if not row:
        raise HTTPException(404, "report not found")
    return row


@router.get("/api/reports/bundles/{report_id}")
def public_bundle(report_id: str) -> FileResponse:
    root, _public, _token = _settings()
    _report_row(root, report_id)
    target = root / "bundles" / f"{report_id}.zip"
    if not target.is_file():
        raise HTTPException(404, "report not found")
    return FileResponse(
        target,
        media_type="application/zip",
        filename="sharecut-diagnostics.zip",
        headers={"Cache-Control": "no-store"},
    )


def main(argv: list[str] | None = None) -> int:
    """Operator CLI for diagnostics report administration."""
    parser = argparse.ArgumentParser(prog="python -m podcast_relay.reports")
    subparsers = parser.add_subparsers(dest="command", required=True)
    lookup_parser = subparsers.add_parser(
        "lookup",
        help="Look up a diagnostics report by support reference (R-XXXX-XXXX).",
    )
    lookup_parser.add_argument("reference", help="Support reference receipt (R-XXXX-XXXX).")
    lookup_parser.add_argument(
        "--store",
        type=Path,
        default=None,
        help="Report store directory (default: PODCAST_REPORT_STORE).",
    )
    lookup_parser.add_argument("--json", action="store_true", help="Output JSON.")
    args = parser.parse_args(argv)
    if args.command == "lookup":
        store_dir = args.store or (
            Path(env_store) if (env_store := settings.text("PODCAST_REPORT_STORE")) else None
        )
        if store_dir is None:
            print(
                "Report store is not configured. Pass --store or set PODCAST_REPORT_STORE.",
                file=sys.stderr,
            )
            return 2
        result = lookup_report_by_reference(store_dir, args.reference)
        print(json.dumps(result) if args.json else format_report_lookup(result))
        if result["outcome"] == "found":
            return 0
        if result["outcome"] == "invalid_reference":
            return 2
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
