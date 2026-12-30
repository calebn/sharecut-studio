"""Release-desktop reusable workflow: workflow_call inputs/secrets, no secret log leaks."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from github_yaml import is_pinned_action, load_github_yaml
from script_loader import load_script

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / ".github/workflows/release-desktop-build.yml"
ENTRY = ROOT / ".github/workflows/release-desktop.yml"
DESKTOP_CHECK = ROOT / ".github/workflows/desktop.yml"
load_script("ci_plan", register=True)
native = sys.modules["scripts.ci_native"]

REQUIRED_SECRETS = (
    "SOURCE_REPOSITORY_SSH_KEY",
    "APPLE_SIGNING_IDENTITY",
    "APPLE_TEAM_ID",
    "APPLE_API_KEY",
    "APPLE_API_ISSUER",
    "APPLE_API_KEY_P8",
    "WINDOWS_SIGN_CERT_PFX_B64",
    "WINDOWS_SIGN_CERT_PASSWORD",
)


def test_reusable_workflow_declares_call_inputs_and_secrets() -> None:
    data = load_github_yaml(BUILD)
    assert data["name"] == "release-desktop-build"
    call = data["on"]["workflow_call"]
    inputs = call["inputs"]
    assert inputs["version"]["type"] == "string"
    assert inputs["sign"]["type"] == "boolean"
    assert inputs["sign"]["default"] is False
    assert inputs["sign_updater"]["type"] == "boolean"
    assert inputs["sign_updater"]["default"] is False
    assert inputs["require_windows_signing"]["type"] == "boolean"
    assert inputs["require_windows_signing"]["default"] is True
    assert inputs["distribution_profile_json"]["type"] == "string"
    assert inputs["distribution_profile_json"]["default"] == ""
    assert inputs["extension_artifact_name"] == {
        "description": "Private artifact containing an extension wheel (empty = no extension runtime)",
        "type": "string",
        "required": False,
        "default": "",
    }
    assert inputs["extension_wheel_sha256"] == {
        "description": "SHA-256 of the private extension wheel (required with extension artifact)",
        "type": "string",
        "required": False,
        "default": "",
    }
    assert inputs["extension_from_store"] == {
        "description": inputs["extension_from_store"]["description"],
        "type": "boolean",
        "required": False,
        "default": False,
    }
    assert "extension_object_key" not in inputs
    secrets = call["secrets"]
    assert "EXTENSION_STORE_OBJECT_KEY" in secrets
    for name in REQUIRED_SECRETS:
        assert name in secrets
        assert secrets[name].get("required") is not True
    assert "APPLE_CERTIFICATE" in secrets
    assert "APPLE_CERTIFICATE_PASSWORD" in secrets
    assert not any(name.startswith("PODCAST_OBJECT_STORE_") for name in secrets)
    job = data["jobs"]["bundle"]
    assert job["strategy"]["matrix"] == "${{ fromJSON(needs.verify-source.outputs.bundle_matrix) }}"
    assert "TAURI_SIGNING_PRIVATE_KEY" in secrets
    assert "TAURI_SIGNING_PRIVATE_KEY_PASSWORD" in secrets
    assert job["environment"] == (
        "${{ needs.verify-source.outputs.trusted == 'true' && (inputs.sign || "
        "(inputs.sign_updater && matrix.bundle != 'app' && "
        "needs.verify-source.outputs.updater == 'true')) && "
        "(matrix.bundle != 'appimage' || needs.verify-source.outputs.updater == 'true') && "
        "'desktop-signing' || '' }}"
    )
    assert job["needs"] == ["verify-source", "prepare-extension-runtime"]
    assert "inputs.extension_artifact_name == ''" in job["if"]
    steps = {step.get("name") for step in job["steps"] if "name" in step}
    assert "Resolve signing flags" in steps
    assert "Require signing when requested" in steps
    assert "Configure distribution profile" in steps
    assert "Import Apple signing material" in steps
    assert "Sign Windows launchers" in steps
    assert "Linux Debian package" in steps
    assert "Verify Debian CLI paths" in steps
    assert "Upload Debian package" in steps
    assert "Sign Windows NSIS installer" in steps
    assert "Verify Apple signature" in steps
    assert "Clean up Apple keychain" in steps
    assert "Clean up Windows signing material" in steps
    assert "Signing summary" in steps


def test_desktop_can_dispatch_unsigned_packaged_cli_smoke() -> None:
    workflow = load_github_yaml(DESKTOP_CHECK)
    dispatch = workflow["on"]["workflow_dispatch"] or {}
    assert "packaged-cli" in dispatch.get("inputs", {})
    option = dispatch["inputs"]["packaged-cli"]
    assert option["type"] == "boolean"
    assert option["default"] is False
    smoke = workflow["jobs"]["packaged-cli-smoke"]
    assert smoke["if"] == "${{ github.event_name == 'workflow_dispatch' && inputs.packaged-cli }}"
    assert smoke["uses"] == "./.github/workflows/release-desktop-build.yml"
    assert smoke["permissions"] == {"contents": "read", "actions": "write"}
    assert smoke["with"] == {"platforms": "windows,macos-intel,macos-arm64"}
    assert "secrets" not in smoke


def test_release_smokes_installer_artifacts_outside_the_signing_job() -> None:
    jobs = load_github_yaml(BUILD)["jobs"]
    bundle = jobs["bundle"]
    assert "smoke_packaged_cli.py" not in str(bundle)
    installer = next(step for step in bundle["steps"] if step.get("name") == "Upload installer")

    verify = jobs["verify-source"]["steps"]
    upload = next(
        step for step in verify if step.get("name") == "Upload packaged CLI smoke harness"
    )
    assert upload["if"] == "steps.plan.outputs.smoke_required == 'true'"
    assert is_pinned_action(upload["uses"], "actions/upload-artifact")
    harness_files = [
        "scripts/desktop/smoke_packaged_cli.py",
        "tests/fixtures/aligned_dialogue/episode.sharecut",
    ]
    assert upload["with"]["path"].splitlines() == harness_files
    names = [step.get("name") for step in verify]
    assert names.index("Verify source reachable from protected main") < verify.index(upload)

    job = jobs["smoke-packaged-cli"]
    assert job["needs"] == ["verify-source", "bundle"]
    assert job["if"] == (
        "${{ !cancelled() && needs.verify-source.result == 'success' "
        "&& needs.bundle.result == 'success' && needs.verify-source.outputs.smoke_required == 'true' }}"
    )
    assert job["runs-on"] == "${{ matrix.os }}"
    assert job["permissions"] == {"contents": "read", "actions": "read"}
    assert job["strategy"] == {
        "fail-fast": False,
        "matrix": "${{ fromJSON(needs.verify-source.outputs.smoke_matrix) }}",
    }
    assert {"environment", "secrets", "continue-on-error"}.isdisjoint(job)
    assert "secrets." not in str(job)
    assert "actions/checkout" not in str(job)

    _, harness, package, smoke = job["steps"]
    assert harness["uses"] == package["uses"]
    assert is_pinned_action(harness["uses"], "actions/download-artifact")
    assert harness["with"] == {"name": upload["with"]["name"], "path": "smoke-harness"}
    assert package["with"] == {"name": installer["with"]["name"], "path": "installer"}
    script, fixture = (f"smoke-harness/{file}" for file in harness_files)
    assert smoke["run"] == f'python {script} "$BUNDLE_KIND" installer {fixture}'
    assert smoke["env"] == {"BUNDLE_KIND": "${{ matrix.bundle }}"}
    assert all({"if", "continue-on-error"}.isdisjoint(step) for step in job["steps"])


def run_platform_plan(tmp_path: Path, platforms: str) -> tuple[subprocess.CompletedProcess, dict]:
    steps = load_github_yaml(BUILD)["jobs"]["verify-source"]["steps"]
    plan = next(step for step in steps if step.get("name") == "Plan platform matrix")
    script = tmp_path / "plan.sh"
    script.write_text(plan["run"], encoding="utf-8")
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    env = {**os.environ, "PLATFORMS": platforms, "GITHUB_OUTPUT": str(output)}
    result = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True, check=False
    )
    outputs = {}
    for line in output.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        parsed = json.loads(value)
        outputs[key] = parsed["include"] if isinstance(parsed, dict) else parsed
    return result, outputs


def test_platform_plan_all_builds_every_leg(tmp_path: Path) -> None:
    result, outputs = run_platform_plan(tmp_path, "all")
    assert result.returncode == 0, result.stderr
    bundle = outputs["bundle_matrix"]
    assert [row["name"] for row in bundle] == [
        "linux-appimage",
        "windows-nsis",
        "macos-intel-dmg",
        "macos-arm64-dmg",
    ]
    assert {row["os"] for row in bundle} == {
        "ubuntu-22.04",
        "windows-latest",
        "macos-15-intel",
        "macos-15",
    }
    assert {row["triple"] for row in bundle} == {
        "x86_64-unknown-linux-gnu",
        "x86_64-pc-windows-msvc",
        "x86_64-apple-darwin",
        "aarch64-apple-darwin",
    }
    assert {row["artifact"] for row in bundle} == {
        "sharecut-linux-appimage",
        "sharecut-windows-nsis",
        "sharecut-macos-x64-dmg",
        "sharecut-macos-arm64-dmg",
    }
    assert {row["updater_artifact"] for row in bundle} == {
        "sharecut-linux-appimage-updater",
        "sharecut-windows-nsis-updater",
        "sharecut-macos-x64-updater",
        "sharecut-macos-arm64-updater",
    }
    appimage = "gui/desktop/src-tauri/target/release/bundle/appimage/*.AppImage"
    nsis = "gui/desktop/src-tauri/target/release/bundle/nsis/*-setup.exe"
    dmg = "gui/desktop/src-tauri/target/release/bundle/dmg/*.dmg"
    updater = "gui/desktop/src-tauri/target/release/bundle/updater/*"
    assert {row["name"]: (row["artifact_path"], row["updater_path"]) for row in bundle} == {
        "linux-appimage": (appimage, f"{appimage}\n{appimage}.sig\n"),
        "windows-nsis": (nsis, f"{nsis}\n{nsis}.sig\n"),
        "macos-intel-dmg": (dmg, updater),
        "macos-arm64-dmg": (dmg, updater),
    }
    assert {row["name"]: row["expected_arch"] for row in bundle if "expected_arch" in row} == {
        "macos-intel-dmg": "x86_64",
        "macos-arm64-dmg": "arm64",
    }
    assert [row["name"] for row in outputs["prepare_matrix"]] == [
        "linux",
        "windows",
        "macos-intel",
        "macos-arm64",
    ]
    assert outputs["smoke_required"] is True
    assert outputs["smoke_matrix"] == [
        {key: row[key] for key in ("os", "name", "bundle", "artifact")} for row in bundle[1:]
    ]


def test_platform_plan_empty_means_all(tmp_path: Path) -> None:
    _, everything = run_platform_plan(tmp_path, "all")
    for value in ("", " ", "\t"):
        result, outputs = run_platform_plan(tmp_path, value)
        assert result.returncode == 0, result.stderr
        assert outputs == everything


def test_platform_plan_subset_keeps_canonical_order_and_dedupes(tmp_path: Path) -> None:
    result, outputs = run_platform_plan(tmp_path, " Windows, linux ,windows")
    assert result.returncode == 0, result.stderr
    assert [row["name"] for row in outputs["bundle_matrix"]] == ["linux-appimage", "windows-nsis"]
    assert [row["name"] for row in outputs["prepare_matrix"]] == ["linux", "windows"]


def test_platform_plan_linux_only_omits_packaged_cli_smoke(tmp_path: Path) -> None:
    result, outputs = run_platform_plan(tmp_path, "linux")
    assert result.returncode == 0, result.stderr
    assert outputs["smoke_required"] is False
    assert outputs["smoke_matrix"] == []


def test_platform_plan_prepare_rows_agree_with_bundle_rows(tmp_path: Path) -> None:
    result, outputs = run_platform_plan(tmp_path, "all")
    assert result.returncode == 0, result.stderr
    for prepare, bundle in zip(outputs["prepare_matrix"], outputs["bundle_matrix"], strict=True):
        assert set(prepare) == {"os", "name", "bundle", "triple"}
        assert bundle["name"].startswith(prepare["name"])
        for key in ("os", "bundle", "triple"):
            assert prepare[key] == bundle[key]


def test_platform_plan_rejects_unknown_and_mixed_all(tmp_path: Path) -> None:
    for value in ("bogus", "all,linux", "linux,,bogus", ",", " , "):
        result, outputs = run_platform_plan(tmp_path, value)
        assert result.returncode != 0, value
        assert "::error::platforms must be" in result.stderr
        assert outputs == {}


def test_platform_plan_is_recorded_last_in_verify_source(tmp_path: Path) -> None:
    steps = load_github_yaml(BUILD)["jobs"]["verify-source"]["steps"]
    record = steps[-1]
    assert record["name"] == "Record platform plan"
    assert "uses" not in record
    assert "secrets." not in str(record)
    _, outputs = run_platform_plan(tmp_path, "linux,windows")
    summary = tmp_path / "summary.md"
    env = {
        **os.environ,
        "PLATFORMS": "linux,windows",
        "BUNDLE_MATRIX": json.dumps({"include": outputs["bundle_matrix"]}),
        "SOURCE_SHA": "a" * 40,
        "VERSION": "1.2.3",
        "SIGN": "true",
        "GITHUB_STEP_SUMMARY": str(summary),
    }
    result = subprocess.run(
        ["bash", "-c", record["run"]], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    text = summary.read_text(encoding="utf-8")
    assert "a" * 40 in text
    assert "linux-appimage, windows-nsis" in text
    assert "1.2.3" in text
    assert "macos" not in text
    assert "same source SHA" in text
    assert "does not sign or notarize skipped legs" in text


def test_desktop_workflow_compiles_windows_only_adapters() -> None:
    data = load_github_yaml(DESKTOP_CHECK)
    job = data["jobs"]["desktop-windows-check"]
    assert job["runs-on"] == "windows-latest"
    assert job["needs"] == "changes"
    steps = job["steps"]
    assert not any(
        str(step.get("uses", "")).startswith("actions/download-artifact") for step in steps
    )
    config = json.loads((ROOT / "gui/desktop/src-tauri/tauri.conf.json").read_text())
    assert config["build"]["frontendDist"] == "../splash"
    stage = next(step for step in steps if step.get("name") == "Stage Windows desktop sidecar stub")
    assert stage["run"] == "python scripts/tauri_sidecar_hook.py --dev-stub"
    check = next(step for step in steps if step.get("name") == "Check Windows desktop binary")
    assert check["working-directory"] == "gui/desktop/src-tauri"
    assert check["run"] == "cargo check --bin sharecut --features app"
    launcher = next(step for step in steps if step.get("name") == "Check Windows sidecar launcher")
    assert launcher["shell"] == "bash"
    assert launcher["run"] == (
        'python scripts/build_sidecar.py --check-launcher --out "$RUNNER_TEMP/sidecar-launcher-check"'
    )
    assert "if" not in launcher
    assert not launcher.get("continue-on-error")


def test_desktop_workflow_runs_pinned_media_tests_on_windows_python_floor() -> None:
    job = load_github_yaml(DESKTOP_CHECK)["jobs"]["pinned-media-windows"]
    assert job["runs-on"] == "windows-latest"
    assert job["strategy"]["matrix"]["python-version"] == ["3.11", "3.12"]
    setup = next(
        step
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("actions/setup-python")
    )
    assert setup["with"]["python-version"] == "${{ matrix.python-version }}"
    run = next(step for step in job["steps"] if step.get("name") == "Pinned media tests")
    assert "tests/test_pinned_media.py" in run["run"]


def test_desktop_workflow_runs_project_commit_lock_tests_on_windows() -> None:
    data = load_github_yaml(DESKTOP_CHECK)
    assert data["on"]["pull_request"]["paths"] == list(native.DESKTOP_PR_PATHS)
    assert "push" not in data["on"]

    job = data["jobs"]["project-commit-lock-windows"]
    assert job["runs-on"] == "windows-latest"
    setup = next(
        step
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("actions/setup-python")
    )
    assert setup["with"]["python-version"] == "3.12"
    ffmpeg = next(step for step in job["steps"] if step.get("name") == "Install pinned FFmpeg")
    assert ffmpeg["uses"] == "./.github/actions/setup-ffmpeg"
    assert "if" not in ffmpeg and not ffmpeg.get("continue-on-error")

    lock_step = next(
        step for step in job["steps"] if step.get("name") == "Project commit-lock and history tests"
    )
    assert "tests/test_project_commit_lock.py" in lock_step["run"]
    assert "tests/test_history.py" in lock_step["run"]

    publish_step = next(
        step for step in job["steps"] if step.get("name") == "Review publication tests"
    )
    assert "tests/test_review_versions.py" in publish_step["run"]
    assert " -k " not in publish_step["run"]

    pinned_job = data["jobs"]["pinned-media-windows"]
    install = next(step for step in job["steps"] if step.get("name") == "Install Python deps")
    pinned_install = next(
        step for step in pinned_job["steps"] if step.get("name") == "Install Python deps"
    )
    assert install == pinned_install
    assert install["uses"] == "./.github/actions/install-locked-python"
    assert install["with"] == {"extras": "gui dev"}


def test_extension_wheel_freeze_isolated_from_signing_jobs() -> None:
    data = load_github_yaml(BUILD)
    prepare = data["jobs"]["prepare-extension-runtime"]
    bundle = data["jobs"]["bundle"]

    assert prepare["if"] == "inputs.extension_artifact_name != ''"
    assert prepare["needs"] == "verify-source"
    assert prepare["permissions"] == {}
    assert prepare["environment"] == (
        "${{ needs.verify-source.outputs.trusted == 'true' && inputs.extension_from_store "
        "&& inputs.extension_environment || '' }}"
    )
    prepare_checkout = prepare["steps"][0]
    assert prepare_checkout["with"]["ssh-key"] == "${{ secrets.SOURCE_REPOSITORY_SSH_KEY }}"
    assert prepare_checkout["with"]["persist-credentials"] is False
    fetch = next(
        step
        for step in prepare["steps"]
        if step.get("name") == "Fetch private extension wheel from the object store"
    )
    assert fetch["if"] == "inputs.extension_from_store"
    install = next(
        step for step in prepare["steps"] if step.get("name") == "Install object-store client"
    )
    assert install["if"] == "inputs.extension_from_store"
    assert "secrets." not in str(install)
    assert "--only-group ci-object-store" in install["run"]
    assert "--require-hashes" in install["run"]
    assert prepare["steps"].index(install) < prepare["steps"].index(fetch)
    artifact_download = next(
        step for step in prepare["steps"] if step.get("name") == "Download private extension wheel"
    )
    assert artifact_download["if"] == "${{ !inputs.extension_from_store }}"
    assert all(
        "secrets.EXTENSION_STORE_" in value
        for value in fetch["env"].values()
        if "secrets." in value
    )
    assert "set +x" in fetch["run"]
    assert fetch["env"]["EXTENSION_OBJECT_KEY"] == "${{ secrets.EXTENSION_STORE_OBJECT_KEY }}"
    assert "python3 -I" in fetch["run"]
    assert "python3 - " not in fetch["run"]
    assert "object-store fetch failed" in fetch["run"]
    mask = fetch["run"].index("::add-mask::")
    assert mask < fetch["run"].index("boto3.client")
    assert "posixpath.basename(key)" in fetch["run"][:mask]
    assert "name, version = parts[0], parts[1]" in fetch["run"][:mask]
    assert 'name.replace("_", "-")' in fetch["run"][:mask]
    assert "\n        version,\n" in fetch["run"][:mask]
    assert "inputs.extension_object_key" not in BUILD.read_text(encoding="utf-8")
    assert "secrets." not in str([step for step in prepare["steps"][1:] if step is not fetch])
    assert (
        prepare["strategy"]["matrix"]
        == "${{ fromJSON(needs.verify-source.outputs.prepare_matrix) }}"
    )

    prepare_steps = prepare["steps"]
    prepare_names = [step.get("name") for step in prepare_steps]
    download = next(
        step for step in prepare_steps if step.get("name") == "Download private extension wheel"
    )
    verify = next(
        step
        for step in prepare_steps
        if step.get("name") == "Verify private extension wheel integrity"
    )
    freeze = next(
        step
        for step in prepare_steps
        if step.get("name") == "Freeze extension sidecar without credentials"
    )
    assert download["with"]["name"] == "${{ inputs.extension_artifact_name }}"
    assert verify["env"]["EXPECTED_EXTENSION_WHEEL_SHA256"] == (
        "${{ inputs.extension_wheel_sha256 }}"
    )
    assert "hashlib.sha256" in verify["run"]
    assert "hmac.compare_digest" in verify["run"]
    assert "exactly one top-level wheel" in verify["run"]
    assert ".iterdir()" in verify["run"]
    assert "nested_wheels" in verify["run"]
    assert "--extension-wheels-dir" in freeze["run"]
    assert "--no-deps" in (ROOT / "scripts" / "build_sidecar.py").read_text(encoding="utf-8")
    assert (
        prepare_names.index("Verify private extension wheel integrity")
        < prepare_names.index("Freeze extension sidecar without credentials")
        < prepare_names.index("Upload prepared extension sidecar")
    )
    stage = next(
        step for step in prepare_steps if step.get("name") == "Stage prepared extension sidecar"
    )
    upload = next(
        step for step in prepare_steps if step.get("name") == "Upload prepared extension sidecar"
    )
    assert 'archive_root="$RUNNER_TEMP"' in stage["run"]
    assert 'archive_root="$(cygpath -u "$RUNNER_TEMP")"' in stage["run"]
    assert 'tar -C "$stage" -cf "$archive" .' in stage["run"]
    assert "extension-entry-points.json" in stage["run"]
    assert "distributions(path=[str(site_packages)])" in stage["run"]
    assert "for stem in sharecut-sidecar podcast podcast-mcp" in stage["run"]
    assert 'test -f "$launcher"' in stage["run"]
    assert 'sharecut-sidecar-${{ matrix.triple }}"*' not in stage["run"]
    assert upload["with"]["path"].endswith("prepared-extension-sidecar.tar")

    bundle_names = [step.get("name") for step in bundle["steps"]]
    assert bundle["needs"] == ["verify-source", "prepare-extension-runtime"]
    assert "needs.prepare-extension-runtime.result == 'success'" in bundle["if"]
    assert bundle_names.index("Download prepared extension sidecar") < bundle_names.index(
        "Import Apple signing material"
    )
    restored = next(
        step
        for step in bundle["steps"]
        if step.get("name") == "Download prepared extension sidecar"
    )
    assert restored["with"]["name"] == "prepared-extension-sidecar-${{ matrix.triple }}"
    assert restored["if"] == "inputs.extension_artifact_name != ''"
    assert restored["with"]["path"] == "${{ runner.temp }}/prepared-extension-sidecar"
    extract = next(
        step for step in bundle["steps"] if step.get("name") == "Restore prepared extension sidecar"
    )
    verify_runtime = next(
        step for step in bundle["steps"] if step.get("name") == "Verify prepared extension runtime"
    )
    assert 'archive_root="$RUNNER_TEMP"' in extract["run"]
    assert 'archive_root="$(cygpath -u "$RUNNER_TEMP")"' in extract["run"]
    assert (
        'archive="${archive_root}/prepared-extension-sidecar/prepared-extension-sidecar.tar"'
        in extract["run"]
    )
    assert 'tar -C gui/desktop/binaries -xf "$archive"' in extract["run"]
    assert ".freeze-complete" in verify_runtime["run"]
    assert "extension-entry-points.json" in verify_runtime["run"]
    assert "distributions(path=[str(site_packages)])" in verify_runtime["run"]
    assert 'for stem in ("sharecut-sidecar", "podcast", "podcast-mcp")' in verify_runtime["run"]
    assert 'os.environ["PREPARED_RUNTIME_TRIPLE"]' in verify_runtime["run"]
    assert '.glob(f"sharecut-sidecar-' not in verify_runtime["run"]
    assert "prepared launcher is missing" in verify_runtime["run"]
    assert '"$python" -c' not in verify_runtime["run"]
    assert (
        bundle_names.index("Restore prepared extension sidecar")
        < bundle_names.index("Verify prepared extension runtime")
        < bundle_names.index("Import Apple signing material")
    )
    no_extension_freeze = next(
        step for step in bundle["steps"] if step.get("name") == "Freeze sidecar"
    )
    assert "inputs.extension_artifact_name == ''" in no_extension_freeze["if"]
    resign = next(
        step for step in bundle["steps"] if step.get("name") == "Sign prepared macOS runtime"
    )
    assert "--codesign-only" in resign["run"]
    assert "inputs.extension_artifact_name != ''" in resign["if"]
    assert (
        bundle_names.index("Import Apple signing material")
        < bundle_names.index("Sign prepared macOS runtime")
        < bundle_names.index("Tauri bundle (macOS app)")
    )


def test_extension_preparation_never_caches_the_private_wheel() -> None:
    steps = load_github_yaml(BUILD)["jobs"]["prepare-extension-runtime"]["steps"]
    for step in list(steps):
        if step.get("uses", "").startswith("./"):
            steps += load_github_yaml(ROOT / step["uses"] / "action.yml")["runs"]["steps"]
    uv_steps = [step for step in steps if step.get("uses", "").startswith("astral-sh/setup-uv@")]
    assert uv_steps
    assert all(step["with"]["enable-cache"] is False for step in uv_steps)
    assert not [step for step in steps if step.get("uses", "").startswith("actions/cache")]


def test_workflows_do_not_echo_secret_expressions() -> None:
    for path in (BUILD,):
        text = path.read_text(encoding="utf-8")
        assert re.search(r"echo.*secrets\.", text) is None
        assert "set +x" in text


def test_signing_hooks_fail_closed_and_keep_artifact_names() -> None:
    text = BUILD.read_text(encoding="utf-8")
    job = load_github_yaml(BUILD)["jobs"]["bundle"]
    names = [step.get("name") for step in job["steps"] if "name" in step]
    checkout_at = next(
        i
        for i, step in enumerate(job["steps"])
        if str(step.get("uses", "")).startswith("actions/checkout")
    )
    assert job["needs"] == ["verify-source", "prepare-extension-runtime"]
    assert job["steps"][checkout_at]["with"]["ref"] == (
        "${{ needs.verify-source.outputs.source_sha }}"
    )
    assert job["steps"][checkout_at].get("with", {}).get("persist-credentials") is False
    assert names.index("Install desktop CLI") < names.index("Import Apple signing material")
    assert names.index("Import Apple signing material") < names.index("Freeze sidecar")
    assert names.index("Freeze sidecar") < names.index("Tauri bundle (macOS app)")
    assert names.index("Pack DMG") < names.index("Verify Apple signature")
    assert "find-identity" not in text
    assert '/p "$WINDOWS_SIGN_CERT_PASSWORD"' not in text
    assert "steps.signing.outputs.apple == 'yes'" in text
    assert "steps.signing.outputs.windows == 'yes'" in text
    assert "!cancelled()" in text
    assert "sharecut-linux-appimage" in text
    assert "sharecut-windows-nsis" in text
    assert "sharecut-macos-x64-dmg" in text
    assert [
        step["name"]
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/upload-artifact@")
        and step["with"]["name"] == "${{ matrix.artifact }}"
    ] == ["Upload installer"]
    assert (
        "if: ${{ needs.verify-source.outputs.trusted == 'true' && inputs.sign && "
        "matrix.bundle == 'nsis' && steps.signing.outputs.windows == 'yes' }}" in text
    )
    assert "sign_windows_authenticode.sh" in text
    assert "signed: ${signed}" in text
    assert "signed=attempted" in text
    assert "job.status" in text
    assert "codesign --verify --deep --strict" in text
    assert "security delete-keychain" in text
    assert "APPLE_API_KEY_PATH" in text
    assert "${RUNNER_TEMP}/sharecut-signing.keychain-db" in text
    assert "sharecut-authenticode*.pfx" in text
    assert "sign=true but Apple signing secrets are incomplete" in text
    assert "sign=true but Windows signing secrets are incomplete" in text
    assert "40-character commit SHA" in text
    assert "calebn/sharecut-studio" in text
    assert "matrix.bundle != 'appimage'" in text
    assert "VERSION: ${{ inputs.version }}" in text
    assert "windows payload exe: unsigned" in text
    intel_step = next(s for s in job["steps"] if s.get("name") == "Tauri bundle (macOS app)")
    intel_run = intel_step["run"]
    assert "APPLE_SIGN_ENABLED" in intel_run
    assert 'if [[ "${APPLE_SIGN_ENABLED}" == "yes" ]]; then' in intel_run
    assert '"$PODCAST_DISTRIBUTION_TAURI_CONFIG"' in intel_run
    assert '"$PODCAST_DISTRIBUTION_TAURI_UNSIGNED_CONFIG"' in intel_run
    windows_step = next(s for s in job["steps"] if s.get("name") == "Tauri bundle (Windows NSIS)")
    assert '"$PODCAST_DISTRIBUTION_TAURI_COMPACT_CONFIG"' in windows_step["run"]
    pack_step = next(s for s in job["steps"] if s.get("name") == "Pack DMG")
    assert "bundle/macos/*.app" in pack_step["run"]
    assert "expected exactly one macOS app bundle" in pack_step["run"]
    for step in job["steps"]:
        run = step.get("run") or ""
        assert "${{ inputs.version }}" not in run
        assert "${{ inputs.source_ref }}" not in run
        assert "${{ inputs.source_repository }}" not in run
        assert "${{ inputs.distribution_profile_json }}" not in run


def test_prepared_runtime_tar_round_trip_preserves_markers_modes_and_symlinks(
    tmp_path: Path,
) -> None:
    stage = tmp_path / "stage"
    runtime = stage / "sharecut-runtime"
    interpreter = runtime / "venv" / "bin" / "python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("#!/bin/sh\n", encoding="utf-8")
    interpreter.chmod(interpreter.stat().st_mode | stat.S_IXUSR)
    (runtime / ".freeze-complete").write_text("ok\n", encoding="utf-8")
    (runtime / ".python-home").write_text("python/cpython-test\n", encoding="utf-8")
    (runtime / "python-link").symlink_to("venv/bin/python")
    archive = tmp_path / "prepared-extension-sidecar.tar"
    restored = tmp_path / "restored"
    restored.mkdir()

    subprocess.run(["tar", "-C", stage, "-cf", archive, "."], check=True)
    subprocess.run(["tar", "-C", restored, "-xf", archive], check=True)

    restored_runtime = restored / "sharecut-runtime"
    assert (restored_runtime / ".freeze-complete").read_text() == "ok\n"
    assert (restored_runtime / ".python-home").is_file()
    assert os.access(restored_runtime / "venv" / "bin" / "python", os.X_OK)
    assert (restored_runtime / "python-link").is_symlink()


def test_signing_secrets_are_only_injected_for_trusted_signed_builds() -> None:
    job = load_github_yaml(BUILD)["jobs"]["bundle"]
    signing_secret_names = {
        "APPLE_SIGNING_IDENTITY",
        "APPLE_CERTIFICATE",
        "APPLE_CERTIFICATE_PASSWORD",
        "APPLE_TEAM_ID",
        "APPLE_API_KEY",
        "APPLE_API_ISSUER",
        "APPLE_API_KEY_P8",
        "WINDOWS_SIGN_CERT_PFX_B64",
        "WINDOWS_SIGN_CERT_PASSWORD",
    }
    trusted_and_signed = "needs.verify-source.outputs.trusted == 'true' && inputs.sign"

    secret_steps = []
    for step in job["steps"]:
        signing_env = set(step.get("env", {})) & signing_secret_names
        if not signing_env:
            continue
        secret_steps.append(step["name"])
        assert trusted_and_signed in step.get("if", "")
        for name in signing_env:
            assert step["env"][name] == f"${{{{ secrets.{name} }}}}"

    assert secret_steps == [
        "Resolve signing flags",
        "Import Apple signing material",
        "Sign Windows launchers",
        "Sign Windows NSIS installer",
    ]


def test_source_trust_is_verified_before_any_repo_code_or_secrets() -> None:
    data = load_github_yaml(BUILD)
    verify = data["jobs"]["verify-source"]
    assert verify["permissions"] == {"contents": "read"}
    assert verify["outputs"] == {
        "source_repository": "${{ steps.source.outputs.repository }}",
        "source_sha": "${{ steps.verify.outputs.source_sha }}",
        "trusted": "${{ steps.verify.outputs.trusted }}",
        "updater": "${{ steps.updater.outputs.updater }}",
        "prepare_matrix": "${{ steps.plan.outputs.prepare_matrix }}",
        "bundle_matrix": "${{ steps.plan.outputs.bundle_matrix }}",
        "smoke_matrix": "${{ steps.plan.outputs.smoke_matrix }}",
        "smoke_required": "${{ steps.plan.outputs.smoke_required }}",
    }

    steps = verify["steps"]
    names = [step.get("name") for step in steps]
    plan_at = names.index("Plan platform matrix")
    assert plan_at < names.index("Checkout candidate source")
    assert "uses" not in steps[plan_at]
    assert "secrets." not in str(steps[plan_at])
    coordinates_at = names.index("Validate source coordinates")
    checkout_at = names.index("Checkout candidate source")
    trust_at = names.index("Verify source reachable from protected main")
    assert coordinates_at < checkout_at < trust_at
    checkout = steps[checkout_at]
    assert is_pinned_action(checkout["uses"], "actions/checkout")
    assert checkout["with"]["fetch-depth"] == 0
    assert checkout["with"]["persist-credentials"] is False
    assert checkout["with"]["ssh-key"] == "${{ secrets.SOURCE_REPOSITORY_SSH_KEY }}"

    trust = steps[trust_at]
    trust_run = trust["run"]
    assert "git show-ref --verify --quiet refs/remotes/origin/main" in trust_run
    assert "git fetch" not in trust_run
    assert 'git merge-base --is-ancestor "$candidate" origin/main' in trust_run
    assert "trusted=false" in trust_run
    assert "printf 'trusted=%s\\n' \"$trusted\"" in trust_run
    assert "scripts/" not in trust_run
    assert "npm " not in trust_run
    assert "uv " not in trust_run
    assert "secrets." not in str(steps[checkout_at + 1 :])

    bundle = data["jobs"]["bundle"]
    assert bundle["needs"] == ["verify-source", "prepare-extension-runtime"]
    assert "needs.verify-source.outputs.trusted == 'true'" in bundle["environment"]
    signing_guard = bundle["steps"][0]
    assert signing_guard["name"] == "Require trusted source for signing"
    assert signing_guard["if"] == (
        "${{ (inputs.sign || inputs.sign_updater) && needs.verify-source.outputs.trusted != 'true' }}"
    )
    assert "source commit reachable from protected main" in signing_guard["run"]
    bundle_checkout = bundle["steps"][1]
    assert is_pinned_action(bundle_checkout["uses"], "actions/checkout")
    assert bundle_checkout["with"]["ref"] == ("${{ needs.verify-source.outputs.source_sha }}")
    assert bundle_checkout["with"]["repository"] == (
        "${{ needs.verify-source.outputs.source_repository }}"
    )
    assert bundle_checkout["with"]["ssh-key"] == "${{ secrets.SOURCE_REPOSITORY_SSH_KEY }}"

    assert "upload-cdn" not in data["jobs"]


def test_distribution_profile_input_is_validated_before_build() -> None:
    job = load_github_yaml(BUILD)["jobs"]["bundle"]
    configure = next(
        step for step in job["steps"] if step.get("name") == "Configure distribution profile"
    )
    assert configure["env"]["DISTRIBUTION_PROFILE_JSON"] == (
        "${{ inputs.distribution_profile_json }}"
    )
    run = configure["run"]
    assert "set +x" in run
    assert "generate_distribution_config.py" in run
    assert "--check-only" not in run
    assert '--output "$overlay"' in run
    assert '--output "$compact_overlay"' in run
    assert "--compact-product-name" in run
    assert '["signingIdentity"] = None' in run
    assert "PODCAST_DISTRIBUTION_PROFILE=" in run
    assert "PODCAST_DISTRIBUTION_TAURI_CONFIG=" in run
    assert "PODCAST_DISTRIBUTION_TAURI_COMPACT_CONFIG=" in run
    assert "PODCAST_DISTRIBUTION_TAURI_UNSIGNED_CONFIG=" in run


def test_windows_authenticode_script_signs_by_thumbprint() -> None:
    script = ROOT / "scripts/desktop/sign_windows_authenticode.sh"
    text = script.read_text(encoding="utf-8")
    assert script.stat().st_mode & 0o111
    assert "Import-PfxCertificate" in text
    assert "/fd sha256" in text
    assert "/tr http://timestamp.digicert.com" in text
    assert "/td sha256" in text
    assert "/sha1" in text
    assert "verify /pa" in text
    assert '/p "$WINDOWS_SIGN_CERT_PASSWORD"' not in text
    assert "Remove-Item" in text
    assert "--verify" in text
    assert "on_exit remove_imported_cert" in text
    assert (
        "on_exit remove_imported_cert"
        in text.split("printf '%s' \"$WINDOWS_SIGN_CERT_PFX_B64\"")[0]
    )


def test_public_reusable_workflow_has_no_hosted_release_operations() -> None:
    text = BUILD.read_text(encoding="utf-8")
    data = load_github_yaml(BUILD)
    assert set(data["jobs"]) == {
        "verify-source",
        "prepare-extension-runtime",
        "bundle",
        "smoke-packaged-cli",
    }
    assert "PODCAST_OBJECT_STORE_" not in text
    assert "upload_release" not in text
    assert "deploy/download" not in text
    assert "peter-evans/create-pull-request" not in text
    assert "contents: write" not in text
    assert "pull-requests: write" not in text


def test_windows_registry_media_fixtures_use_pinned_pair():
    job = load_github_yaml(ROOT / ".github/workflows/registry-backup-windows.yml")["jobs"][
        "native-registry-backup"
    ]
    steps = job["steps"]
    build = next(step for step in steps if step.get("name") == "Install pinned FFmpeg")
    tests = next(
        step
        for step in steps
        if step.get("name") == "Native handles, private DACLs, second-account denial, and lifecycle"
    )
    assert build["uses"] == "./.github/actions/setup-ffmpeg"
    assert "if" not in build and not build.get("continue-on-error")
    assert steps.index(build) < steps.index(tests)


def test_release_bundle_predicate_rejects_untrusted_checkout_and_failed_extension():
    expression = load_github_yaml(BUILD)["jobs"]["bundle"]["if"]
    expression = expression.removeprefix("${{ ").removesuffix(" }}")
    cases = [
        ("success", "", "skipped", True),
        ("success", "extension", "success", True),
        ("failure", "", "skipped", False),
        ("skipped", "", "skipped", False),
        ("failure", "extension", "success", False),
        ("success", "extension", "failure", False),
    ]
    for trust, extension, preparation, expected in cases:
        concrete = expression.replace("cancelled()", "false")
        concrete = concrete.replace("needs.verify-source.result", repr(trust))
        concrete = concrete.replace("inputs.extension_artifact_name", repr(extension))
        concrete = concrete.replace("needs.prepare-extension-runtime.result", repr(preparation))
        result = subprocess.run(
            ["node", "-e", f"console.log({concrete})"], capture_output=True, text=True, check=True
        )
        assert result.stdout.strip() == str(expected).lower()


def test_updater_signing_key_reaches_only_the_dedicated_sign_step() -> None:
    data = load_github_yaml(BUILD)
    job = data["jobs"]["bundle"]
    holders = [
        step.get("name")
        for step in job["steps"]
        if "TAURI_SIGNING" in str(step.get("env", {})) or "TAURI_SIGNING" in str(step.get("run"))
    ]
    assert holders == ["Require the updater key before building", "Sign updater bundle"]
    require = next(
        s for s in job["steps"] if s.get("name") == "Require the updater key before building"
    )
    assert "secrets.TAURI_SIGNING_PRIVATE_KEY !=" in require["env"]["HAS_UPDATER_KEY"]
    assert "TAURI_SIGNING_PRIVATE_KEY" not in require["env"]
    assert require["if"] == "${{ env.PODCAST_UPDATER_ARTIFACTS == 'yes' }}"
    sign = next(s for s in job["steps"] if s.get("name") == "Sign updater bundle")
    assert sign["if"] == "${{ env.PODCAST_UPDATER_ARTIFACTS == 'yes' }}"
    assert "set +x" in sign["run"]
    assert "sign_updater_artifacts.sh" in sign["run"]
    for other in data["jobs"]["prepare-extension-runtime"]["steps"]:
        assert "TAURI_SIGNING" not in str(other)
    text = BUILD.read_text(encoding="utf-8")
    assert "createUpdaterArtifacts" not in text
    assert "--no-updater-artifacts" not in text


def test_unsigned_builds_skip_updater_artifacts_and_say_so() -> None:
    text = BUILD.read_text(encoding="utf-8")
    assert (
        "UPDATER_SIGNING: ${{ needs.verify-source.outputs.trusted == 'true' "
        "&& (inputs.sign || (inputs.sign_updater && matrix.bundle != 'app')) }}"
    ) in text
    assert "this build is not updatable from the feed" in text
    job = load_github_yaml(BUILD)["jobs"]["bundle"]
    upload = next(s for s in job["steps"] if s.get("name") == "Upload updater artifacts")
    assert upload["if"] == "${{ env.PODCAST_UPDATER_ARTIFACTS == 'yes' }}"
    assert upload["with"]["name"] == "${{ matrix.updater_artifact }}"
    installer = next(s for s in job["steps"] if s.get("name") == "Upload installer")
    assert installer["with"]["name"] == "${{ matrix.artifact }}"


def test_updater_signing_follows_every_final_bundle_step() -> None:
    job = load_github_yaml(BUILD)["jobs"]["bundle"]
    names = [step.get("name") for step in job["steps"]]
    sign_at = names.index("Sign updater bundle")
    for earlier in (
        "Tauri bundle (macOS app)",
        "Pack DMG",
        "Sign Windows NSIS installer",
        "Linux AppImage",
    ):
        assert names.index(earlier) < sign_at, earlier
    assert sign_at < names.index("Clean up Apple keychain")
    assert sign_at < names.index("Upload updater artifacts")
    assert "Re-sign Windows updater signature" not in names
    assert "Stage macOS updater bundle" not in names


def _run_blocks() -> list[tuple[str, str]]:
    data = load_github_yaml(BUILD)
    blocks = []
    for job_name, job in data["jobs"].items():
        for step in job["steps"]:
            if step.get("run"):
                blocks.append((f"{job_name}/{step.get('name')}", step["run"]))
    return blocks


def test_every_run_block_parses_under_the_system_bash() -> None:
    """macOS runners ship bash 3.2; /bin/bash on macOS is the same parser."""
    assert Path("/bin/bash").exists()
    for label, block in _run_blocks():
        script = re.sub(r"\$\{\{.*?\}\}", "EXPR", block, flags=re.S)
        done = subprocess.run(
            ["/bin/bash", "-n"], input=script, text=True, capture_output=True, check=False
        )
        assert done.returncode == 0, f"{label}: {done.stderr}"


def test_workflow_shell_has_no_unguarded_empty_array_expansion() -> None:
    """bash 3.2 with `set -u` aborts on "${empty[@]}"; guard it or avoid arrays."""
    for label, block in _run_blocks():
        arrays = set(re.findall(r"^\s*(\w+)=\(\s*\)", block, flags=re.M))
        for name in arrays:
            bad = re.search(rf'(?<!\+)"\$\{{{name}\[@\]\}}"', block)
            assert bad is None or f"${{{name}[@]+" in block, f"{label}: {name}"


def test_scripts_parse_under_the_system_bash() -> None:
    for name in (
        "sign_updater_bundle.sh",
        "stage_updater_bundle.sh",
        "sign_updater_artifacts.sh",
        "build_desktop.sh",
        "build_linux_appimage.sh",
    ):
        done = subprocess.run(
            ["/bin/bash", "-n", str(ROOT / "scripts" / "desktop" / name)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, f"{name}: {done.stderr}"


def test_sign_updater_signs_only_windows_and_linux_and_needs_no_platform_secrets() -> None:
    job = load_github_yaml(BUILD)["jobs"]["bundle"]
    environment = job["environment"]
    assert "inputs.sign_updater && matrix.bundle != 'app'" in environment
    assert "needs.verify-source.outputs.trusted == 'true'" in environment
    untrusted = next(
        s for s in job["steps"] if s.get("name") == "Require trusted source for signing"
    )
    assert "inputs.sign_updater" in untrusted["if"]
    resolve = next(s for s in job["steps"] if s.get("name") == "Resolve signing flags")
    assert resolve["if"] == "${{ needs.verify-source.outputs.trusted == 'true' && inputs.sign }}"
    require = next(s for s in job["steps"] if s.get("name") == "Require signing when requested")
    assert 'if [[ "${{ inputs.sign }}" != "true" ]]; then' in require["run"]


def test_windows_job_checks_isolated_export_refusal():
    job = load_github_yaml(DESKTOP_CHECK)["jobs"]["project-commit-lock-windows"]
    steps = [
        step for step in job["steps"] if step.get("name") == "Isolated export platform refusal"
    ]
    assert len(steps) == 1
    command = steps[0]["run"]
    assert "tests/test_export_variant_integrity.py -k platform_refusal" in command
    assert '--basetemp "${{ env.SHARECUT_PROOF_ROOT }}/variant-pytest"' in command
    assert job["runs-on"] == "windows-latest"


def test_release_workflow_delegates_tauri_bundles_to_build_desktop_script() -> None:
    text = BUILD.read_text(encoding="utf-8")
    assert "npm run tauri -- build" not in text

    steps = load_github_yaml(BUILD)["jobs"]["bundle"]["steps"]
    expected = {
        "Tauri bundle (Windows NSIS)": ("nsis", False),
        "Tauri bundle (macOS app)": ("app", True),
        "Linux Debian package": ("deb", False),
    }
    for name, (bundle_kind, skip_dmg) in expected.items():
        step = next(s for s in steps if s.get("name") == name)
        assert "./scripts/desktop/build_desktop.sh" in step["run"]
        env = step.get("env", {})
        assert env["SHARECUT_SKIP_DISTRIBUTION_CONFIG"] == "1"
        assert env["SHARECUT_SKIP_WEB_BUILD"] == "1"
        assert env["SHARECUT_SKIP_SIDECAR"] == "1"
        assert env["SHARECUT_SKIP_DESKTOP_INSTALL"] == "1"
        assert env["SHARECUT_SKIP_UPDATER_ARTIFACTS"] == "1"
        assert env["SHARECUT_TAURI_BUNDLES"] == bundle_kind
        if skip_dmg:
            assert env["SHARECUT_SKIP_DMG"] == "1"
        else:
            assert "SHARECUT_SKIP_DMG" not in env


def test_every_bundle_leg_runs_the_ensure_hook_with_the_leg_profile(tmp_path: Path) -> None:
    """The launchers that ship are the ones `tauri build` recompiles on each leg."""
    steps = load_github_yaml(BUILD)["jobs"]["bundle"]["steps"]
    names = [step.get("name") for step in steps]
    bundles = [
        step
        for step in steps
        if re.search(r"build_(desktop|linux_appimage)\.sh", step.get("run", ""))
    ]
    assert {step["name"] for step in bundles} == {
        "Tauri bundle (Windows NSIS)",
        "Tauri bundle (macOS app)",
        "Linux AppImage",
        "Linux Debian package",
    }
    configure = names.index("Configure distribution profile")
    assert "PODCAST_DISTRIBUTION_PROFILE=%s" in steps[configure]["run"]
    assert '>> "$GITHUB_ENV"' in steps[configure]["run"]
    for step in bundles:
        assert steps.index(step) > configure
        assert "PODCAST_DISTRIBUTION_PROFILE" not in step.get("env", {})
        assert "PODCAST_DISTRIBUTION_PROFILE" not in step["run"]

    desktop = ROOT / "gui/desktop/src-tauri"
    for name in ("build_desktop.sh", "build_linux_appimage.sh"):
        script = (ROOT / "scripts/desktop" / name).read_text(encoding="utf-8")
        assert "npm run tauri -- build" in script
        assert "beforeBuildCommand" not in script
    assert "beforeBuildCommand" not in BUILD.read_text(encoding="utf-8")
    for name in ("tauri.linux.conf.json", "tauri.macos.conf.json", "tauri.windows.conf.json"):
        assert not (desktop / name).exists()
    generate = load_script("generate_distribution_config")
    for flags in ([], ["--compact-product-name"]):
        overlay = tmp_path / "overlay.json"
        assert generate.main(["--output", str(overlay), *flags]) == 0
        assert "build" not in json.loads(overlay.read_text(encoding="utf-8"))

    config = json.loads((desktop / "tauri.conf.json").read_text(encoding="utf-8"))
    interpreter, hook, *args = config["build"]["beforeBuildCommand"].split()
    assert interpreter == "python3"
    cwd = tmp_path / "gui/desktop"
    cwd.mkdir(parents=True)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/build_sidecar.py").write_text(
        "import os, sys\nprint(sys.argv[1:], os.environ['PODCAST_DISTRIBUTION_PROFILE'])\n",
        encoding="utf-8",
    )
    ran = subprocess.run(
        [sys.executable, str((ROOT / "gui/desktop" / hook).resolve()), *args],
        cwd=cwd,
        env={**os.environ, "PODCAST_DISTRIBUTION_PROFILE": "leg-profile.json"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert ran.stdout.strip() == "['--ensure'] leg-profile.json"


def _write_stub(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _setup_build_desktop_stubs(tmp_path: Path, *, uname_os: str = "Linux") -> tuple[Path, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    log_path = tmp_path / "calls.jsonl"
    _write_stub(
        bin_dir / "python3",
        f"#!{sys.executable}\n"
        "import json, os, subprocess, sys\n"
        "with open(os.environ['STUB_LOG'], 'a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps({'tool': 'python3', 'cwd': os.getcwd(), 'args': sys.argv[1:], "
        "'signing_key': os.environ.get('TAURI_SIGNING_PRIVATE_KEY')}) + '\\n')\n"
        "if len(sys.argv) >= 3 and sys.argv[1] == '-c':\n"
        "    raise SystemExit(subprocess.call([sys.executable, *sys.argv[1:]]))\n",
    )
    _write_stub(
        bin_dir / "npm",
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "with open(os.environ['STUB_LOG'], 'a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps({'tool': 'npm', 'cwd': os.getcwd(), 'args': sys.argv[1:], "
        "'signing_key': os.environ.get('TAURI_SIGNING_PRIVATE_KEY')}) + '\\n')\n",
    )
    _write_stub(bin_dir / "cargo", "#!/usr/bin/env bash\nexit 0\n")
    _write_stub(bin_dir / "uname", f"#!/usr/bin/env bash\necho {uname_os}\n")
    return bin_dir, log_path


@pytest.mark.parametrize("bundle", ["nsis", "app", "deb"])
def test_build_desktop_ci_bundle_mode_skips_prep_and_passes_bundles_and_config(
    tmp_path: Path, bundle: str
) -> None:
    uname_os = "Darwin" if bundle == "app" else "Linux"
    bin_dir, log_path = _setup_build_desktop_stubs(tmp_path, uname_os=uname_os)
    overlay = tmp_path / "tauri-distribution.json"
    overlay.write_text("{}\n", encoding="utf-8")

    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("SHARECUT_")
        and not key.startswith("PODCAST_DISTRIBUTION_")
        and not key.startswith("TAURI_SIGNING_")
    } | {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "STUB_LOG": str(log_path),
        "PODCAST_DISTRIBUTION_TAURI_CONFIG": str(overlay),
        "TAURI_SIGNING_PRIVATE_KEY": "do-not-leak",
        "SHARECUT_SKIP_DISTRIBUTION_CONFIG": "1",
        "SHARECUT_SKIP_WEB_BUILD": "1",
        "SHARECUT_SKIP_SIDECAR": "1",
        "SHARECUT_SKIP_DESKTOP_INSTALL": "1",
        "SHARECUT_SKIP_UPDATER_ARTIFACTS": "1",
        "SHARECUT_TAURI_BUNDLES": bundle,
    }
    if bundle == "app":
        env["SHARECUT_SKIP_DMG"] = "1"

    done = subprocess.run(
        ["/bin/bash", str(ROOT / "scripts/desktop/build_desktop.sh")],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    calls = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert calls == [
        {
            "tool": "npm",
            "cwd": str((ROOT / "gui/desktop").resolve()),
            "args": ["run", "tauri", "--", "build", "--bundles", bundle, "--config", str(overlay)],
            "signing_key": None,
        }
    ]


@pytest.mark.parametrize("overlay_value", [None, "", "missing-overlay.json"])
def test_build_desktop_skip_distribution_config_fails_closed_when_config_missing(
    tmp_path: Path, overlay_value: str | None
) -> None:
    bin_dir, log_path = _setup_build_desktop_stubs(tmp_path)
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("SHARECUT_") and not key.startswith("PODCAST_DISTRIBUTION_")
    } | {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "STUB_LOG": str(log_path),
        "SHARECUT_SKIP_DISTRIBUTION_CONFIG": "1",
        "SHARECUT_SKIP_UPDATER_ARTIFACTS": "1",
    }
    if overlay_value is not None:
        env["PODCAST_DISTRIBUTION_TAURI_CONFIG"] = (
            str(tmp_path / overlay_value) if overlay_value else ""
        )

    done = subprocess.run(
        ["/bin/bash", str(ROOT / "scripts/desktop/build_desktop.sh")],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode != 0
    assert "PODCAST_DISTRIBUTION_TAURI_CONFIG" in done.stderr
    assert not log_path.exists()


def test_build_desktop_default_local_mode_runs_all_steps_and_updater_guard(tmp_path: Path) -> None:
    bin_dir, log_path = _setup_build_desktop_stubs(tmp_path, uname_os="Linux")
    base_env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("SHARECUT_")
        and not key.startswith("PODCAST_DISTRIBUTION_")
        and not key.startswith("TAURI_SIGNING_")
    } | {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "STUB_LOG": str(log_path),
    }

    # 1. Default local mode (dev profile without updater): runs config, web build, sidecar, desktop install, tauri build.
    done = subprocess.run(
        ["/bin/bash", str(ROOT / "scripts/desktop/build_desktop.sh")],
        cwd=ROOT,
        env=base_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    calls = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    python_calls = [c for c in calls if c["tool"] == "python3"]
    npm_calls = [c for c in calls if c["tool"] == "npm"]

    assert any("generate_distribution_config.py" in " ".join(c["args"]) for c in python_calls)
    assert any("build_sidecar.py" in " ".join(c["args"]) for c in python_calls)
    assert any(
        c["cwd"] == str((ROOT / "gui/web").resolve()) and c["args"] == ["run", "build"]
        for c in npm_calls
    )
    assert any(
        c["cwd"] == str((ROOT / "gui/desktop").resolve()) and c["args"] in (["ci"], ["install"])
        for c in npm_calls
    )
    overlay = str((ROOT / "gui/desktop/src-tauri/target/distribution/tauri.conf.json").resolve())
    assert any(
        c["cwd"] == str((ROOT / "gui/desktop").resolve())
        and c["args"] == ["run", "tauri", "--", "build", "--config", overlay]
        for c in npm_calls
    )

    # 2. Updater signing guard fails closed when profile has updater_public_key and key is absent.
    log_path.unlink()
    updater_profile = tmp_path / "updater-profile.json"
    updater_profile.write_text('{"updater_public_key": "dW50cnVzdGVk"}\n', encoding="utf-8")
    guarded = subprocess.run(
        ["/bin/bash", str(ROOT / "scripts/desktop/build_desktop.sh")],
        cwd=ROOT,
        env=base_env | {"PODCAST_DISTRIBUTION_PROFILE": str(updater_profile)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert guarded.returncode != 0
    assert "TAURI_SIGNING_PRIVATE_KEY" in guarded.stderr
    guard_calls = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert not any(c["tool"] == "npm" for c in guard_calls)


def test_public_release_entry_builds_only_from_main_dispatch() -> None:
    text = ENTRY.read_text(encoding="utf-8")
    data = load_github_yaml(ENTRY)
    assert list(data["on"]) == ["workflow_dispatch"]
    assert set(data["jobs"]) == {"guard", "build", "cleanup-artifacts"}
    assert "refs/heads/main" in str(data["jobs"]["guard"]["steps"][0]["run"])
    build = data["jobs"]["build"]
    assert build["needs"] == "guard"
    assert build["uses"] == "./.github/workflows/release-desktop-build.yml"
    assert build["permissions"] == {"contents": "read", "actions": "write"}
    assert build["with"]["source_repository"] == "calebn/sharecut-studio"
    assert build["with"]["source_ref"] == "${{ github.sha }}"
    assert build["with"]["extension_environment"] == "desktop-extension"
    assert build["with"]["extension_from_store"] is True
    assert "extension_object_key" not in data["on"]["workflow_dispatch"]["inputs"]
    assert "extension_object_key" not in build["with"]
    assert "environment" not in build
    assert "secrets: inherit" not in text
    assert "upload_release" not in text
    assert "upload-artifact" not in text
    declared = set(load_github_yaml(BUILD)["on"]["workflow_call"]["secrets"])
    forwarded = set(build["secrets"])
    assert forwarded <= declared
    assert {name for name in declared if name.startswith("EXTENSION_STORE_")} <= forwarded


def test_fetch_step_masks_wheel_name_and_version_before_any_other_output(tmp_path: Path) -> None:
    data = load_github_yaml(BUILD)
    fetch = next(
        step
        for step in data["jobs"]["prepare-extension-runtime"]["steps"]
        if step.get("name") == "Fetch private extension wheel from the object store"
    )
    snippets = re.findall(r"python3 -I - <<'PY'\n(.*?)\n\s*PY\n", fetch["run"], re.S)
    mask_snippet = textwrap.dedent(snippets[0])
    fetch_snippet = textwrap.dedent(snippets[1])
    stub = tmp_path / "stub"
    stub.mkdir()
    (stub / "boto3.py").write_text(
        "def client(*args, **kwargs):\n    raise RuntimeError('no network')\n",
        encoding="utf-8",
    )
    env = {
        "PATH": os.environ["PATH"],
        "EXTENSION_OBJECT_KEY": "private/dir/Acme.Private-1.2.3-py3-none-any.whl",
        "EXTENSION_STORE_ENDPOINT_URL": "https://store.invalid",
        "EXTENSION_STORE_BUCKET": "bucket",
        "EXTENSION_WHEELS_DIR": str(tmp_path / "wheels"),
    }
    masked = subprocess.run(
        [sys.executable, "-I", "-c", mask_snippet],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    lines = masked.stdout.splitlines()
    assert all(line.startswith("::add-mask::") for line in lines)
    values = {line.removeprefix("::add-mask::") for line in lines}
    assert {
        "private/dir/Acme.Private-1.2.3-py3-none-any.whl",
        "Acme.Private-1.2.3-py3-none-any.whl",
        "Acme.Private",
        "Acme-Private",
        "Acme_Private",
        "acme-private",
        "acme_private",
        "acme.private",
        "1.2.3",
    } <= values
    assert masked.stderr == ""
    assert not any("store.invalid" in value or value == "bucket" for value in values)

    plain = subprocess.run(
        [sys.executable, "-I", "-c", mask_snippet],
        env={**env, "EXTENSION_OBJECT_KEY": "acme_private-1.2.3-py3-none-any.whl"},
        capture_output=True,
        text=True,
        check=True,
    )
    plain_values = {line.removeprefix("::add-mask::") for line in plain.stdout.splitlines()}
    assert {"acme_private", "acme-private", "1.2.3"} <= plain_values

    # The fetch snippet still fails with the generic message and prints no key or name.
    failed = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "exec(compile(sys.argv[2], 'fetch', 'exec'))",
            str(stub),
            fetch_snippet,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert failed.returncode != 0
    assert "object-store fetch failed" in failed.stderr
    assert "acme" not in (failed.stdout + failed.stderr).lower()
    assert "1.2.3" not in failed.stdout + failed.stderr


def _uploads(path: Path) -> dict[str, object]:
    return {
        step["with"]["name"]: step["with"].get("retention-days")
        for job in load_github_yaml(path)["jobs"].values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("actions/upload-artifact@")
    }


def test_desktop_build_artifacts_expire_after_one_day() -> None:
    uploads = _uploads(BUILD)
    assert len(uploads) == 5
    assert {str(days) for days in uploads.values()} == {"1"}


def test_other_build_artifacts_have_short_retention() -> None:
    assert {name: str(days) for name, days in _uploads(DESKTOP_CHECK).items()} == {
        "gui-web-dist": "1",
        "ffmpeg-native-${{ matrix.os }}": "1",
    }
    wheel = _uploads(ROOT / ".github/workflows/release-wheel.yml")
    assert str(wheel["podcast-mcp-wheel"]) == "7"


def test_release_cleanup_job_always_runs_with_only_artifact_write() -> None:
    job = load_github_yaml(ENTRY)["jobs"]["cleanup-artifacts"]
    assert job["needs"] == ["guard", "build"]
    assert job["if"] == "always()"
    assert job["permissions"] == {"actions": "write"}
    assert "environment" not in job
    assert "secrets." not in str(job)
    (step,) = job["steps"]
    assert "uses" not in step
    assert "${{" not in step["run"]
    assert step["env"] == {
        "GH_TOKEN": "${{ github.token }}",
        "BUILD_RESULT": "${{ needs.build.result }}",
        "SIGN": "${{ inputs.sign }}",
        "SIGN_UPDATER": "${{ inputs.sign_updater }}",
    }


INTERMEDIATE_ARTIFACTS = [
    "packaged-cli-smoke-harness",
    "prepared-extension-sidecar-x86_64-unknown-linux-gnu",
]
INSTALLER_ARTIFACTS = [
    "sharecut-linux-appimage",
    "sharecut-linux-appimage-updater",
    "sharecut-linux-deb",
    "sharecut-windows-nsis",
]


def _run_cleanup(
    tmp_path: Path, result: str, sign: str, sign_updater: str, *, fail_delete: str = ""
) -> tuple[subprocess.CompletedProcess, list[str]]:
    names = INTERMEDIATE_ARTIFACTS + INSTALLER_ARTIFACTS
    for number, page in enumerate((names[:3], names[3:])):
        artifacts = [{"id": names.index(name), "name": name} for name in page]
        (tmp_path / f"page{number}.json").write_text(json.dumps({"artifacts": artifacts}))
    deleted = tmp_path / "deleted"
    deleted.write_text("")
    _write_stub(
        tmp_path / "gh",
        textwrap.dedent(
            """\
            #!/usr/bin/env bash
            set -euo pipefail
            if [[ "$2" == "--paginate" ]]; then
              [[ "$3" == "repos/o/r/actions/runs/7/artifacts?per_page=100" ]]
              for page in "$STUB_DIR"/page*.json; do jq -r "$5" "$page"; done
              exit 0
            fi
            [[ "$2 $3" == "--method DELETE" ]]
            id="${4#repos/o/r/actions/artifacts/}"
            echo "$id" >> "$STUB_DIR/deleted"
            [[ "$id" != "$FAIL_DELETE" ]]
            """
        ),
    )
    (step,) = load_github_yaml(ENTRY)["jobs"]["cleanup-artifacts"]["steps"]
    proc = subprocess.run(
        ["bash", "-c", step["run"]],
        env={
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "STUB_DIR": str(tmp_path),
            "FAIL_DELETE": fail_delete,
            "GITHUB_REPOSITORY": "o/r",
            "GITHUB_RUN_ID": "7",
            "BUILD_RESULT": result,
            "SIGN": sign,
            "SIGN_UPDATER": sign_updater,
        },
        capture_output=True,
        text=True,
    )
    return proc, [names[int(line)] for line in deleted.read_text().split()]


@pytest.mark.skipif(sys.platform == "win32", reason="runs the ubuntu cleanup script")
@pytest.mark.parametrize(
    ("result", "sign", "sign_updater", "keeps_installers"),
    [
        ("success", "true", "false", True),
        ("success", "false", "true", True),
        ("success", "false", "false", False),
        ("failure", "true", "true", False),
        ("cancelled", "true", "true", False),
        ("skipped", "false", "true", False),
    ],
)
def test_release_cleanup_keeps_installers_only_for_successful_signed_builds(
    tmp_path: Path, result: str, sign: str, sign_updater: str, keeps_installers: bool
) -> None:
    proc, deleted = _run_cleanup(tmp_path, result, sign, sign_updater)
    assert proc.returncode == 0, proc.stderr
    expected = INTERMEDIATE_ARTIFACTS + ([] if keeps_installers else INSTALLER_ARTIFACTS)
    assert deleted == expected


@pytest.mark.skipif(sys.platform == "win32", reason="runs the ubuntu cleanup script")
def test_release_cleanup_tries_every_artifact_and_reports_a_failed_delete(tmp_path: Path) -> None:
    proc, deleted = _run_cleanup(tmp_path, "failure", "false", "false", fail_delete="0")
    assert proc.returncode == 1
    assert deleted == INTERMEDIATE_ARTIFACTS + INSTALLER_ARTIFACTS
