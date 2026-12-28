"""Characterization tests for the diagnostics outbox split (store, delivery, facade)."""

from __future__ import annotations

import io
import json
import zipfile
from contextlib import contextmanager
from pathlib import Path

import pytest

from podcast_mcp.services.support import diagnostics_outbox, outbox_delivery, outbox_store
from podcast_mcp.services.support.report_submission import RelayCapabilities, ReportReceipt

RELAY_URL = "https://relay.example.com"


def _make_bundle(path: Path, *, app_version: str = "1.0.0") -> Path:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "report.json",
            json.dumps({"app_version": app_version, "created_at": "2026-12-04T00:00:00Z"}),
        )
        zf.writestr("README.txt", "Diagnostics bundle.\n")
    path.write_bytes(buf.getvalue())
    return path


def _caps() -> RelayCapabilities:
    return RelayCapabilities(
        intake_version=1,
        idempotent_intake=True,
        support_reference=True,
        retention_days=30,
        idempotency_tombstone_days=7,
    )


def test_diagnostics_outbox_reexports_all_public_symbols() -> None:
    for name in diagnostics_outbox.__all__:
        assert hasattr(diagnostics_outbox, name), name
    assert diagnostics_outbox.DiagnosticsOutboxService is not None
    assert diagnostics_outbox.DiagnosticsOutboxWorker is not None


def test_outbox_store_backoff_bounds() -> None:
    assert outbox_store.backoff_seconds(1) >= outbox_store.BASE_BACKOFF_SECONDS * 0.8
    assert outbox_store.backoff_seconds(20) <= outbox_store.MAX_BACKOFF_SECONDS
    assert outbox_store.backoff_seconds(1, retry_after=99999.0) == outbox_store.MAX_BACKOFF_SECONDS


def test_privacy_hook_forwards_through_store_and_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", RELAY_URL)
    seen: list[tuple[Path, tuple[str, ...], bool]] = []
    real_privacy = diagnostics_outbox.registry_privacy

    @contextmanager
    def recording_privacy(root: Path, names: tuple[str, ...], *, create: bool):
        seen.append((root, names, create))
        with real_privacy(root, names, create=create) as guard:
            yield guard

    monkeypatch.setattr(diagnostics_outbox, "registry_privacy", recording_privacy)
    svc = diagnostics_outbox.DiagnosticsOutboxService(
        root=tmp_path / "outbox",
        clock=lambda: 1_760_000_000.0,
        probe_capabilities=lambda _u: _caps(),
        send_attempt=lambda **_kw: ReportReceipt(
            status="received",
            status_url=f"{RELAY_URL}/api/reports/status/stub",
            support_reference="R-0000-0001",
            issue_url=None,
        ),
    )
    summary = svc.enqueue(
        _make_bundle(tmp_path / "bundle.zip"),
        description="Characterization test diagnostics report",
        consent=True,
        deferred_consent=True,
        probe_relay=False,
    )
    assert summary.state == "saved"
    assert seen
    seen.clear()

    assert svc.process_once() is True
    assert seen


def test_enter_post_fence_handles_cancel_and_expiry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", RELAY_URL)
    now = [1_760_000_000.0]
    svc = diagnostics_outbox.DiagnosticsOutboxService(
        root=tmp_path / "outbox",
        clock=lambda: now[0],
        probe_capabilities=lambda _u: _caps(),
        send_attempt=lambda **_kw: ReportReceipt(
            status="received",
            status_url=None,
            support_reference="R-0000-0002",
            issue_url=None,
        ),
    )
    entry = svc.enqueue(
        _make_bundle(tmp_path / "bundle.zip"),
        description="Report cancelled before post fence",
        consent=True,
        deferred_consent=True,
        probe_relay=False,
    )
    claimed = outbox_delivery.claim_next_due(svc._root(), svc._lock_path(svc._root()), now=now[0])
    assert claimed is not None and claimed.entry_id == entry.id

    now[0] += outbox_store.PENDING_TTL_SECONDS + 1.0
    assert (
        outbox_delivery.enter_post_fence(
            svc._root(), svc._lock_path(svc._root()), claimed, now=now[0]
        )
        is False
    )
    snap = svc.list_entries()
    assert snap.entries[0].state == "expired"
    assert snap.entries[0].has_local_payload is False
