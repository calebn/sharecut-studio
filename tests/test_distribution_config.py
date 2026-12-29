from __future__ import annotations

import base64
import json
import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import cast
from urllib.parse import urlparse

import pytest
from click.testing import Result
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.config.distribution import (
    DistributionProfileError,
    compact_product_name,
    distribution_profile_from_mapping,
    icon_name,
    load_distribution_profile,
    macos_document_types_plist,
    pinned_lease_keys,
    runtime_distribution_metadata,
    tauri_distribution_overlay,
)
from podcast_mcp.config.runtime import load_host_runtime_config
from podcast_mcp.services.support.config_check import ConfigMode, run_config_checks
from podcast_mcp.util.project_file_extension import PROJECT_FILE_EXTENSION
from script_loader import load_script

gen: ModuleType = load_script("export_entitlement_lease_vectors", register=True)

ROOT = Path(__file__).resolve().parents[1]


def _minisign_file(comment: str, body: bytes) -> str:
    text = f"untrusted comment: {comment}\n{base64.b64encode(body).decode()}\n"
    return base64.b64encode(text.encode()).decode()


PUBLIC_KEY = _minisign_file("minisign public key: placeholder", b"Ed" + bytes(range(40)))
SECRET_KEY = _minisign_file("rsign encrypted secret key", b"Ed" + bytes(range(100)))


def _valid_profile() -> dict[str, object]:
    return {
        "version": 1,
        "product_name": "Example Studio",
        "bundle_identifier": "test.example.studio",
        "deep_link_schemes": ["example-studio"],
        "allowed_https_share_origins": ["https://share.example.test"],
        "support_url": "https://support.example.test",
        "privacy_url": "https://www.example.test/privacy",
        "repository_url": "https://code.example.test/repo",
        "release_manifest_url": "https://download.example.test/latest.json",
        "bootstrap_cdn_base": None,
        "updater_endpoint": None,
        "updater_public_key": None,
    }


