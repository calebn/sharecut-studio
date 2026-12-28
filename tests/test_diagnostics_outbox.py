"""Tests for private offline diagnostics outbox: atomic cancel, expiry, concurrency, privacy, and routes."""

from __future__ import annotations

import asyncio
import io
import json
import os
import stat
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app
from podcast_mcp.services.support import (
    MAX_OUTBOX_BYTES,
    MAX_PENDING_ENTRIES,
    MAX_TOTAL_ENTRIES,
    PENDING_TTL_SECONDS,
    RECEIPT_TTL_SECONDS,
    DiagnosticsOutboxService,
    DiagnosticsOutboxWorker,
    OutboxError,
    RelayCapabilities,
    ReportReceipt,
    ReportSubmissionError,
    diagnostics_outbox,
    report_submission,
)
from podcast_mcp.services.support.diagnostics import bundle_filename
from podcast_mcp.services.support.diagnostics_outbox import (
    OUTBOX_LOCK_NAME,
    OUTBOX_MANIFEST_NAME,
    OUTBOX_PAYLOADS_DIR_NAME,
    ClaimedOutboxEntry,
    outbox_root,
)
from podcast_mcp.services.support.outbox_store import (
    load_manifest_unlocked,
    save_manifest_unlocked,
)
from podcast_mcp.util import host_platform, registry_backup_posix
from podcast_mcp.util.file_locks import hold_shared_file_lock
from podcast_relay import reports
from polling import wait_for

RELAY_URL = "https://relay.example.test"


def _make_bundle(path: Path, *, extra_log_bytes: int = 0) -> Path:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr(
            "report.json",
            json.dumps({"app_version": "1.2.3", "created_at": "2026-12-04T00:00:00Z"}),
        )
        archive.writestr("README.txt", "Diagnostics bundle for test.\n")
        if extra_log_bytes > 0:
            archive.writestr("big.log", "A" * extra_log_bytes)
    path.write_bytes(buf.getvalue())
    return path


def _real_relay_transport(
    relay_store: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    offline: list[bool] | None = None,
    drop_first_reply: list[bool] | None = None,
    post_counter: list[int] | None = None,
) -> httpx.MockTransport:
    monkeypatch.setenv("PODCAST_REPORT_STORE", str(relay_store))
    monkeypatch.setenv("PODCAST_REPORT_PUBLIC_BASE_URL", RELAY_URL)
    monkeypatch.setenv("PODCAST_REPORT_GITHUB_TOKEN", "secret")

    relay_app = FastAPI()
    relay_app.include_router(reports.router)
    relay_client = TestClient(relay_app)

    def handler(request: httpx.Request) -> httpx.Response:
        if offline is not None and offline[0]:
            raise httpx.ConnectError("network unreachable", request=request)
        res = relay_client.request(
            request.method,
            request.url.raw_path.decode(),
            content=request.content,
            headers=dict(request.headers),
        )
        if request.method == "POST" and request.url.path == "/api/reports":
            if post_counter is not None:
                post_counter[0] += 1
            if drop_first_reply is not None and drop_first_reply[0]:
                drop_first_reply[0] = False
                raise httpx.ReadTimeout("dropped reply after relay accepted", request=request)
        return httpx.Response(res.status_code, content=res.content, headers=dict(res.headers))

    return httpx.MockTransport(handler)


def _patch_httpx(monkeypatch: pytest.MonkeyPatch, transport: httpx.MockTransport) -> None:
    real_client = httpx.Client
    monkeypatch.setattr(
        report_submission.httpx,
        "Client",
        lambda **kwargs: real_client(transport=transport),
    )


