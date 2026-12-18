from __future__ import annotations

from pathlib import Path

import pytest
from tests.fake_s3_server import FakeS3Server
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.services.media import bucket_setup as bs
from podcast_mcp.services.media.object_store_cors import CorsProbe

ORIGIN = "https://share.example.test"
runner = CliRunner()
ADMIN_ENV = {bs.ADMIN_ID_ENV: "admin-id", bs.ADMIN_SECRET_ENV: "admin-secret"}


def relay_yaml(tmp_path: Path, endpoint_url: str, bucket: str) -> Path:
    path = tmp_path / "relay.yaml"
    path.write_text(
        f"public_base_url: {ORIGIN}\n"
        "object_store:\n"
        f"  endpoint_url: {endpoint_url}\n"
        "  region: auto\n"
        f"  bucket: {bucket}\n"
        "  access_key_id: upload-id\n"
        "  secret_access_key: upload-secret\n",
        encoding="utf-8",
    )
    return path


@pytest.fixture(autouse=True)
def _no_ambient_admin_key(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ADMIN_ENV:
        monkeypatch.delenv(name, raising=False)


def _boto_missing(*_args: object) -> object:
    raise bs.BucketSetupError(
        "boto3 is required; install with: pip install 'podcast-mcp[object-store]'"
    )


@pytest.mark.parametrize("command", ["bucket-check", "bucket-setup"])
def test_a_missing_boto3_is_a_plain_message_not_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    config = relay_yaml(tmp_path, "https://sfo3.example.test", "example-bucket")
    monkeypatch.setattr("podcast_mcp.cli.relay.make_admin_client", _boto_missing)
    result = runner.invoke(app, ["relay", command, "--config", str(config)], env=ADMIN_ENV)
    assert result.exit_code == 1
    assert "boto3 is required" in result.output
    assert not isinstance(result.exception, bs.BucketSetupError)


@pytest.mark.parametrize("status", [403, 500])
def test_check_prints_unknown_when_the_probe_is_refused_or_the_store_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    monkeypatch.setattr(
        "podcast_mcp.cli.relay.guest_check", lambda cfg, origin: CorsProbe("ok", ORIGIN)
    )
    with FakeS3Server("s3") as server:
        server.inject(
            method="POST", path_contains="uploads", kind="status", status=status, times=50
        )
        config = relay_yaml(tmp_path, server.endpoint_url, server.bucket)
        result = runner.invoke(app, ["relay", "bucket-check", "--config", str(config)])
    assert result.exit_code == 0
    assert "Part checksum: unknown (" in result.output
    assert "Part checksum: md5" not in result.output


def test_check_still_prints_md5_for_a_store_without_sha256_part_checksums(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "podcast_mcp.cli.relay.guest_check", lambda cfg, origin: CorsProbe("ok", ORIGIN)
    )
    with FakeS3Server("minio") as server:
        config = relay_yaml(tmp_path, server.endpoint_url, server.bucket)
        result = runner.invoke(app, ["relay", "bucket-check", "--config", str(config)])
    assert "Part checksum: md5" in result.output


@pytest.mark.parametrize("profile", ["s3", "r2", "minio"])
def test_the_lifecycle_put_carries_content_md5_for_every_profile(profile: str) -> None:
    with FakeS3Server(profile) as server:
        cfg = server.config()
        client = bs.make_admin_client(cfg, bs.AdminCredentials("admin-id", "admin-secret"))
        assert bs.setup_bucket_lifecycle(client, cfg.bucket).state == "added"
        assert server.lifecycle_xml is not None
