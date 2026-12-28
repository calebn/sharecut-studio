"""Unit tests for host diagnostics orchestration in ``services/support/diagnostics_host``."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from podcast_mcp.services.support import diagnostics_host
from podcast_mcp.services.support.diagnostics import EpisodeOpenCode, bundle_filename
from podcast_mcp.services.support.diagnostics_outbox import (
    DiagnosticsOutboxService,
    OutboxError,
)
from podcast_mcp.util.coded_error import CodedValueError


def test_collect_diagnostics_meta_handles_missing_relay_and_outbox_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PODCAST_REPORT_RELAY_URL", raising=False)
    monkeypatch.setenv("PODCAST_DISTRIBUTION_SUPPORT_URL", "https://support.example.test/help")
    outbox = MagicMock(spec=DiagnosticsOutboxService)
    outbox.pending_count.side_effect = OutboxError("corrupt", code="outbox_corrupt")

    meta = diagnostics_host.collect_diagnostics_meta(outbox)

    assert meta["report_available"] is False
    assert meta["pending_reports_count"] == 0
    assert meta["support_url"] == "https://support.example.test/help"


def test_resolve_registered_bundle_validates_name_registration_and_size(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = SimpleNamespace(diagnostics_bundles={})
    with pytest.raises(CodedValueError) as bad_name:
        diagnostics_host.resolve_registered_bundle(state, "../escape.zip")
    assert bad_name.value.code == "bundle_filename_invalid"

    valid_name = bundle_filename()
    with pytest.raises(CodedValueError) as missing_reg:
        diagnostics_host.resolve_registered_bundle(state, valid_name)
    assert missing_reg.value.code == "bundle_not_found"

    bundle_path = tmp_path / valid_name
    bundle_path.write_bytes(b"PK\x03\x04payload")
    diagnostics_host.register_bundle(state, valid_name, tmp_path)

    assert diagnostics_host.resolve_registered_bundle_download(state, valid_name) == bundle_path
    monkeypatch.setattr(diagnostics_host, "MAX_BUNDLE_BYTES", 2)
    with pytest.raises(CodedValueError) as too_large:
        diagnostics_host.resolve_registered_bundle_download(state, valid_name)
    assert too_large.value.code == "bundle_not_found"


def test_enqueue_host_diagnostics_outbox_requires_both_consents(tmp_path: Path) -> None:
    state = SimpleNamespace(diagnostics_bundles={})
    name = bundle_filename()
    (tmp_path / name).write_bytes(b"PK\x03\x04")
    diagnostics_host.register_bundle(state, name, tmp_path)
    mock_summary = MagicMock()
    outbox = MagicMock(spec=DiagnosticsOutboxService)
    outbox.enqueue.return_value = mock_summary

    with pytest.raises(CodedValueError) as denied:
        diagnostics_host.enqueue_host_diagnostics_outbox(
            state=state,
            outbox=outbox,
            filename=name,
            description="Deferred",
            consent=True,
            deferred_consent=False,
        )
    assert denied.value.code == "report_consent_required"

    res = diagnostics_host.enqueue_host_diagnostics_outbox(
        state=state,
        outbox=outbox,
        filename=name,
        description="Deferred",
        consent=True,
        deferred_consent=True,
    )
    assert res is mock_summary
    outbox.enqueue.assert_called_once()


def test_submit_and_status_track_status_url_and_require_consent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = SimpleNamespace(diagnostics_bundles={})
    name = bundle_filename()
    bundle_path = tmp_path / name
    bundle_path.write_bytes(b"PK\x03\x04")
    diagnostics_host.register_bundle(state, name, tmp_path)

    with pytest.raises(CodedValueError) as denied:
        diagnostics_host.submit_host_diagnostics_report(
            state=state,
            filename=name,
            description="Needs help",
            consent=False,
        )
    assert denied.value.code == "report_consent_required"

    monkeypatch.setattr(
        diagnostics_host,
        "submit_bundle",
        lambda path, *, description: {
            "status": "queued",
            "status_url": "https://relay.example.test/r/1",
            "support_reference": "R-1111-2222",
            "issue_url": None,
        },
    )
    monkeypatch.setattr(diagnostics_host, "is_known_report_status_url", lambda _u: False)
    monkeypatch.setattr(
        diagnostics_host,
        "get_report_status",
        lambda url: {
            "status": "published",
            "issue_url": "https://example.test/i/1",
            "support_reference": "R-1111-2222",
        },
    )
    outbox = MagicMock(spec=DiagnosticsOutboxService)
    outbox.is_known_status_url.return_value = False

    res = diagnostics_host.submit_host_diagnostics_report(
        state=state,
        filename=name,
        description="Needs help",
        consent=True,
    )
    assert res["status"] == "queued"
    assert state.diagnostics_report_statuses == {"https://relay.example.test/r/1"}

    status = diagnostics_host.check_host_report_status(
        state=state,
        outbox=outbox,
        url="https://relay.example.test/r/1",
    )
    assert status["status"] == "published"

    with pytest.raises(CodedValueError) as unknown:
        diagnostics_host.check_host_report_status(
            state=state,
            outbox=outbox,
            url="https://relay.example.test/r/unknown",
        )
    assert unknown.value.code == "report_not_found"


def test_load_diagnostics_episode_handles_empty_missing_and_open_failure(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert diagnostics_host.load_diagnostics_episode(
        None,
        served_project=None,
        resolve_path=lambda p: Path(p),
    ) == (None, None)

    missing = tmp_path / "episode.sharecut"
    with caplog.at_level(logging.WARNING):
        project, unopened = diagnostics_host.load_diagnostics_episode(
            None,
            served_project=missing,
            resolve_path=lambda _p: None,
        )
    assert project is None
    assert unopened is not None
    assert unopened.code == EpisodeOpenCode.NOT_FOUND
    assert unopened.workspace == missing.parent

    def boom(_path: Path) -> object:
        raise RuntimeError("sensitive internal detail")

    monkeypatch.setattr(diagnostics_host.ProjectWorkspace, "open", boom)
    with caplog.at_level(logging.WARNING):
        failed_project, failed_unopened = diagnostics_host.load_diagnostics_episode(
            str(missing),
            served_project=None,
            resolve_path=lambda p: Path(p),
        )
    assert failed_project is None
    assert failed_unopened == diagnostics_host.UnopenedEpisode(
        code=EpisodeOpenCode.FAILED,
        workspace=missing.parent,
    )
    assert "sensitive internal detail" not in caplog.text


def test_collect_job_snapshots_returns_empty_without_manager() -> None:
    assert diagnostics_host.collect_job_snapshots(None) == []