def test_offline_enqueue_reconnect_durable_acceptance_and_publish_against_real_relay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = tmp_path / "cfg"
    relay_store = tmp_path / "relay-store"
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", RELAY_URL)

    offline = [True]
    post_counter = [0]
    transport = _real_relay_transport(
        relay_store, monkeypatch, offline=offline, post_counter=post_counter
    )
    _patch_httpx(monkeypatch, transport)

    now = [1_760_000_000.0]
    svc = DiagnosticsOutboxService(clock=lambda: now[0])

    # Before any opt-in, reading pending count never creates storage.
    assert svc.pending_count() == 0
    assert not outbox_root().exists()

    bundle_path = _make_bundle(tmp_path / "b.zip")
    secret_desc = "Offline export stalled while mixing two tracks"
    with caplog.at_level("DEBUG"):
        saved = svc.enqueue(
            bundle_path,
            description=secret_desc,
            consent=True,
            deferred_consent=True,
        )
    assert saved.state == "saved"
    assert saved.has_local_payload is True
    assert saved.support_reference is None
    assert svc.pending_count() == 1
    assert post_counter[0] == 0

    # Verify private permissions & immutable manifest + separate payload files.
    root = outbox_root()
    manifest_text = (root / OUTBOX_MANIFEST_NAME).read_text(encoding="utf-8")
    assert secret_desc not in manifest_text
    manifest_json = json.loads(manifest_text)
    saved_key = manifest_json["entries"][0]["idempotency_key"]
    assert isinstance(saved_key, str) and len(saved_key) >= 32
    assert saved_key not in caplog.text
    assert secret_desc not in caplog.text
    if host_platform.current().is_posix:
        assert stat.S_IMODE(root.stat().st_mode) == 0o700
        assert stat.S_IMODE((root / OUTBOX_MANIFEST_NAME).stat().st_mode) == 0o600
        assert stat.S_IMODE((root / OUTBOX_PAYLOADS_DIR_NAME).stat().st_mode) == 0o700
        assert (
            stat.S_IMODE((root / OUTBOX_PAYLOADS_DIR_NAME / f"{saved.id}.zip").stat().st_mode)
            == 0o600
        )
        assert (
            stat.S_IMODE((root / OUTBOX_PAYLOADS_DIR_NAME / f"{saved.id}.txt").stat().st_mode)
            == 0o600
        )

    # While still offline, worker backs off cleanly with ZERO POSTs.
    assert svc.process_once() is True
    assert post_counter[0] == 0
    after_offline = svc.list_entries().entries[0]
    assert after_offline.state == "saved"
    assert after_offline.attempts == 1
    assert after_offline.last_error_code == "report_relay_unavailable"

    # Reconnect and advance past backoff -> durable acceptance, local payloads purged, key cleared.
    offline[0] = False
    now[0] += 60.0
    assert svc.process_once() is True
    assert post_counter[0] == 1

    accepted = svc.list_entries().entries[0]
    assert accepted.state == "received"
    assert accepted.support_reference is not None and accepted.support_reference.startswith("R-")
    assert accepted.status_url is not None
    assert accepted.has_local_payload is False
    assert not (root / OUTBOX_PAYLOADS_DIR_NAME / f"{saved.id}.zip").exists()
    assert not (root / OUTBOX_PAYLOADS_DIR_NAME / f"{saved.id}.txt").exists()
    assert (
        json.loads((root / OUTBOX_MANIFEST_NAME).read_text(encoding="utf-8"))["entries"][0][
            "idempotency_key"
        ]
        is None
    )
    assert svc.pending_count() == 0

    # Relay publishes to fake GitHub -> status refresh moves received -> published.
    monkeypatch.setattr(
        reports,
        "_publish",
        lambda *_, **__: "https://github.com/calebn/sharecut-studio/issues/707",
    )
    reports.process_queue(relay_store, RELAY_URL, "secret")
    assert svc.refresh_received_statuses() == 1

    published = svc.list_entries().entries[0]
    assert published.state == "published"
    assert published.issue_url == "https://github.com/calebn/sharecut-studio/issues/707"
    assert published.support_reference == accepted.support_reference