def test_development_profile_generates_checked_in_tauri_identity() -> None:
    profile = load_distribution_profile()
    overlay = tauri_distribution_overlay(profile)
    tauri = json.loads(
        (ROOT / "gui" / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
    )
    assert tauri["productName"] == overlay["productName"]
    assert tauri["identifier"] == overlay["identifier"]
    assert tauri["plugins"]["deep-link"] == overlay["plugins"]["deep-link"]


def test_runtime_distribution_metadata_accepts_only_public_https_values() -> None:
    metadata = runtime_distribution_metadata(
        {
            "PODCAST_DISTRIBUTION_SUPPORT_URL": "https://support.example.test/help",
            "PODCAST_DISTRIBUTION_PRIVACY_URL": "http://privacy.example.test",
            "PODCAST_DISTRIBUTION_REPOSITORY_URL": "https://127.0.0.1/repository",
            "PODCAST_DISTRIBUTION_RELEASE_MANIFEST_URL": "https://downloads.example.test/latest.json",
        }
    )
    assert metadata.support_url == "https://support.example.test/help"
    assert metadata.privacy_url == "https://github.com/calebn/sharecut-studio/blob/main/PRIVACY.md"
    assert metadata.repository_url == "https://github.com/calebn/sharecut-studio"
    assert metadata.release_manifest_url == "https://downloads.example.test/latest.json"


def test_runtime_distribution_metadata_falls_closed_for_missing_or_invalid_release_url() -> None:
    metadata = runtime_distribution_metadata(
        {"PODCAST_DISTRIBUTION_RELEASE_MANIFEST_URL": "http://downloads.example.test"}
    )
    assert metadata.release_manifest_url is None


def test_distribution_profile_normalizes_urls_used_by_overlay_and_runtime_metadata() -> None:
    raw = _valid_profile()
    raw["allowed_https_share_origins"] = [" HTTPS://Share.Example.Test/ "]
    raw["support_url"] = " HTTPS://Support.Example.Test/help/ "
    raw["privacy_url"] = "HTTPS://WWW.Example.Test/privacy/"
    raw["repository_url"] = "HTTPS://Code.Example.Test/repo/"
    raw["release_manifest_url"] = "HTTPS://Download.Example.Test/latest.json/"

    profile = distribution_profile_from_mapping(raw)
    overlay = tauri_distribution_overlay(profile)

    assert profile.allowed_https_share_origins == ("https://share.example.test",)
    assert overlay["plugins"]["deep-link"]["mobile"][0]["host"] == "share.example.test"
    assert profile.support_url == "https://support.example.test/help"
    assert profile.privacy_url == "https://www.example.test/privacy"
    assert profile.repository_url == "https://code.example.test/repo"
    assert profile.release_manifest_url == "https://download.example.test/latest.json"


def _cargo_distribution_constants(stdout: str, manifest: Path) -> Path:
    messages = [json.loads(line) for line in stdout.splitlines() if line.startswith("{")]
    packages = {
        message["package_id"]
        for message in messages
        if message.get("reason") == "compiler-artifact"
        and Path(message["manifest_path"]).resolve() == manifest.resolve()
    }
    assert len(packages) == 1, "Cargo must identify exactly one package for the manifest"
    package = packages.pop()
    assert isinstance(package, str) and package, "Cargo package ID must be nonempty"
    outputs = [
        message["out_dir"]
        for message in messages
        if message.get("reason") == "build-script-executed" and message["package_id"] == package
    ]
    assert len(outputs) == 1, "Cargo must report exactly one build-script output for the package"
    output = outputs[0]
    assert isinstance(output, str) and output, "Cargo build-script output must be nonempty"
    generated = Path(output) / "distribution.rs"
    assert generated.is_file(), "Cargo build-script output must contain distribution.rs"
    return generated


@pytest.fixture
def cargo_distribution_messages(tmp_path: Path) -> tuple[Path, Path, list[dict[str, object]]]:
    manifest = tmp_path / "desktop/Cargo.toml"
    output = tmp_path / "separate-build-cache/opaque-output"
    output.mkdir(parents=True)
    generated = output / "distribution.rs"
    generated.write_text('pub const CONTROL: &str = "ordinary";\n', encoding="utf-8")
    messages: list[dict[str, object]] = [
        {
            "reason": "compiler-artifact",
            "manifest_path": str(tmp_path / "dependency/Cargo.toml"),
            "package_id": "opaque-dependency",
        },
        {
            "reason": "build-script-executed",
            "package_id": "opaque-dependency",
            "out_dir": str(tmp_path / "unrelated"),
        },
        {
            "reason": "compiler-artifact",
            "manifest_path": str(manifest),
            "package_id": "opaque-desktop",
        },
        {
            "reason": "build-script-executed",
            "package_id": "opaque-desktop",
            "out_dir": str(output),
        },
    ]
    return manifest, generated, messages


@pytest.mark.parametrize("fresh", [False, True])
def test_cargo_distribution_output_follows_exact_manifest_and_reported_directory(
    cargo_distribution_messages: tuple[Path, Path, list[dict[str, object]]], fresh: bool
) -> None:
    manifest, generated, messages = cargo_distribution_messages
    messages[2]["fresh"] = fresh
    messages.insert(3, dict(messages[2]))
    stdout = "ordinary non-JSON tool output\n" + "\n".join(map(json.dumps, messages))
    assert _cargo_distribution_constants(stdout, manifest) == generated
    assert generated.read_text(encoding="utf-8") == 'pub const CONTROL: &str = "ordinary";\n'


@pytest.mark.parametrize(
    "mutation",
    [
        "missing-package",
        "ambiguous-package",
        "missing-output",
        "ambiguous-output",
        "empty-output",
        "missing-file",
    ],
)
def test_cargo_distribution_output_rejects_missing_or_ambiguous_results(
    cargo_distribution_messages: tuple[Path, Path, list[dict[str, object]]], mutation: str
) -> None:
    manifest, generated, messages = cargo_distribution_messages
    match mutation:
        case "missing-package":
            messages.pop(2)
        case "ambiguous-package":
            messages.append(messages[2] | {"package_id": "another-package"})
        case "missing-output":
            messages.pop(3)
        case "ambiguous-output":
            messages.append(dict(messages[3]))
        case "empty-output":
            messages[3]["out_dir"] = ""
        case "missing-file":
            generated.unlink()
    with pytest.raises(AssertionError):
        _cargo_distribution_constants("\n".join(map(json.dumps, messages)), manifest)


def test_rust_distribution_constants_use_the_validated_normalized_profile(tmp_path: Path) -> None:
    raw = _valid_profile()
    raw["allowed_https_share_origins"] = [" HTTPS://Share.Example.Test/ "]
    raw["support_url"] = " HTTPS://Support.Example.Test/help/ "
    raw["privacy_url"] = "HTTPS://WWW.Example.Test/privacy/"
    raw["repository_url"] = "HTTPS://Code.Example.Test/repo/"
    raw["release_manifest_url"] = "HTTPS://Download.Example.Test/latest.json/"
    profile_path = tmp_path / "distribution.json"
    profile_path.write_text(json.dumps(raw), encoding="utf-8")
    target_dir = tmp_path / "target"
    env = os.environ | {
        "PODCAST_DISTRIBUTION_PROFILE": str(profile_path),
        "CARGO_TARGET_DIR": str(target_dir),
    }

    completed = subprocess.run(
        [
            "cargo",
            "check",
            "--manifest-path",
            "gui/desktop/src-tauri/Cargo.toml",
            "--no-default-features",
            "--message-format=json",
        ],
        cwd=ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    generated = _cargo_distribution_constants(
        completed.stdout, ROOT / "gui/desktop/src-tauri/Cargo.toml"
    )
    constants = generated.read_text(encoding="utf-8")

    assert 'ALLOWED_HTTPS_SHARE_ORIGINS: &[&str] = &["https://share.example.test"]' in constants
    assert 'SUPPORT_URL: &str = "https://support.example.test/help"' in constants
    assert 'PRIVACY_URL: &str = "https://www.example.test/privacy"' in constants
    assert 'REPOSITORY_URL: &str = "https://code.example.test/repo"' in constants
    assert (
        'RELEASE_MANIFEST_URL: Option<&str> = Some("https://download.example.test/latest.json")'
        in constants
    )


@pytest.mark.parametrize(
    "value",
    [
        "https://[2001:db8::1",
        "https://example.test:99999/path",
        "https://example.test\uff0fpath",
    ],
)
def test_distribution_profile_converts_url_parser_failures_to_validation_errors(value: str) -> None:
    raw = _valid_profile()
    raw["support_url"] = value

    with pytest.raises(DistributionProfileError, match="absolute HTTPS URL"):
        distribution_profile_from_mapping(raw)


def test_runtime_distribution_metadata_falls_back_when_url_parsing_fails() -> None:
    metadata = runtime_distribution_metadata(
        {
            "PODCAST_DISTRIBUTION_SUPPORT_URL": "https://[2001:db8::1",
            "PODCAST_DISTRIBUTION_PRIVACY_URL": "https://example.test:99999/privacy",
            "PODCAST_DISTRIBUTION_REPOSITORY_URL": "https://example.test\uff0frepository",
        }
    )

    assert metadata.support_url == "https://github.com/calebn/sharecut-studio/issues"
    assert metadata.privacy_url == "https://github.com/calebn/sharecut-studio/blob/main/PRIVACY.md"
    assert metadata.repository_url == "https://github.com/calebn/sharecut-studio"


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("allowed_https_share_origins", ["http://share.example.test"], "absolute HTTPS"),
        ("allowed_https_share_origins", ["https://share.example.test/path"], "without port"),
        ("allowed_https_share_origins", ["https://share.example.test:8443"], "without port"),
        ("allowed_https_share_origins", ["https://share.example.test?x=1"], "query"),
        ("deep_link_schemes", ["https"], "invalid custom"),
        ("bundle_identifier", "one-part", "reverse-DNS"),
        ("product_name", "Injected\nName", "control characters"),
    ],
)
def test_distribution_profile_rejects_unsafe_identity(
    field: str, value: object, message: str
) -> None:
    raw = _valid_profile()
    raw[field] = value
    with pytest.raises(DistributionProfileError, match=message):
        distribution_profile_from_mapping(raw)


