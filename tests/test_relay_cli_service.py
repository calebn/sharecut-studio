"""Unit tests for RelayCliService and thin ``podcast relay`` CLI orchestration."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.services.collaboration import RelayCliService, RelayCliView, relay_cli
from podcast_mcp.services.media import (
    EXPIRE_REC_UPLOADS_RULE_ID,
    BucketCorsResult,
    BucketLifecycleResult,
    BucketSetupError,
)
from podcast_mcp.services.media.object_store_cors import CorsProbe

runner = CliRunner()

_ORIGIN = "https://share.example.test"


def _write_relay_yaml(directory: Path, *, public_url: str = _ORIGIN) -> Path:
    cfg = directory / "relay.yaml"
    cfg.write_text(
        f"public_base_url: {public_url}\n"
        "object_store:\n"
        "  endpoint_url: https://sfo3.example.test\n"
        "  region: sfo3\n"
        "  bucket: media-bucket\n"
        "  access_key_id: upload-id\n"
        "  secret_access_key: upload-secret\n",
        encoding="utf-8",
    )
    return cfg


def test_check_bucket_rejects_loopback_origin_without_override(tmp_path: Path) -> None:
    cfg = _write_relay_yaml(tmp_path, public_url="http://127.0.0.1:8787")
    view = RelayCliService.check_bucket(cfg)
    assert isinstance(view, RelayCliView)
    assert view.exit_code == 2
    assert view.lines == (
        (
            "public_base_url is http://127.0.0.1:8787 (loopback), not a public share origin. "
            "Set public_base_url in relay.yaml or pass --origin https://your.share.domain.",
            True,
        ),
    )


def test_check_bucket_invalid_origin_exits_2(tmp_path: Path) -> None:
    cfg = _write_relay_yaml(tmp_path)
    view = RelayCliService.check_bucket(cfg, origin="not a url")
    assert view.exit_code == 2
    assert view.lines[0][1] is True
    assert view.lines[0][0].startswith("Invalid origin:")


def test_check_bucket_guest_probe_ok_and_lifecycle_variants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _write_relay_yaml(tmp_path)
    for name in (
        "PODCAST_OBJECT_STORE_ADMIN_ACCESS_KEY_ID",
        "PODCAST_OBJECT_STORE_ADMIN_SECRET_ACCESS_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(relay_cli, "guest_check", lambda store, origin: CorsProbe("ok", origin))
    monkeypatch.setattr(relay_cli, "part_checksum_support", lambda store: "sha256")
    view = RelayCliService.check_bucket(cfg)
    assert view.exit_code == 0
    assert "allows https://share.example.test (a guest's request" in view.lines[0][0]
    assert "Lifecycle: unknown (needs an admin key)." in view.lines[1][0]
    assert "Part checksum: sha256" in view.lines[1][0]


def test_format_lifecycle_and_checksum_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _write_relay_yaml(tmp_path)
    loaded = relay_cli._load_bucket_and_origin(cfg, None)
    assert not isinstance(loaded, RelayCliView)
    store, _ = loaded
    monkeypatch.setattr(relay_cli, "check_bucket_lifecycle", lambda c, b: [])
    assert relay_cli.format_lifecycle_line(object(), store).startswith("Lifecycle: set (")

    monkeypatch.setattr(
        relay_cli, "check_bucket_lifecycle", lambda c, b: [EXPIRE_REC_UPLOADS_RULE_ID]
    )
    assert "no rule expiring" in relay_cli.format_lifecycle_line(object(), store)

    monkeypatch.setattr(relay_cli, "check_bucket_lifecycle", lambda c, b: ["abort-incomplete"])
    assert "no rule aborting" in relay_cli.format_lifecycle_line(object(), store)

    def raise_err(*_args: Any) -> Any:
        raise BucketSetupError("denied")

    monkeypatch.setattr(relay_cli, "check_bucket_lifecycle", raise_err)
    assert relay_cli.format_lifecycle_line(object(), store) == "Lifecycle: unknown (denied)"

    monkeypatch.setattr(relay_cli, "part_checksum_support", raise_err)
    assert relay_cli.format_checksum_line(store) == "Part checksum: unknown (denied)"


def test_setup_bucket_already_set_warns_short_expose_and_lifecycle_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _write_relay_yaml(tmp_path)
    monkeypatch.setenv("PODCAST_OBJECT_STORE_ADMIN_ACCESS_KEY_ID", "adm")
    monkeypatch.setenv("PODCAST_OBJECT_STORE_ADMIN_SECRET_ACCESS_KEY", "sec")
    monkeypatch.setattr(relay_cli, "make_admin_client", lambda store, creds: object())
    monkeypatch.setattr(
        relay_cli,
        "setup_bucket_cors",
        lambda *_a, **_kw: BucketCorsResult(
            bucket="media-bucket",
            origin=_ORIGIN,
            state="already_set",
            kept=2,
            missing_expose=["accept-ranges"],
        ),
    )

    def fail_lifecycle(*_a: Any, **_kw: Any) -> BucketLifecycleResult:
        raise BucketSetupError("no lifecycle perm")

    monkeypatch.setattr(relay_cli, "setup_bucket_lifecycle", fail_lifecycle)
    view = RelayCliService.setup_bucket(cfg)
    assert view.exit_code == 1
    assert view.lines[0] == (
        "Bucket media-bucket already allows https://share.example.test. Nothing changed.",
        False,
    )
    assert view.lines[1][1] is True
    assert "does not expose accept-ranges" in view.lines[1][0]
    assert view.lines[2] == (
        "CORS is done, but the lifecycle rules were not: no lifecycle perm",
        True,
    )


def test_lookup_report_requires_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PODCAST_REPORT_STORE", raising=False)
    view = RelayCliService.lookup_report("R-2026-ABCD")
    assert view.exit_code == 2
    assert "No report store configured" in view.lines[0][0]


def test_lookup_report_cli_outcomes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PODCAST_REPORT_STORE", str(tmp_path))

    invalid = runner.invoke(app, ["relay", "report-lookup", "bad"])
    assert invalid.exit_code == 2
    assert "R-XXXX-XXXX" in invalid.output

    missing_db = runner.invoke(app, ["relay", "report-lookup", "R-2345-6789"])
    assert missing_db.exit_code == 1
    assert "No report store" in missing_db.output

    db_path = tmp_path / "reports.sqlite3"
    created = time.time()
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            "CREATE TABLE reports ("
            "support_reference TEXT PRIMARY KEY, state TEXT NOT NULL, "
            "issue_url TEXT, created REAL NOT NULL, attempts INTEGER NOT NULL)"
        )
        conn.execute(
            "INSERT INTO reports VALUES (?, ?, ?, ?, ?)",
            (
                "R-2345-6789",
                "published",
                "https://github.com/calebn/sharecut-studio/issues/1",
                created,
                1,
            ),
        )
        conn.commit()

    found = runner.invoke(app, ["relay", "report-lookup", "R-2345-6789", "--json"])
    assert found.exit_code == 0, found.output
    payload = json.loads(found.output)
    assert payload["outcome"] == "found"
    assert payload["support_reference"] == "R-2345-6789"
    assert payload["status"] == "published"
    assert payload["issue_url"] == "https://github.com/calebn/sharecut-studio/issues/1"