def test_lost_response_reconciles_with_same_key_and_publishes_single_github_issue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "cfg"
    relay_store = tmp_path / "relay-store"
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", RELAY_URL)

    drop_first_reply = [True]
    post_counter = [0]
    transport = _real_relay_transport(
        relay_store, monkeypatch, drop_first_reply=drop_first_reply, post_counter=post_counter
    )
    _patch_httpx(monkeypatch, transport)

    now = [1_760_000_000.0]
    svc = DiagnosticsOutboxService(clock=lambda: now[0])
    entry = svc.enqueue(
        _make_bundle(tmp_path / "b.zip"),
        description="Dropped response must reconcile cleanly",
        consent=True,
        deferred_consent=True,
    )

    # Attempt 1: relay accepts and stores, then reply drops -> state becomes "uncertain".
    assert svc.process_once() is True
    assert post_counter[0] == 1
    uncertain = svc.list_entries().entries[0]
    assert uncertain.state == "uncertain"
    assert uncertain.support_reference is None
    assert uncertain.has_local_payload is True

    # Simulate restart with fresh service instance + retry_now -> reconciles with exact same key!
    svc_after_restart = DiagnosticsOutboxService(clock=lambda: now[0])
    svc_after_restart.retry_now(entry.id)
    assert svc_after_restart.process_once() is True
    assert post_counter[0] == 2

    reconciled = svc_after_restart.list_entries().entries[0]
    assert reconciled.state == "received"
    assert reconciled.support_reference is not None
    assert len(list((relay_store / "bundles").glob("*.zip"))) == 1

    published_calls = 0

    def fake_publish(*args: Any, **kwargs: Any) -> str:
        nonlocal published_calls
        published_calls += 1
        return "https://github.com/calebn/sharecut-studio/issues/808"

    monkeypatch.setattr(reports, "_publish", fake_publish)
    reports.process_queue(relay_store, RELAY_URL, "secret")
    assert published_calls == 1


@pytest.mark.parametrize(
    ("status_code", "headers", "expected_state", "expected_code"),
    [
        (429, {"Retry-After": "90"}, "saved", "report_relay_rate_limited"),
        (503, {}, "saved", "report_relay_unavailable"),
        (400, {}, "needs_attention", "report_submit_rejected"),
        (409, {}, "needs_attention", "report_idempotency_conflict"),
        (410, {}, "needs_attention", "report_idempotency_expired"),
    ],
)
def test_http_failure_classification_and_retry_after_backoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    headers: dict[str, str],
    expected_state: str,
    expected_code: str,
) -> None:
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", RELAY_URL)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/reports/capabilities":
            return httpx.Response(200, json={"intake_version": 2, "idempotent_intake": True})
        return httpx.Response(status_code, headers=headers, json={"detail": "err"})

    _patch_httpx(monkeypatch, httpx.MockTransport(handler))
    now = [1_760_000_000.0]
    svc = DiagnosticsOutboxService(clock=lambda: now[0])
    svc.enqueue(
        _make_bundle(tmp_path / "b.zip"),
        description="HTTP status handling verification",
        consent=True,
        deferred_consent=True,
    )
    assert svc.process_once() is True
    entry = svc.list_entries().entries[0]
    assert entry.state == expected_state
    assert entry.last_error_code == expected_code
    if status_code == 429:
        raw = json.loads((outbox_root() / OUTBOX_MANIFEST_NAME).read_text(encoding="utf-8"))
        assert raw["entries"][0]["next_attempt_at"] >= now[0] + 90.0


def test_legacy_relay_refused_at_enqueue_and_worker_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", RELAY_URL)

    post_count = 0

    def legacy_handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_count
        if request.url.path == "/api/reports/capabilities":
            return httpx.Response(404, json={"detail": "Not Found"})
        post_count += 1
        return httpx.Response(200, json={})

    _patch_httpx(monkeypatch, httpx.MockTransport(legacy_handler))
    svc = DiagnosticsOutboxService()
    bundle = _make_bundle(tmp_path / "b.zip")

    # 1. Reachable legacy relay refused at enqueue time.
    with pytest.raises(OutboxError) as exc_info:
        svc.enqueue(
            bundle,
            description="Legacy relay must refuse opt-in queueing",
            consent=True,
            deferred_consent=True,
        )
    assert exc_info.value.code == "relay_legacy_unsupported"
    assert not outbox_root().exists()

    # 2. Enqueued while offline, then legacy relay discovered at worker probe -> needs_attention, ZERO POSTs!
    entry = svc.enqueue(
        bundle,
        description="Enqueued offline then discovered legacy relay",
        consent=True,
        deferred_consent=True,
        probe_relay=False,
    )
    assert svc.process_once() is True
    assert post_count == 0
    updated = svc.list_entries().entries[0]
    assert updated.id == entry.id
    assert updated.state == "needs_attention"
    assert updated.last_error_code == "relay_legacy_unsupported"
    assert updated.has_local_payload is True