def test_distribution_profile_rejects_secret_shaped_fields() -> None:
    raw = _valid_profile()
    raw["signing_password"] = "never-commit-me"
    with pytest.raises(DistributionProfileError, match="looks like a secret") as caught:
        distribution_profile_from_mapping(raw)
    assert "never-commit-me" not in str(caught.value)


def test_tauri_overlay_preserves_exact_hosts_and_custom_schemes() -> None:
    overlay = tauri_distribution_overlay(distribution_profile_from_mapping(_valid_profile()))
    deep = overlay["plugins"]["deep-link"]
    assert deep["desktop"]["schemes"] == ["example-studio"]
    assert deep["mobile"][0]["host"] == "share.example.test"
    assert deep["mobile"][0]["pathPrefix"] == ["/r/", "/rec/"]


def test_the_icon_name_is_the_short_name_when_the_profile_sets_one() -> None:
    raw = _valid_profile()
    assert icon_name(distribution_profile_from_mapping(raw)) == "Example Studio"
    raw["short_name"] = "Example"
    profile = distribution_profile_from_mapping(raw)
    assert (profile.short_name, icon_name(profile)) == ("Example", "Example")


def test_compact_product_name_is_shared_build_and_release_identity() -> None:
    profile = distribution_profile_from_mapping(_valid_profile())
    assert compact_product_name(profile) == "ExampleStudio"


