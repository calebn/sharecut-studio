"""Characterization tests for the ``report_submission`` / ``submission_ledger`` split."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from podcast_mcp.services.support import report_submission, submission_ledger


def test_report_submission_reexports_ledger_types_and_helpers() -> None:
    assert report_submission.ReportSubmissionError is submission_ledger.ReportSubmissionError
    assert report_submission.RelayCapabilities is submission_ledger.RelayCapabilities
    assert report_submission.ReportReceipt is submission_ledger.ReportReceipt
    assert report_submission.ReportStatusUpdate is submission_ledger.ReportStatusUpdate
    assert report_submission._LedgerEntry is submission_ledger._LedgerEntry
    assert report_submission._LedgerDecision is submission_ledger._LedgerDecision
    assert report_submission._evaluate_existing_entry is submission_ledger._evaluate_existing_entry


def test_submission_ledger_stage_and_update_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path))
    now = time.time()
    ledger_path = submission_ledger._submission_ledger_path()
    ref = submission_ledger._LedgerRef(
        ledger_path=ledger_path,
        lock_path=submission_ledger._submission_ledger_lock_path(ledger_path),
        relay_url="https://relay.example.test",
        payload_digest="sha256:abc",
    )

    initial = submission_ledger.check_ledger_decision(ref, now=now)
    assert initial.needs_probe is True

    candidate_key = "a" * 32
    staged = submission_ledger.stage_pending_submission(
        ref, now=now, candidate_key=candidate_key, relay_supports_idempotency=True
    )
    assert staged.idempotency_key == candidate_key
    assert staged.relay_supports_idempotency is True

    submission_ledger._update_ledger_state(
        ref.ledger_path,
        ref.lock_path,
        relay_url=ref.relay_url,
        payload_digest=ref.payload_digest,
        state="accepted",
        status_url="https://relay.example.test/api/reports/rep-1",
        status="queued",
        support_reference="SUP-1234",
        now_fn=lambda: now + 5.0,
    )
    assert report_submission.is_known_report_status_url(
        "https://relay.example.test/api/reports/rep-1"
    )
    accepted = submission_ledger.check_ledger_decision(ref, now=now + 10.0)
    assert accepted.receipt is not None
    assert accepted.receipt.status_url == "https://relay.example.test/api/reports/rep-1"
    assert accepted.receipt.support_reference == "SUP-1234"