def test_single_claim_concurrency_and_stale_lease_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", RELAY_URL)

    now = [1_760_000_000.0]
    svc = DiagnosticsOutboxService(clock=lambda: now[0])
    entry = svc.enqueue(
        _make_bundle(tmp_path / "b.zip"),
        description="Concurrent workers must only claim once",
        consent=True,
        deferred_consent=True,
        probe_relay=False,
    )

    with ThreadPoolExecutor(max_workers=6) as pool:
        claims = list(
            pool.map(
                lambda _: DiagnosticsOutboxService(clock=lambda: now[0]).claim_next_due(), range(6)
            )
        )
    won = [c for c in claims if c is not None]
    assert len(won) == 1
    assert won[0].entry_id == entry.id

    # Stale lease recovery with post_started=False -> back to "saved".
    now[0] += 180.0
    svc.sweep()
    assert svc.list_entries().entries[0].state == "saved"

    # Re-claim and mark post_started=True, then expire lease -> recovers to "uncertain".
    claimed2 = svc.claim_next_due()
    assert claimed2 is not None
    assert svc._enter_post_fence(claimed2) is True
    now[0] += 180.0
    svc.sweep()
    recovered = svc.list_entries().entries[0]
    assert recovered.state == "uncertain"
    assert recovered.can_retry is True


def test_atomic_cancel_before_admission_guarantees_zero_posts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", RELAY_URL)

    posts = 0

    def fake_send(**kwargs: Any) -> ReportReceipt:
        nonlocal posts
        posts += 1
        return ReportReceipt("queued", f"{RELAY_URL}/api/reports/x", "R-2345-6789", None)

    svc = DiagnosticsOutboxService(
        probe_capabilities=lambda _: RelayCapabilities(2, True, True, 30, 7),
        send_attempt=fake_send,
    )
    entry = svc.enqueue(
        _make_bundle(tmp_path / "b.zip"),
        description="Cancel right before post admission fence",
        consent=True,
        deferred_consent=True,
        probe_relay=False,
    )

    def cancel_before_fence(claimed: ClaimedOutboxEntry) -> None:
        svc.cancel(claimed.entry_id)

    assert svc.process_once(before_post_fence=cancel_before_fence) is True
    assert posts == 0
    final = svc.list_entries().entries[0]
    assert final.state in {"cancelled", "uncertain"}
    assert final.has_local_payload is False
    assert not (outbox_root() / OUTBOX_PAYLOADS_DIR_NAME / f"{entry.id}.zip").exists()
    assert not (outbox_root() / OUTBOX_PAYLOADS_DIR_NAME / f"{entry.id}.txt").exists()