def test_generator_check_only_uses_the_same_validator(tmp_path: Path) -> None:
    path = tmp_path / "distribution.json"
    path.write_text(json.dumps(_valid_profile()), encoding="utf-8")
    script = ROOT / "scripts" / "generate_distribution_config.py"
    valid = subprocess.run(
        [sys.executable, str(script), "--profile", str(path), "--check-only"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert valid.returncode == 0
    raw = _valid_profile()
    raw["host_token"] = "must-not-leak"
    path.write_text(json.dumps(raw), encoding="utf-8")
    invalid = subprocess.run(
        [sys.executable, str(script), "--profile", str(path), "--check-only"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert invalid.returncode != 0
    assert "looks like a secret" in invalid.stderr
    assert "must-not-leak" not in invalid.stderr


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("version", 2, "version must be 1"),
        ("product_name", "", "1-64 characters"),
        ("short_name", "", "1-15 characters"),
        ("short_name", "A name past fifteen", "1-15 characters"),
        ("short_name", "Bad\nName", "control characters"),
        ("deep_link_schemes", "example", "must be an array"),
        ("allowed_https_share_origins", "https://share.example.test", "must be an array"),
        ("support_url", "https://user@example.test", "user information"),
        ("privacy_url", "https://127.0.0.1/privacy", "public host"),
    ],
)
def test_distribution_profile_rejects_malformed_fields(
    field: str, value: object, message: str
) -> None:
    raw = _valid_profile()
    raw[field] = value
    with pytest.raises(DistributionProfileError, match=message):
        distribution_profile_from_mapping(raw)


def test_distribution_profile_rejects_unknown_fields_and_orphan_scheme() -> None:
    raw = _valid_profile()
    raw["unexpected"] = True
    with pytest.raises(DistributionProfileError, match="unknown distribution profile fields"):
        distribution_profile_from_mapping(raw)

    raw = _valid_profile()
    raw["allowed_https_share_origins"] = []
    with pytest.raises(DistributionProfileError, match="require at least one"):
        distribution_profile_from_mapping(raw)


def test_load_distribution_profile_rejects_invalid_json_shapes(tmp_path: Path) -> None:
    path = tmp_path / "distribution.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(DistributionProfileError, match="cannot parse"):
        load_distribution_profile(path)
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(DistributionProfileError, match="must be a JSON object"):
        load_distribution_profile(path)


def test_config_check_modes_and_secret_redaction(tmp_path: Path) -> None:
    runner = CliRunner()
    local = runner.invoke(app, ["config", "check", "--mode", "local"])
    assert local.exit_code == 0
    assert "needs no relay" in local.output

    relay = tmp_path / "relay.yaml"
    relay.write_text(
        "relay_url: wss://relay.example.test/tunnel\npublic_base_url: https://share.example.test\n",
        encoding="utf-8",
    )
    missing = runner.invoke(
        app,
        ["config", "check", "--mode", "self-hosted", "--relay-config", str(relay)],
    )
    assert missing.exit_code == 1
    assert "requires PODCAST_RELAY_HOST_TOKEN" in missing.output

    relay.write_text(relay.read_text(encoding="utf-8") + "host_token: hidden-value\n")
    valid = runner.invoke(
        app,
        ["config", "check", "--mode", "self-hosted", "--relay-config", str(relay)],
    )
    assert valid.exit_code == 0
    assert "hidden-value" not in valid.output
    assert "credentials redacted" not in valid.output


OWNER_HOSTS = ("sudo." + "science", "cdn.sharecut." + "studio")
RELAY_EXAMPLE = ROOT / "config" / "relay.example.yaml"


def _example_copy(tmp_path: Path) -> Path:
    copy = tmp_path / "relay.yaml"
    copy.write_text(RELAY_EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    return copy


@pytest.fixture
def clean_relay_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The self-hosted check reads the process environment; start from none of it."""
    for name in list(os.environ):
        if name.startswith(("PODCAST_RELAY_", "PODCAST_OBJECT_STORE_", "PODCAST_REPORT_")):
            monkeypatch.delenv(name)
    monkeypatch.delenv("PODCAST_CONFIG_DIR", raising=False)


def _check_self_hosted(config: Path, env: dict[str, str] | None = None) -> Result:
    return CliRunner().invoke(
        app,
        ["config", "check", "--mode", "self-hosted", "--relay-config", str(config)],
        env=env,
    )


def test_relay_example_loads_with_example_hosts_only(tmp_path: Path) -> None:
    config = load_host_runtime_config(_example_copy(tmp_path), environ={})
    assert config.object_store is not None
    urls = [
        config.relay.relay_url,
        config.relay.public_base_url,
        config.object_store.endpoint_url,
        config.object_store.cdn_endpoint or "",
    ]
    assert all(url.startswith(("https://", "wss://")) for url in urls)
    hosts = [urlparse(url).hostname or "" for url in urls]
    assert all(host.endswith(".example.test") for host in hosts)
    raw = RELAY_EXAMPLE.read_text(encoding="utf-8").lower()
    assert not [host for host in OWNER_HOSTS if host in raw]
    assert config.relay.host_token.startswith("REPLACE_WITH_")


def test_relay_example_passes_self_hosted_config_check_from_a_copy(
    tmp_path: Path, clean_relay_env: None
) -> None:
    config = _example_copy(tmp_path)
    result = _check_self_hosted(config)
    assert result.exit_code == 0, result.output
    assert "Configuration is valid for self-hosted mode." in result.output
    assert "object store: configured" in result.output
    loaded = load_host_runtime_config(config, environ={})
    assert loaded.relay.host_token not in result.output
    assert loaded.object_store is not None
    assert loaded.object_store.secret_access_key not in result.output


def test_config_check_persists_relay_host_id_next_to_the_config(
    tmp_path: Path, clean_relay_env: None
) -> None:
    config = _example_copy(tmp_path)
    id_file = tmp_path / "relay_host_id"
    assert not id_file.exists()
    assert _check_self_hosted(config).exit_code == 0
    minted = id_file.read_text(encoding="utf-8").strip()
    assert minted
    assert id_file.stat().st_mode & 0o777 == 0o600
    assert _check_self_hosted(config).exit_code == 0
    assert id_file.read_text(encoding="utf-8").strip() == minted


def test_config_check_writes_no_relay_host_id_when_host_id_is_explicit(
    tmp_path: Path, clean_relay_env: None
) -> None:
    config = _example_copy(tmp_path)
    config.write_text(config.read_text(encoding="utf-8") + "host_id: host-1\n", encoding="utf-8")
    assert _check_self_hosted(config).exit_code == 0
    assert not (tmp_path / "relay_host_id").exists()

    config.write_text(config.read_text(encoding="utf-8").replace("host_id: host-1\n", ""))
    assert _check_self_hosted(config, {"PODCAST_RELAY_HOST_ID": "env-host"}).exit_code == 0
    assert not (tmp_path / "relay_host_id").exists()


def test_local_config_check_does_not_require_checkout_distribution_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Installed wheels do not include the contributor development profile."""
    monkeypatch.setattr(
        "podcast_mcp.config.distribution.default_distribution_profile_path",
        lambda: tmp_path / "config" / "distribution.dev.json",
    )

    report = run_config_checks("local")

    assert report.passed is True
    assert any("not required for local mode" in check.message for check in report.checks)


def test_config_check_treats_all_loopback_relay_addresses_as_local(tmp_path: Path) -> None:
    relay = tmp_path / "relay.yaml"
    relay.write_text("relay_url: ws://127.0.0.2:8080/tunnel\n", encoding="utf-8")

    report = run_config_checks("self-hosted", relay_config=relay)

    assert report.passed is True
    assert any("loopback development" in check.message for check in report.checks)


def test_distributor_mode_requires_release_manifest(tmp_path: Path) -> None:
    raw = _valid_profile()
    raw["release_manifest_url"] = None
    path = tmp_path / "distribution.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    result = CliRunner().invoke(
        app,
        [
            "config",
            "check",
            "--mode",
            "distributor",
            "--distribution-profile",
            str(path),
        ],
    )
    assert result.exit_code == 1
    assert "release_manifest_url" in result.output


def test_config_check_reports_invalid_files_without_secrets(tmp_path: Path) -> None:
    invalid_profile = tmp_path / "distribution.json"
    invalid_profile.write_text("{", encoding="utf-8")
    local = run_config_checks("local", distribution_profile=invalid_profile)
    assert local.passed is False
    assert any("development profile" in check.message for check in local.checks)

    invalid_relay = tmp_path / "relay.yaml"
    invalid_relay.write_text("host_token: hidden\nrelay_url: http://bad.example\n")
    hosted = run_config_checks("self-hosted", relay_config=invalid_relay)
    assert hosted.passed is False
    assert all("hidden" not in check.message for check in hosted.checks)

    distributor = run_config_checks("distributor", distribution_profile=invalid_profile)
    assert distributor.passed is False
    assert any("cannot parse distribution profile" in check.message for check in distributor.checks)


def test_config_check_reports_object_store_and_distributor_cdn(tmp_path: Path) -> None:
    relay = tmp_path / "relay.yaml"
    relay.write_text(
        "relay_url: wss://relay.example.test/tunnel\n"
        "host_token: host-secret\n"
        "public_base_url: https://share.example.test\n"
        "object_store:\n"
        "  endpoint_url: https://s3.example.test\n"
        "  region: region-1\n"
        "  bucket: media\n"
        "  access_key_id: key\n"
        "  secret_access_key: secret\n",
        encoding="utf-8",
    )
    hosted = run_config_checks("self-hosted", relay_config=relay)
    assert hosted.passed is True
    assert any("credentials redacted" in check.message for check in hosted.checks)

    raw = _valid_profile()
    raw["bootstrap_cdn_base"] = "https://cdn.example.test/assets"
    profile = tmp_path / "distribution.json"
    profile.write_text(json.dumps(raw), encoding="utf-8")
    distributor = run_config_checks("distributor", distribution_profile=profile)
    assert distributor.passed is True
    assert any("bootstrap CDN configured" in check.message for check in distributor.checks)


def test_config_check_rejects_distributor_without_origins_and_unknown_mode(tmp_path: Path) -> None:
    raw = _valid_profile()
    raw["deep_link_schemes"] = []
    raw["allowed_https_share_origins"] = []
    profile = tmp_path / "distribution.json"
    profile.write_text(json.dumps(raw), encoding="utf-8")
    distributor = run_config_checks("distributor", distribution_profile=profile)
    assert distributor.passed is False
    assert any("exact allowed HTTPS share origin" in check.message for check in distributor.checks)

    with pytest.raises(ValueError, match="unsupported config mode"):
        run_config_checks(cast(ConfigMode, "unknown"))


def test_updater_fields_are_required_and_both_or_neither() -> None:
    raw = _valid_profile()
    del raw["updater_endpoint"]
    with pytest.raises(DistributionProfileError, match="updater_endpoint is required"):
        distribution_profile_from_mapping(raw)

    raw = _valid_profile()
    raw["updater_endpoint"] = "https://cdn.example.test/latest.json"
    with pytest.raises(DistributionProfileError, match="both be set or both be null"):
        distribution_profile_from_mapping(raw)

    raw = _valid_profile()
    raw["updater_public_key"] = PUBLIC_KEY
    with pytest.raises(DistributionProfileError, match="both be set or both be null"):
        distribution_profile_from_mapping(raw)


def test_updater_profile_adds_nothing_to_the_overlay() -> None:
    raw = _valid_profile()
    raw["updater_endpoint"] = "HTTPS://CDN.Example.Test/desktop/latest.json"
    raw["updater_public_key"] = PUBLIC_KEY
    profile = distribution_profile_from_mapping(raw)

    overlay = tauri_distribution_overlay(profile)
    assert profile.updater_endpoint == "https://cdn.example.test/desktop/latest.json"
    assert overlay == tauri_distribution_overlay(
        distribution_profile_from_mapping(_valid_profile())
    )
    assert "updater" not in overlay["plugins"]
    assert "bundle" not in overlay


def test_profile_without_updater_overlay_has_no_updater_plugin() -> None:
    overlay = tauri_distribution_overlay(distribution_profile_from_mapping(_valid_profile()))
    assert "updater" not in overlay["plugins"]
    assert "bundle" not in overlay


@pytest.mark.parametrize(
    "endpoint",
    ["http://cdn.example.test/latest.json", "https://127.0.0.1/latest.json", "cdn.example.test"],
)
def test_updater_endpoint_must_be_public_https(endpoint: str) -> None:
    raw = _valid_profile()
    raw["updater_endpoint"] = endpoint
    raw["updater_public_key"] = PUBLIC_KEY
    with pytest.raises(DistributionProfileError, match="updater_endpoint"):
        distribution_profile_from_mapping(raw)


@pytest.mark.parametrize(
    ("key", "message"),
    [
        ("", "non-empty"),
        (123, "non-empty"),
        (PUBLIC_KEY + "\n", "without whitespace"),
        (PUBLIC_KEY[:20] + " " + PUBLIC_KEY[20:], "without whitespace"),
        ("A" * 2049, "at most 2048"),
        (SECRET_KEY, "holds a private key"),
        (_minisign_file("minisign public key: AB", b"Ed" + bytes(10)), "minisign public key file"),
        (_minisign_file("minisign public key: AB", b"XX" + bytes(40)), "minisign public key file"),
        (base64.b64encode(b"Ed" + bytes(40)).decode(), "minisign public key file"),
        ("not*base64", "without whitespace"),
    ],
)
def test_updater_public_key_rejects_malformed_and_private_material(
    key: object, message: str
) -> None:
    raw = _valid_profile()
    raw["updater_endpoint"] = "https://cdn.example.test/latest.json"
    raw["updater_public_key"] = key
    with pytest.raises(DistributionProfileError, match=message) as caught:
        distribution_profile_from_mapping(raw)
    if isinstance(key, str) and len(key) >= 40:
        assert key[10:40] not in str(caught.value)


def test_updater_public_key_field_is_not_mistaken_for_a_secret_name() -> None:
    raw = _valid_profile()
    raw["updater_endpoint"] = "https://cdn.example.test/latest.json"
    raw["updater_public_key"] = PUBLIC_KEY
    assert distribution_profile_from_mapping(raw).updater_public_key == PUBLIC_KEY
    raw["updater_private_key"] = SECRET_KEY
    with pytest.raises(DistributionProfileError, match="looks like a secret"):
        distribution_profile_from_mapping(raw)


def test_generator_overlay_carries_no_updater_data(tmp_path: Path) -> None:
    raw = _valid_profile()
    raw["updater_endpoint"] = "https://cdn.example.test/latest.json"
    raw["updater_public_key"] = PUBLIC_KEY
    profile = tmp_path / "distribution.json"
    profile.write_text(json.dumps(raw), encoding="utf-8")
    out = tmp_path / "overlay.json"
    script = ROOT / "scripts" / "generate_distribution_config.py"
    done = subprocess.run(
        [sys.executable, str(script), "--profile", str(profile), "--output", str(out)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    overlay = json.loads(out.read_text(encoding="utf-8"))
    assert "updater" not in overlay["plugins"]
    assert PUBLIC_KEY not in out.read_text(encoding="utf-8")
    assert "bundle" not in overlay


def test_distributor_check_reports_updater_state(tmp_path: Path) -> None:
    raw = _valid_profile()
    path = tmp_path / "distribution.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    off = run_config_checks("distributor", distribution_profile=path)
    assert off.passed is True
    assert any("in-app updates disabled" in check.message for check in off.checks)

    raw["updater_endpoint"] = "https://cdn.example.test/latest.json"
    raw["updater_public_key"] = PUBLIC_KEY
    path.write_text(json.dumps(raw), encoding="utf-8")
    on = run_config_checks("distributor", distribution_profile=path)
    assert any("updater endpoint and public key set" in check.message for check in on.checks)
    assert PUBLIC_KEY not in "".join(check.message for check in on.checks)


def test_profiles_validate_against_the_json_schema() -> None:
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((ROOT / "contracts" / "distribution-profile.schema.json").read_text())
    with_updater = _valid_profile() | {
        "updater_endpoint": "https://cdn.example.test/latest.json",
        "updater_public_key": PUBLIC_KEY,
    }
    dev = json.loads((ROOT / "config" / "distribution.dev.json").read_text())
    for document in (dev, _valid_profile(), with_updater):
        jsonschema.validate(document, schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({k: v for k, v in dev.items() if k != "updater_public_key"}, schema)


def test_schema_requires_updater_fields_to_be_both_set_or_both_null() -> None:
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((ROOT / "contracts" / "distribution-profile.schema.json").read_text())
    base = _valid_profile()
    jsonschema.validate(base, schema)
    for fields in (
        {"updater_endpoint": "https://c.example.test/l.json", "updater_public_key": None},
        {"updater_endpoint": None, "updater_public_key": PUBLIC_KEY},
    ):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(base | fields, schema)


def _merge_patch(base: dict[str, object], patch: dict[str, object]) -> dict[str, object]:
    merged = dict(base)
    for key, value in patch.items():
        current = merged.get(key)
        if isinstance(value, dict) and isinstance(current, dict):
            merged[key] = _merge_patch(current, value)
        else:
            merged[key] = value
    return merged


def test_project_file_association_defaults_off_and_dev_profile_emits_no_bundle() -> None:
    assert distribution_profile_from_mapping(_valid_profile()).project_file_association is False
    dev = load_distribution_profile()
    assert dev.project_file_association is False
    assert "project_file_association" not in json.loads(
        (ROOT / "config" / "distribution.dev.json").read_text()
    )
    assert "bundle" not in tauri_distribution_overlay(dev)
    off = _valid_profile() | {"project_file_association": False}
    assert "bundle" not in tauri_distribution_overlay(distribution_profile_from_mapping(off))


def test_project_file_association_adds_the_file_association_to_the_overlay() -> None:
    raw = _valid_profile() | {"project_file_association": True}
    overlay = tauri_distribution_overlay(distribution_profile_from_mapping(raw))
    assert set(overlay["bundle"]) == {"fileAssociations"}
    assert overlay["bundle"]["fileAssociations"] == [
        {
            "ext": ["sharecut"],
            "name": "ShareCut project",
            "description": "ShareCut Studio episode",
            "role": "Editor",
            "mimeType": "application/vnd.sharecut.project+json",
            "exportedType": {
                "identifier": "test.example.studio.project",
                "conformsTo": ["public.json"],
            },
        }
    ]


def test_project_file_association_overlay_keeps_the_base_bundle_keys() -> None:
    base = json.loads((ROOT / "gui" / "desktop" / "src-tauri" / "tauri.conf.json").read_text())
    raw = _valid_profile() | {"project_file_association": True}
    merged = _merge_patch(base, tauri_distribution_overlay(distribution_profile_from_mapping(raw)))
    assert merged["bundle"]["macOS"] == base["bundle"]["macOS"]
    assert merged["bundle"]["targets"] == base["bundle"]["targets"]
    assert merged["bundle"]["fileAssociations"][0]["ext"] == ["sharecut"]


def test_release_document_type_asks_macos_to_draw_the_document_icon() -> None:
    raw = _valid_profile() | {"project_file_association": True}
    profile = distribution_profile_from_mapping(raw)
    assert macos_document_types_plist(load_distribution_profile()) is None
    assert macos_document_types_plist(profile) == {
        "CFBundleDocumentTypes": [
            {
                "CFBundleTypeExtensions": ["sharecut"],
                "LSItemContentTypes": ["test.example.studio.project"],
                "CFBundleTypeName": "ShareCut project",
                "CFBundleTypeRole": "Editor",
                "LSHandlerRank": "Default",
                "CFBundleTypeIconSystemGenerated": 1,
            }
        ]
    }
    exported = tauri_distribution_overlay(profile)["bundle"]["fileAssociations"][0]
    assert exported["exportedType"]["identifier"] == "test.example.studio.project"


def test_generator_writes_the_document_type_plist_beside_a_release_overlay(
    tmp_path: Path,
) -> None:
    profile = tmp_path / "distribution.json"
    out = tmp_path / "overlay.json"
    script = ROOT / "scripts" / "generate_distribution_config.py"
    for claims in (False, True):
        profile.write_text(
            json.dumps(_valid_profile() | {"project_file_association": claims}), encoding="utf-8"
        )
        done = subprocess.run(
            [sys.executable, str(script), "--profile", str(profile), "--output", str(out)],
            check=False,
            capture_output=True,
            text=True,
        )
        assert done.returncode == 0, done.stderr
        if not claims:
            assert "bundle" not in json.loads(out.read_text(encoding="utf-8"))
            assert not (tmp_path / "overlay.Info.plist").exists()
    overlay = json.loads(out.read_text(encoding="utf-8"))
    plist = Path(overlay["bundle"]["macOS"]["infoPlist"])
    assert plist.is_absolute() and plist == (tmp_path / "overlay.Info.plist").resolve()
    written = plistlib.loads(plist.read_bytes())
    assert written == macos_document_types_plist(
        distribution_profile_from_mapping(_valid_profile() | {"project_file_association": True})
    )
    base = json.loads((ROOT / "gui" / "desktop" / "src-tauri" / "tauri.conf.json").read_text())
    merged = _merge_patch(base, overlay)
    assert merged["bundle"]["macOS"] == base["bundle"]["macOS"] | {"infoPlist": str(plist)}


@pytest.mark.parametrize("value", ["true", 1, None, "yes"])
def test_project_file_association_must_be_a_boolean(value: object) -> None:
    raw = _valid_profile() | {"project_file_association": value}
    with pytest.raises(DistributionProfileError, match="project_file_association must be"):
        distribution_profile_from_mapping(raw)


def test_schema_accepts_a_boolean_project_file_association_and_rejects_other_types() -> None:
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((ROOT / "contracts" / "distribution-profile.schema.json").read_text())
    jsonschema.validate(_valid_profile() | {"project_file_association": True}, schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(_valid_profile() | {"project_file_association": "true"}, schema)


def test_rust_host_spells_the_project_extension_like_the_python_constant() -> None:
    rust = (ROOT / "gui" / "desktop" / "src-tauri" / "src" / "project_file.rs").read_text()
    match = re.search(r'pub const PROJECT_FILE_EXTENSION: &str = "([^"]+)";', rust)
    assert match is not None
    assert match.group(1) == PROJECT_FILE_EXTENSION
    overlay = tauri_distribution_overlay(
        distribution_profile_from_mapping(_valid_profile() | {"project_file_association": True})
    )
    assert overlay["bundle"]["fileAssociations"][0]["ext"] == [match.group(1)]


def test_rust_host_and_web_app_agree_on_the_open_project_hand_off() -> None:
    rust = (ROOT / "gui" / "desktop" / "src-tauri" / "src" / "project_file.rs").read_text()
    web = (ROOT / "gui" / "web" / "src" / "desktop" / "openProjectFile.ts").read_text()
    pairs = {
        "OPEN_PROJECT_FRAGMENT_KEY": "OPEN_PROJECT_FRAGMENT_KEY",
        "OPEN_PROJECT_EVENT": "OPEN_PROJECT_FILE_EVENT",
        "OPEN_PROJECT_QUEUE": "OPEN_PROJECT_QUEUE_KEY",
    }
    for rust_name, web_name in pairs.items():
        rust_match = re.search(rf'pub const {rust_name}: &str = "([^"]+)";', rust)
        web_match = re.search(rf'export const {web_name} = "([^"]+)";', web)
        assert rust_match is not None, rust_name
        assert web_match is not None, web_name
        assert rust_match.group(1) == web_match.group(1), rust_name


def _lease_point(number: int) -> str:
    return gen.b64(gen.public_point(f"sharecut test profile key {number}"))


def _lease_keys(*kids: str) -> dict[str, str]:
    return {kid: _lease_point(index) for index, kid in enumerate(kids, start=1)}


def _distribution_schema() -> dict[str, object]:
    path = ROOT / "contracts" / "distribution-profile.schema.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("bundle", "keys"),
    [
        ("test.example.studio", None),
        ("test.example.studio", _lease_keys("prod-lease-1", "prod-lease-2")),
        ("test.example.studio.dev", _lease_keys("dev-lease-1", "prod-lease-12")),
    ],
)
def test_entitlement_keys_are_accepted(bundle: str, keys: dict[str, str] | None) -> None:
    jsonschema = pytest.importorskip("jsonschema")
    raw = _valid_profile() | {"bundle_identifier": bundle, "entitlement_keys": keys}

    assert distribution_profile_from_mapping(raw).entitlement_keys == keys
    jsonschema.validate(raw, _distribution_schema())


@pytest.mark.parametrize(
    "keys",
    [
        _lease_keys("dev-lease-1"),
        _lease_keys("prod-lease-1", "dev-lease-1"),
        _lease_keys("test-lease-1"),
        _lease_keys("prod-lease-0"),
        {},
        [],
        {"prod-lease-1": None},
        {"prod-lease-1": _lease_point(1) + "="},
        {"prod-lease-1": _lease_point(1)[:-4]},
        {"prod-lease-1": "A" + _lease_point(1)[1:]},
    ],
    ids=[
        "dev key in production",
        "dev key beside a production key",
        "test kid",
        "kid zero",
        "empty",
        "list",
        "null point",
        "padded",
        "short",
        "not uncompressed",
    ],
)
def test_entitlement_keys_are_refused(keys: object) -> None:
    jsonschema = pytest.importorskip("jsonschema")
    raw = _valid_profile() | {"entitlement_keys": keys}

    with pytest.raises(DistributionProfileError, match="entitlement_keys"):
        distribution_profile_from_mapping(raw)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(raw, _distribution_schema())


def test_the_production_profile_refuses_a_dev_key() -> None:
    path = ROOT / "config" / "distribution.production.json"
    raw = json.loads(path.read_text(encoding="utf-8"))

    with pytest.raises(DistributionProfileError, match="dev key"):
        distribution_profile_from_mapping(raw | {"entitlement_keys": _lease_keys("dev-lease-1")})


_P256_PRIME = 2**256 - 2**224 + 2**192 + 2**96 - 1


def _negated(point: bytes) -> bytes:
    y = int.from_bytes(point[33:])
    return point[:33] + (_P256_PRIME - y).to_bytes(32)


def _unusable_points() -> dict[str, bytes]:
    point = gen.public_point("sharecut test profile key 1")
    signers = [gen.public_point(seed) for seed in (gen.PINNED_SEED, gen.OTHER_SEED)]
    return {
        "off the curve": b"\x04" + b"\x01" * 64,
        "one bit off": point[:-1] + bytes([point[-1] ^ 1]),
        "x not below the prime": b"\x04" + _P256_PRIME.to_bytes(32) + point[33:],
        "first test signer": signers[0],
        "second test signer": signers[1],
        "negated test signer": _negated(signers[0]),
    }


@pytest.mark.parametrize("bundle", ["test.example.studio", "test.example.studio.dev"])
@pytest.mark.parametrize("flaw", sorted(_unusable_points()))
def test_a_point_that_must_not_be_pinned_is_refused(bundle: str, flaw: str) -> None:
    keys = {"prod-lease-1": gen.b64(_unusable_points()[flaw])}
    raw = _valid_profile() | {"bundle_identifier": bundle, "entitlement_keys": keys}

    with pytest.raises(DistributionProfileError, match="entitlement_keys"):
        distribution_profile_from_mapping(raw)
    assert pinned_lease_keys({"PODCAST_DISTRIBUTION_ENTITLEMENT_KEYS": json.dumps(keys)}) == {}


def test_pinned_lease_keys_come_from_the_desktop_host() -> None:
    environ = {"PODCAST_DISTRIBUTION_ENTITLEMENT_KEYS": json.dumps(_lease_keys("prod-lease-1"))}

    assert pinned_lease_keys(environ) == {
        "prod-lease-1": gen.public_point("sharecut test profile key 1")
    }


@pytest.mark.parametrize(
    "value", [None, "", "null", "{", "[]", '{"prod-lease-1": "x"}', "[" * 100_000]
)
def test_no_key_is_pinned_without_a_valid_value(value: str | None) -> None:
    environ = {} if value is None else {"PODCAST_DISTRIBUTION_ENTITLEMENT_KEYS": value}

    assert pinned_lease_keys(environ) == {}