def test_cancel_during_in_flight_post_stops_retries_and_reports_truthfully(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", RELAY_URL)

    # Case 1: in-flight POST fails with timeout after cancel -> stays uncertain, stopped, local purged.
    entered = threading.Event()
    release = threading.Event()
    attempts = 0

    def slow_fail(**kwargs: Any) -> ReportReceipt:
        nonlocal attempts
        attempts += 1
        entered.set()
        release.wait(timeout=5.0)
        raise ReportSubmissionError(
            "timeout", code="report_submission_ambiguous", outcome="ambiguous"
        )

    svc1 = DiagnosticsOutboxService(
        root=tmp_path / "outbox1",
        probe_capabilities=lambda _: RelayCapabilities(2, True, True, 30, 7),
        send_attempt=slow_fail,
    )
    e1 = svc1.enqueue(
        _make_bundle(tmp_path / "b1.zip"),
        description="Cancel while POST is in flight and times out",
        consent=True,
        deferred_consent=True,
        probe_relay=False,
    )
    worker_thread = threading.Thread(target=svc1.process_once)
    worker_thread.start()
    assert entered.wait(timeout=5.0)

    cancelled = svc1.cancel(e1.id)
    assert cancelled.state == "uncertain"
    assert cancelled.cancelled_in_flight is True
    assert cancelled.has_local_payload is False
    release.set()
    worker_thread.join(timeout=5.0)

    settled1 = svc1.list_entries().entries[0]
    assert settled1.state == "uncertain"
    assert settled1.cancelled_in_flight is True
    assert svc1.process_once() is False
    assert attempts == 1

    # Case 2: in-flight POST actually receives HTTP 200 after cancel -> truthful durable acceptance!
    entered2 = threading.Event()
    release2 = threading.Event()

    def slow_accept(**kwargs: Any) -> ReportReceipt:
        entered2.set()
        release2.wait(timeout=5.0)
        return ReportReceipt(
            status="queued",
            status_url=f"{RELAY_URL}/api/reports/accepted-in-flight",
            support_reference="R-2345-6789",
            issue_url=None,
        )

    svc2 = DiagnosticsOutboxService(
        root=tmp_path / "outbox2",
        probe_capabilities=lambda _: RelayCapabilities(2, True, True, 30, 7),
        send_attempt=slow_accept,
    )
    e2 = svc2.enqueue(
        _make_bundle(tmp_path / "b2.zip"),
        description="Cancel while POST succeeds on relay",
        consent=True,
        deferred_consent=True,
        probe_relay=False,
    )
    t2 = threading.Thread(target=svc2.process_once)
    t2.start()
    assert entered2.wait(timeout=5.0)
    svc2.cancel(e2.id)
    release2.set()
    t2.join(timeout=5.0)

    settled2 = svc2.list_entries().entries[0]
    assert settled2.state == "received"
    assert settled2.support_reference == "R-2345-6789"
    assert settled2.has_local_payload is False
    with pytest.raises(OutboxError) as exc_info:
        svc2.cancel(e2.id)
    assert exc_info.value.code == "outbox_invalid_state"


def test_expiry_while_app_closed_enforced_before_upload_and_30d_receipt_expiry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", RELAY_URL)

    posts = 0

    def fake_send(**kwargs: Any) -> ReportReceipt:
        nonlocal posts
        posts += 1
        return ReportReceipt(
            status="queued",
            status_url=f"{RELAY_URL}/api/reports/r1",
            support_reference="R-7K9M-2P4Q",
            issue_url=None,
        )

    now = [1_760_000_000.0]
    svc = DiagnosticsOutboxService(
        clock=lambda: now[0],
        probe_capabilities=lambda _: RelayCapabilities(2, True, True, 30, 7),
        send_attempt=fake_send,
    )
    pending_entry = svc.enqueue(
        _make_bundle(tmp_path / "b1.zip"),
        description="This pending report expires while app is closed",
        consent=True,
        deferred_consent=True,
        probe_relay=False,
    )
    accepted_entry = svc.enqueue(
        _make_bundle(tmp_path / "b2.zip"),
        description="This report is accepted immediately",
        consent=True,
        deferred_consent=True,
        probe_relay=False,
    )
    # Accept second entry only by temporarily setting first entry backoff in the future.
    raw = json.loads((outbox_root() / OUTBOX_MANIFEST_NAME).read_text(encoding="utf-8"))
    for item in raw["entries"]:
        if item["id"] == pending_entry.id:
            item["next_attempt_at"] = now[0] + 999999.0
    (outbox_root() / OUTBOX_MANIFEST_NAME).write_text(json.dumps(raw), encoding="utf-8")
    assert svc.process_once() is True
    assert posts == 1

    # Advance clock past 7 days (app closed & restarted) -> pending_entry MUST expire with ZERO POST!
    now[0] += PENDING_TTL_SECONDS + 10.0
    restarted = DiagnosticsOutboxService(
        clock=lambda: now[0],
        probe_capabilities=lambda _: RelayCapabilities(2, True, True, 30, 7),
        send_attempt=fake_send,
    )
    assert restarted.process_once() is False
    assert posts == 1
    by_id = {e.id: e for e in restarted.list_entries().entries}
    assert by_id[pending_entry.id].state == "expired"
    assert by_id[pending_entry.id].has_local_payload is False
    assert not (outbox_root() / OUTBOX_PAYLOADS_DIR_NAME / f"{pending_entry.id}.zip").exists()
    assert by_id[accepted_entry.id].state == "received"

    # Advance past 30 days from acceptance -> receipt & expired history pruned completely.
    now[0] += RECEIPT_TTL_SECONDS + 10.0
    assert restarted.list_entries().entries == ()


def test_bounds_overflow_refusal_and_privacy_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", RELAY_URL)

    # 1. Pending entry cap (MAX_PENDING_ENTRIES).
    svc_cap = DiagnosticsOutboxService(root=tmp_path / "cap")
    bundle = _make_bundle(tmp_path / "small.zip")
    for idx in range(MAX_PENDING_ENTRIES):
        svc_cap.enqueue(
            bundle,
            description=f"Pending report number {idx} within limit",
            consent=True,
            deferred_consent=True,
            probe_relay=False,
        )
    with pytest.raises(OutboxError) as exc_info:
        svc_cap.enqueue(
            bundle,
            description="Eleventh pending report must fail closed",
            consent=True,
            deferred_consent=True,
            probe_relay=False,
        )
    assert exc_info.value.code == "outbox_full"
    assert svc_cap.pending_count() == MAX_PENDING_ENTRIES

    # 2. Byte cap (MAX_OUTBOX_BYTES).
    svc_bytes = DiagnosticsOutboxService(root=tmp_path / "bytes")
    large = _make_bundle(tmp_path / "large.zip", extra_log_bytes=4 * 1024 * 1024)
    # 6 * 4 MiB = 24 MiB fits; 7th = 28 MiB > 25 MiB refused!
    for idx in range(MAX_OUTBOX_BYTES // (4 * 1024 * 1024)):
        svc_bytes.enqueue(
            large,
            description=f"Large bundle {idx} within byte cap",
            consent=True,
            deferred_consent=True,
            probe_relay=False,
        )
    with pytest.raises(OutboxError) as exc_bytes:
        svc_bytes.enqueue(
            large,
            description="Exceeds total byte cap",
            consent=True,
            deferred_consent=True,
            probe_relay=False,
        )
    assert exc_bytes.value.code == "outbox_full"

    # 3. Total entries cap (MAX_TOTAL_ENTRIES).
    svc_total = DiagnosticsOutboxService(root=tmp_path / "total")
    for idx in range(MAX_TOTAL_ENTRIES):
        created = svc_total.enqueue(
            bundle,
            description=f"Settled entry {idx} to test total cap",
            consent=True,
            deferred_consent=True,
            probe_relay=False,
        )
        svc_total.cancel(created.id)
    with pytest.raises(OutboxError) as exc_total:
        svc_total.enqueue(
            bundle,
            description="Total entry 51 must be refused",
            consent=True,
            deferred_consent=True,
            probe_relay=False,
        )
    assert exc_total.value.code == "outbox_full"

    # 4. Privacy enforcement (POSIX: 0o755 directory & symlink fail closed without exposing paths).
    if host_platform.current().is_posix:
        unsafe_dir = tmp_path / "unsafe_mode"
        unsafe_dir.mkdir(mode=0o755)
        unsafe_dir.chmod(0o755)
        svc_unsafe = DiagnosticsOutboxService(root=unsafe_dir)
        with pytest.raises(OutboxError) as exc_priv:
            svc_unsafe.enqueue(
                bundle,
                description="Unsafe permissions must fail closed",
                consent=True,
                deferred_consent=True,
                probe_relay=False,
            )
        assert exc_priv.value.code == "outbox_storage_not_private"
        assert str(unsafe_dir) not in str(exc_priv.value)

        real_target = tmp_path / "real_target"
        real_target.mkdir(mode=0o700)
        symlink_root = tmp_path / "symlink_outbox"
        symlink_root.symlink_to(real_target)
        svc_sym = DiagnosticsOutboxService(root=symlink_root)
        with pytest.raises(OutboxError) as exc_sym:
            svc_sym.enqueue(
                bundle,
                description="Symlink outbox root must fail closed",
                consent=True,
                deferred_consent=True,
                probe_relay=False,
            )
        assert exc_sym.value.code == "outbox_storage_not_private"


@pytest.mark.skipif(not host_platform.current().is_posix, reason="the POSIX check is interrupted")
@pytest.mark.parametrize("read", ["pending_count", "list_entries", "sweep", "is_known_status_url"])
def test_a_save_during_the_storage_check_does_not_read_as_unsafe_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", RELAY_URL)
    service = DiagnosticsOutboxService(root=tmp_path / "outbox")
    service.enqueue(
        _make_bundle(tmp_path / "bundle.zip"),
        description="Report that waits while it is read",
        consent=True,
        deferred_consent=True,
        probe_relay=False,
    )
    root = service._root()
    status_url = f"{RELAY_URL}/status/known"
    manifest = load_manifest_unlocked(root)
    manifest.entries[0].status_url = status_url
    save_manifest_unlocked(root, manifest)

    def save() -> None:
        with hold_shared_file_lock(service._lock_path(root), timeout=10):
            save_manifest_unlocked(root, manifest)

    check, savers = registry_backup_posix._check_file_state, []

    def interrupted(info: os.stat_result, path: Path, acl_target: int | str) -> None:
        check(info, path, acl_target)
        if path.name == OUTBOX_MANIFEST_NAME and not savers:
            savers.append(threading.Thread(target=save))
            savers[0].start()
            savers[0].join(timeout=0.3)  # A reader that holds the lock makes the save wait.

    monkeypatch.setattr(registry_backup_posix, "_check_file_state", interrupted)
    if read == "is_known_status_url":
        assert service.is_known_status_url(status_url)
    elif read == "list_entries":
        assert service.list_entries().pending_count == 1
    else:
        assert getattr(service, read)() == 1
    savers[0].join()


def test_a_lock_file_that_goes_during_the_storage_check_is_not_unsafe_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows deletes the lock file when the other holder releases it."""
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", RELAY_URL)
    service = DiagnosticsOutboxService(root=tmp_path / "outbox")
    service.enqueue(
        _make_bundle(tmp_path / "bundle.zip"),
        description="Report that waits while it is read",
        consent=True,
        deferred_consent=True,
        probe_relay=False,
    )
    service._lock_path(service._root()).touch(mode=0o600)  # Windows already deleted it.
    verify, released = diagnostics_outbox.registry_privacy, []

    def let_go(root: Path, names: tuple[str, ...], *, create: bool):
        if names == (OUTBOX_LOCK_NAME,) and not released:
            released.append(True)
            (root / OUTBOX_LOCK_NAME).unlink()
        return verify(root, names, create=create)

    monkeypatch.setattr(diagnostics_outbox, "registry_privacy", let_go)
    assert service.pending_count() == 1
    assert released


def test_relay_origin_changed_and_payload_tampered_mark_needs_attention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", RELAY_URL)

    posts = 0

    def fake_send(**kwargs: Any) -> ReportReceipt:
        nonlocal posts
        posts += 1
        return ReportReceipt("queued", f"{RELAY_URL}/api/reports/x", "R-2345-6789", None)

    svc = DiagnosticsOutboxService(
        probe_capabilities=lambda _: RelayCapabilities(2, True, True, 30, 7),
        send_attempt=fake_send,
    )
    e1 = svc.enqueue(
        _make_bundle(tmp_path / "b1.zip"),
        description="Origin change must never silently redirect",
        consent=True,
        deferred_consent=True,
        probe_relay=False,
    )
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", "https://other-relay.example.test")
    assert svc.process_once() is False
    assert posts == 0
    assert svc.list_entries().entries[0].state == "needs_attention"
    assert svc.list_entries().entries[0].last_error_code == "relay_origin_changed"

    # Switch back, retry, then tamper with payload text -> outbox_payload_changed!
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", RELAY_URL)
    svc.retry_now(e1.id)
    txt_path = outbox_root() / OUTBOX_PAYLOADS_DIR_NAME / f"{e1.id}.txt"
    txt_path.write_text("tampered description text", encoding="utf-8")
    if host_platform.current().is_posix:
        txt_path.chmod(0o600)
    assert svc.process_once() is False
    assert posts == 0
    tampered = svc.list_entries().entries[0]
    assert tampered.state == "needs_attention"
    assert tampered.last_error_code == "outbox_payload_changed"
    assert tampered.can_retry is False
    assert tampered.can_discard_local is True

    discarded = svc.discard_local_payload(e1.id)
    assert discarded.has_local_payload is False
    assert discarded.can_delete is True
    svc.delete_entry(e1.id)
    assert svc.list_entries().entries == ()


def test_host_outbox_routes_and_worker_lifespan_no_thread_leaks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "cfg"
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", RELAY_URL)

    def offline_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    _patch_httpx(monkeypatch, httpx.MockTransport(offline_handler))

    name = bundle_filename()
    bundle_dir = tmp_path / "bundles"
    bundle_dir.mkdir()
    _make_bundle(bundle_dir / name)

    threads_before = {t.name for t in threading.enumerate()}
    app = create_app()
    app.state.diagnostics_bundles = {name: str(bundle_dir)}

    with TestClient(app) as client:
        # Initially empty, no files created.
        assert client.get("/api/diagnostics").json()["pending_reports_count"] == 0
        assert client.get("/api/diagnostics/outbox").json() == {"entries": [], "pending_count": 0}

        # Missing deferred_consent is refused (explicit opt-in required).
        refused = client.post(
            "/api/diagnostics/outbox",
            json={
                "filename": name,
                "description": "Missing deferred opt in flag",
                "consent": True,
                "deferred_consent": False,
            },
        )
        assert refused.status_code == 400
        assert refused.headers["X-Sharecut-Error-Code"] == "report_consent_required"

        # Enqueue with explicit opt-in.
        created = client.post(
            "/api/diagnostics/outbox",
            json={
                "filename": name,
                "description": "Explicitly queued offline report",
                "consent": True,
                "deferred_consent": True,
            },
        )
        assert created.status_code == 200
        body = created.json()
        entry_id = body["id"]
        assert body["state"] == "saved"
        assert "idempotency_key" not in json.dumps(body)
        assert str(cfg) not in json.dumps(body)

        # Meta reflects pending count.
        assert client.get("/api/diagnostics").json()["pending_reports_count"] == 1

        # Bundle download fallback works while local payload exists.
        zip_res = client.get(f"/api/diagnostics/outbox/{entry_id}/bundle")
        assert zip_res.status_code == 200
        assert zip_res.headers["content-type"] == "application/zip"

        # Retry endpoint works once the worker's own first try has failed: while it sends, retry is a 409.
        assert wait_for(
            lambda: client.get("/api/diagnostics/outbox").json()["entries"][0]["last_error_code"]
        )
        retried = client.post(f"/api/diagnostics/outbox/{entry_id}/retry")
        assert retried.status_code == 200

        # Cancel endpoint purges local payload and stops upload.
        cancelled = client.post(f"/api/diagnostics/outbox/{entry_id}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["has_local_payload"] is False
        assert client.get(f"/api/diagnostics/outbox/{entry_id}/bundle").status_code == 404

        # Delete settled entry.
        deleted = client.delete(f"/api/diagnostics/outbox/{entry_id}")
        assert deleted.status_code == 200
        assert client.get("/api/diagnostics/outbox").json()["entries"] == []

    threads_after = {t.name for t in threading.enumerate()}
    assert "diagnostics-outbox-worker" not in (threads_after - threads_before)


def test_worker_async_running_lifecycle_delivers_and_stops_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", RELAY_URL)

    delivered = threading.Event()

    def fake_send(**kwargs: Any) -> ReportReceipt:
        delivered.set()
        return ReportReceipt(
            status="published",
            status_url=f"{RELAY_URL}/api/reports/pub-1",
            support_reference="R-2345-6789",
            issue_url="https://github.com/calebn/sharecut-studio/issues/999",
        )

    worker = DiagnosticsOutboxWorker(
        DiagnosticsOutboxService(
            probe_capabilities=lambda _: RelayCapabilities(2, True, True, 30, 7),
            send_attempt=fake_send,
        ),
        poll_seconds=0.05,
        status_refresh_seconds=0.05,
    )
    worker.service._on_wake = worker.wake
    bundle = _make_bundle(tmp_path / "worker.zip")

    async def run() -> None:
        async with worker.running():
            worker.service.enqueue(
                bundle,
                description="Worker delivers when woken",
                consent=True,
                deferred_consent=True,
                probe_relay=False,
            )
            await asyncio.to_thread(delivered.wait, 5.0)
            assert delivered.is_set()

    asyncio.run(run())
    final = worker.service.list_entries().entries[0]
    assert final.state == "published"
    assert final.issue_url == "https://github.com/calebn/sharecut-studio/issues/999"
