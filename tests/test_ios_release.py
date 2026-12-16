"""scripts/ios release tooling: inputs, plans, the upload guard, classifiers and the canary."""

from __future__ import annotations

import ast
import contextlib
import dataclasses
import json
import os
import plistlib
import stat
import sys
import time
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

import pytest
from scripts.ios import bundle_checks as checks
from scripts.ios import (
    ios_release,
    provisioning,
    release_classify,
    release_deliver,
    release_inputs,
    release_plan,
    release_run,
)
from scripts.ios import release_record as record_module
from scripts.ios.release_classify import Failure, Lookup, Verdict
from scripts.ios.release_inputs import BuildNumber, Checkout, Identity, InputError, Signing
from scripts.ios.release_run import Command
from scripts.ios.release_secrets import Redactor, Secret

from script_loader import SCRIPTS

TEAM = "BBBBBBBBBB"
KEY_ID = "CCCCCCCCCC"
ISSUER = "11111111-2222-3333-4444-555555555555"
IDENTITY = Identity("studio.sharecut.app", "ShareCut")
NOW = datetime(2026, 11, 14, 15, 30, 45, tzinfo=UTC)
LAYOUT = release_plan.Layout(Path("/work/repo"))


def test_the_build_number_is_three_integers_from_the_utc_clock() -> None:
    assert str(BuildNumber.at(NOW)) == "2026.1114.153045"
    assert str(BuildNumber.at(datetime(2027, 1, 5, 0, 5, 9, tzinfo=UTC))) == "2027.105.509"
    local = datetime(2026, 11, 14, 8, 30, 45, tzinfo=timezone(timedelta(hours=-7)))
    assert BuildNumber.at(local) == BuildNumber.at(NOW)
    with pytest.raises(ValueError, match="timezone"):
        BuildNumber.at(datetime(2026, 11, 14, 1, 2, 3))


def test_build_numbers_order_by_time_across_day_month_and_year() -> None:
    moments = [
        datetime(2026, 11, 14, 23, 59, 59, tzinfo=UTC),
        datetime(2026, 11, 15, 0, 0, 0, tzinfo=UTC),
        datetime(2026, 12, 1, 0, 0, 1, tzinfo=UTC),
        datetime(2027, 1, 1, 0, 0, 0, tzinfo=UTC),
    ]
    numbers = [BuildNumber.at(moment) for moment in moments]
    assert numbers == sorted(numbers)
    assert all(BuildNumber.parse(str(n)) == n for n in numbers)
    for bad in ("1.2", "1.2.3.4", "01.2.3", "a.b.c", ""):
        with pytest.raises(ValueError):
            BuildNumber.parse(bad)


def write_profile(path: Path, **changes: object) -> Path:
    profile = json.loads((SCRIPTS.parent / "config/distribution.dev.json").read_text())
    profile.pop("$schema")
    profile.update({"bundle_identifier": "studio.sharecut.app", "short_name": "ShareCut"})
    profile.update(changes)
    path.write_text(json.dumps(profile))
    return path


def stage_key_file(home: Path, key_id: str = KEY_ID, mode: int = 0o600) -> Path:
    key = home / ".appstoreconnect/private_keys" / f"AuthKey_{key_id}.p8"
    key.parent.mkdir(parents=True, exist_ok=True)
    key.write_text("not read")
    key.chmod(mode)
    return key


KEY_VALUES = {"APPLE_API_KEY": KEY_ID, "APPLE_API_ISSUER": ISSUER}


def inputs_for(tmp_path: Path, **overrides: object):
    profile = write_profile(tmp_path / "profile.json")
    if not (tmp_path / "home").exists():
        stage_key_file(tmp_path / "home")
    arguments = {
        "environ": {"PODCAST_DISTRIBUTION_PROFILE": str(profile)},
        "values": {"APPLE_DEVELOPMENT_TEAM": TEAM, **KEY_VALUES},
        "home": tmp_path / "home",
        "file_problems": [],
        "root": SCRIPTS.parent,
        "now": NOW,
        "signing": Signing.APP_STORE,
        "checkout": Checkout("a" * 40, False),
        "recorded": [],
    }
    arguments.update(overrides)
    return release_inputs.resolve_build_inputs(**arguments)


def test_inputs_resolve_into_frozen_values_with_the_team_as_a_secret(tmp_path: Path) -> None:
    resolved = inputs_for(tmp_path)
    assert resolved.identity == IDENTITY
    assert (resolved.signing, str(resolved.build_number)) == (Signing.APP_STORE, "2026.1114.153045")
    assert repr(resolved.team) == "<team>"
    assert resolved.key is not None
    assert [repr(resolved.key.key_id), repr(resolved.key.issuer), repr(resolved.key.key_path)] == [
        "<key-id>",
        "<issuer>",
        "<key-path>",
    ]
    with pytest.raises(AttributeError):
        resolved.signing = Signing.NONE


def test_every_input_problem_is_reported_together(tmp_path: Path) -> None:
    with pytest.raises(InputError) as caught:
        inputs_for(
            tmp_path,
            environ={},
            values={"APPLE_DEVELOPMENT_TEAM": "AAAAAAAAAA"},
            checkout=Checkout("a" * 40, True),
            recorded=[BuildNumber.parse("2026.1114.153045")],
        )
    assert [(p.name, p.why[:24]) for p in caught.value.problems] == [
        ("PODCAST_DISTRIBUTION_PROFILE", "missing; the checked-in "),
        ("APPLE_DEVELOPMENT_TEAM", "is the Simulator placeho"),
        ("APPLE_API_KEY", "missing"),
        ("APPLE_API_ISSUER", "missing"),
        ("working tree", "has uncommitted changes;"),
        ("clock", "2026.1114.153045 is not "),
    ]


def test_the_development_profile_and_a_long_name_are_refused(tmp_path: Path) -> None:
    dev = write_profile(tmp_path / "dev.json", bundle_identifier="studio.sharecut.dev")
    with pytest.raises(InputError, match="development identifier"):
        inputs_for(tmp_path, environ={"PODCAST_DISTRIBUTION_PROFILE": str(dev)})
    long = write_profile(tmp_path / "long.json", product_name="A Name Of Many Characters")
    raw = json.loads(long.read_text())
    raw.pop("short_name")
    long.write_text(json.dumps(raw))
    with pytest.raises(InputError, match="allows 15"):
        inputs_for(tmp_path, environ={"PODCAST_DISTRIBUTION_PROFILE": str(long)})


def test_an_unsigned_rehearsal_needs_no_team_and_allows_a_dirty_tree(tmp_path: Path) -> None:
    resolved = inputs_for(
        tmp_path, signing=Signing.NONE, values={}, checkout=Checkout("b" * 40, True)
    )
    assert resolved.team is None and resolved.checkout.dirty and resolved.key is None


def test_a_signed_build_resolves_the_key_in_the_same_pass_as_every_other_input(
    tmp_path: Path,
) -> None:
    with pytest.raises(InputError) as caught:
        inputs_for(tmp_path, values={"APPLE_DEVELOPMENT_TEAM": TEAM, "APPLE_API_KEY": "bad"})
    assert [(p.name, p.why[:12]) for p in caught.value.problems] == [
        ("APPLE_API_ISSUER", "missing"),
        ("APPLE_API_KEY", "is not 10 ca"),
        ("APPLE_API_KEY_PATH", "the key file"),
    ]
    stage_key_file(tmp_path / "home", mode=0o644)
    with pytest.raises(InputError, match="readable by others"):
        inputs_for(tmp_path)
    inside = SCRIPTS.parent / "pyproject.toml"
    with pytest.raises(InputError, match="inside the repository"):
        inputs_for(
            tmp_path,
            values={
                "APPLE_DEVELOPMENT_TEAM": TEAM,
                **KEY_VALUES,
                "APPLE_API_KEY_PATH": str(inside),
            },
        )


def test_the_private_file_must_be_private_outside_the_repo_and_known(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    secrets_file = tmp_path / "ios-release.env"
    secrets_file.write_text(f"# note\nAPPLE_DEVELOPMENT_TEAM={TEAM}\nAPPLE_API_KEY='{KEY_ID}'\n")
    secrets_file.chmod(0o644)
    _, problems = release_inputs.read_private_file(secrets_file, repo)
    assert [p.why for p in problems] == ["is readable by others; run chmod 600 on it"]
    secrets_file.chmod(0o600)
    values, problems = release_inputs.read_private_file(secrets_file, repo)
    assert (values, problems) == ({"APPLE_DEVELOPMENT_TEAM": TEAM, "APPLE_API_KEY": KEY_ID}, [])
    inside = repo / "ios.env"
    inside.write_text("x")
    inside.chmod(0o600)
    assert [p.why for p in release_inputs.read_private_file(inside, repo)[1]] == [
        "is inside the repository"
    ]
    secrets_file.write_text("TYPO_NAME=1\nnot a pair\n")
    _, problems = release_inputs.read_private_file(secrets_file, repo)
    assert len(problems) == 2 and "TYPO_NAME" not in "".join(p.name for p in problems)


def test_the_environment_overrides_the_file_and_the_key_file_is_checked_by_metadata(
    tmp_path: Path,
) -> None:
    secrets_file = tmp_path / "ios.env"
    secrets_file.write_text(f"APPLE_API_KEY={KEY_ID}\n")
    secrets_file.chmod(0o600)
    environ = {"SHARECUT_IOS_RELEASE_ENV": str(secrets_file), "APPLE_API_ISSUER": ISSUER}
    values, problems = release_inputs.private_values(environ, tmp_path / "repo", tmp_path)
    assert values == {"APPLE_API_KEY": KEY_ID, "APPLE_API_ISSUER": ISSUER} and not problems
    _, found = release_inputs.resolve_asc_key(values, tmp_path, tmp_path / "repo")
    assert [p.why for p in found] == ["the key file does not exist"]
    key = tmp_path / ".appstoreconnect/private_keys" / f"AuthKey_{KEY_ID}.p8"
    key.parent.mkdir(parents=True)
    key.write_text("not read")
    key.chmod(0o644)
    _, found = release_inputs.resolve_asc_key(values, tmp_path, tmp_path / "repo")
    assert [p.why for p in found] == ["is readable by others; run chmod 600 on it"]
    key.chmod(0o600)
    resolved, found = release_inputs.resolve_asc_key(values, tmp_path, tmp_path / "repo")
    assert found == [] and resolved is not None
    assert [repr(resolved.key_id), repr(resolved.issuer), repr(resolved.key_path)] == [
        "<key-id>",
        "<issuer>",
        "<key-path>",
    ]


@pytest.mark.parametrize("mode", [0o604, 0o640])
def test_key_file_rejects_world_and_group_readable_modes(tmp_path: Path, mode: int) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    key = tmp_path / f"AuthKey_{KEY_ID}.p8"
    key.write_text("not read")
    key.chmod(mode)
    found = release_inputs.key_file_problems(key, repo)
    assert [p.why for p in found] == ["is readable by others; run chmod 600 on it"]


def test_key_file_uses_lstat_so_a_symlink_to_a_0600_file_is_still_refused(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    real = tmp_path / "real.p8"
    real.write_text("not read")
    real.chmod(0o600)
    link = tmp_path / f"AuthKey_{KEY_ID}.p8"
    link.symlink_to(real)
    found = release_inputs.key_file_problems(link, repo)
    assert "is not a regular file" in [p.why for p in found]


NOISY = {
    "HOME": "/Users/someone",
    "PATH": "/caller/bin",
    "TMPDIR": "/var/tmp/x/",
    "LANG": "C",
    "LC_ALL": "C",
    "APPLE_API_KEY": KEY_ID,
    "APPLE_API_ISSUER": ISSUER,
    "APPLE_API_KEY_PATH": "/k.p8",
    "IOS_CERTIFICATE": "x",
    "IOS_CERTIFICATE_PASSWORD": "x",
    "IOS_MOBILE_PROVISION": "x",
    "RUSTFLAGS": "-C x",
    "CARGO_ENCODED_RUSTFLAGS": "x",
    "APPLE_ID": "x",
    "APPLE_PASSWORD": "x",
    "APPLE_CERTIFICATE": "x",
    "TAURI_SIGNING_PRIVATE_KEY": "x",
    "GITHUB_TOKEN": "x",
    "HTTPS_PROXY": "http://proxy",
    "SSL_CERT_FILE": "/ca.pem",
    "DEVELOPER_DIR": "/Xcode",
    "CARGO_BUILD_JOBS": "4",
    "USER": "someone",
    "LOGNAME": "someone",
}


def test_the_child_environment_is_an_allowlist() -> None:
    env = release_plan.child_environment(NOISY, path="/rustup:/usr/bin", team=Secret(TEAM, "team"))
    assert sorted(env) == [
        "APPLE_DEVELOPMENT_TEAM",
        "CARGO_BUILD_JOBS",
        "DEVELOPER_DIR",
        "HOME",
        "HTTPS_PROXY",
        "LANG",
        "LOGNAME",
        "PATH",
        "SSL_CERT_FILE",
        "TMPDIR",
        "USER",
    ]
    assert env["PATH"] == "/rustup:/usr/bin" and env["LANG"] == "en_US.UTF-8"
    assert "APPLE_DEVELOPMENT_TEAM" not in release_plan.child_environment(NOISY, path="p")


def test_the_overlay_has_three_keys_and_the_build_number_never_uses_the_cli_flag() -> None:
    assert release_plan.ios_overlay(IDENTITY, "2026.1114.153045") == {
        "identifier": "studio.sharecut.app",
        "productName": "ShareCut",
        "bundle": {"iOS": {"bundleVersion": "2026.1114.153045"}},
    }
    for path in sorted((SCRIPTS / "ios").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        strings = [
            n.value
            for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
        ]
        assert "--build-number" not in strings, path.name


def build_inputs(signing: Signing) -> release_inputs.BuildInputs:
    return release_inputs.BuildInputs(
        IDENTITY,
        "0.1.4",
        BuildNumber.parse("2026.1114.153045"),
        signing,
        Secret(TEAM, "team") if signing is Signing.APP_STORE else None,
        Checkout("a" * 40, False),
        fake_key() if signing is Signing.APP_STORE else None,
    )


def steps_by_name(steps):
    return {step.name: step for step in steps}


def test_the_signed_plan_archives_only_exports_and_may_touch_apple() -> None:
    inputs = build_inputs(Signing.APP_STORE)
    assert inputs.key is not None
    steps = steps_by_name(release_plan.plan_build(inputs, LAYOUT, NOISY, "/rustup:/usr/bin"))
    assert list(steps) == [
        "web dependencies",
        "web build",
        "desktop dependencies",
        "ffmpeg build",
        "ffmpeg xcframework",
        "whisper build",
        "whisper xcframework",
        "device payload",
        "reset generated project",
        "xcode project",
        "archive",
        "export",
        "collect ipa",
        "path scan",
        "info plist",
        "bundle layout",
        "ffmpeg framework",
        "whisper framework",
        "trust store",
        "privacy",
        "signature",
        "record",
    ]
    archive = steps["archive"].command
    assert archive.argv[:6] == ("npx", "tauri", "ios", "build", "--ci", "-v")
    assert archive.argv[-1] == "--archive-only"
    assert "--no-sign" not in archive.argv and "--build-number" not in archive.argv
    assert steps["archive"].contacts_apple and steps["export"].contacts_apple
    assert not steps["xcode project"].contacts_apple
    assert repr(archive.env["APPLE_DEVELOPMENT_TEAM"]) == "<team>"
    export = steps["export"].command
    assert export.argv == (
        "xcodebuild",
        "-exportArchive",
        "-allowProvisioningUpdates",
        "-authenticationKeyPath",
        inputs.key.key_path,
        "-authenticationKeyID",
        inputs.key.key_id,
        "-authenticationKeyIssuerID",
        inputs.key.issuer,
        "-archivePath",
        str(LAYOUT.archive),
        "-exportPath",
        str(LAYOUT.tauri / "gen/apple/build/export"),
        "-exportOptionsPlist",
        str(LAYOUT.tauri / "gen/apple/build/ExportOptions.release.plist"),
    )
    assert "APPLE_API_KEY" not in export.env
    without_key = release_plan.plan_build(
        dataclasses.replace(inputs, key=None), LAYOUT, NOISY, "/rustup:/usr/bin"
    )
    assert "export" not in steps_by_name(without_key)
    options = plistlib.loads(
        "".join(
            TEAM if isinstance(part, Secret) else part for part in export.files[0].parts
        ).encode()
    )
    assert options == {
        "method": "app-store-connect",
        "signingStyle": "automatic",
        "teamID": TEAM,
        "uploadSymbols": False,
        "destination": "export",
        "manageAppVersionAndBuildNumber": False,
    }


def test_the_framework_is_built_and_assembled_before_the_payload_and_never_touches_apple() -> None:
    for signing in (Signing.APP_STORE, Signing.NONE):
        steps = steps_by_name(
            release_plan.plan_build(build_inputs(signing), LAYOUT, NOISY, "/rustup:/usr/bin")
        )
        build, assemble = steps["ffmpeg build"], steps["ffmpeg xcframework"]
        assert build.command.argv == ("./scripts/ios/build_ffmpeg.sh", "device")
        assert assemble.command.argv == (
            "uv",
            "run",
            "python",
            "scripts/ios/ffmpeg_framework.py",
            "assemble",
        )
        for step in (build, assemble):
            assert not step.contacts_apple
            assert step.command.cwd == LAYOUT.root
            assert "APPLE_API_KEY" not in step.command.env
            assert "APPLE_DEVELOPMENT_TEAM" not in step.command.env


def test_the_ffmpeg_step_runs_the_real_check_against_the_unpacked_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(release_plan, "unpack", lambda ws: tmp_path)
    step = next(
        s for s in release_plan.artifact_checks(None, LAYOUT, False) if s.name == "ffmpeg framework"
    )
    report = step.action(release_plan.Workspace(out=tmp_path, build_number="1.2.3"))
    assert report is not None
    assert report.problems == ("Frameworks/FFmpeg.framework/FFmpeg is missing",)


def test_the_trust_store_step_runs_the_real_check_against_the_unpacked_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(release_plan, "unpack", lambda ws: tmp_path)
    step = next(
        s for s in release_plan.artifact_checks(None, LAYOUT, False) if s.name == "trust store"
    )
    report = step.action(release_plan.Workspace(out=tmp_path, build_number="1.2.3"))
    assert report is not None
    assert report.name == "trust store"
    assert report.problems == ("app_packages/certifi/cacert.pem: missing",)


def test_the_whisper_framework_is_built_and_assembled_after_ffmpeg_and_before_the_payload() -> None:
    for signing in (Signing.APP_STORE, Signing.NONE):
        plan = release_plan.plan_build(build_inputs(signing), LAYOUT, NOISY, "/rustup:/usr/bin")
        names = [step.name for step in plan]
        assert names.index("ffmpeg xcframework") < names.index("whisper build")
        assert names.index("whisper build") + 1 == names.index("whisper xcframework")
        assert names.index("whisper xcframework") < names.index("device payload")
        steps = steps_by_name(plan)
        build, assemble = steps["whisper build"], steps["whisper xcframework"]
        assert build.command.argv == ("./scripts/ios/build_whisper.sh", "device")
        assert assemble.command.argv == (
            "uv",
            "run",
            "python",
            "scripts/ios/ffmpeg_framework.py",
            "--framework",
            "whisper",
            "assemble",
        )
        for step in (build, assemble):
            assert not step.contacts_apple
            assert step.command.cwd == LAYOUT.root
            assert "APPLE_API_KEY" not in step.command.env
            assert "APPLE_DEVELOPMENT_TEAM" not in step.command.env


def test_the_whisper_step_runs_the_real_check_against_the_unpacked_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(release_plan, "unpack", lambda ws: tmp_path)
    step = next(
        s
        for s in release_plan.artifact_checks(None, LAYOUT, False)
        if s.name == "whisper framework"
    )
    report = step.action(release_plan.Workspace(out=tmp_path, build_number="1.2.3"))
    assert report is not None
    assert report.problems == ("Frameworks/Whisper.framework/Whisper is missing",)


KEY_NAMES = ("APPLE_API_KEY", "APPLE_API_ISSUER", "APPLE_API_KEY_PATH")


def signed_steps():
    return steps_by_name(
        release_plan.plan_build(build_inputs(Signing.APP_STORE), LAYOUT, NOISY, "/rustup:/usr/bin")
    )


def test_the_signed_archive_env_carries_the_key_as_the_resolved_secrets() -> None:
    env = signed_steps()["archive"].command.env
    assert [repr(env[name]) for name in KEY_NAMES] == ["<key-id>", "<issuer>", "<key-path>"]
    assert all(isinstance(env[name], Secret) for name in KEY_NAMES)
    assert env["APPLE_API_KEY"].reveal() == KEY_ID and env["APPLE_API_KEY_PATH"].reveal() == "/k.p8"
    assert repr(env["APPLE_DEVELOPMENT_TEAM"]) == "<team>"


def test_only_the_signed_archive_gets_the_key_in_its_environment() -> None:
    steps = signed_steps()
    for name, step in steps.items():
        if name != "archive" and isinstance(step, release_plan.Run):
            assert not set(KEY_NAMES) & set(step.command.env), name
    unsigned = release_plan.plan_build(build_inputs(Signing.NONE), LAYOUT, NOISY, "/p")
    for step in unsigned:
        if isinstance(step, release_plan.Run):
            assert not set(KEY_NAMES) & set(step.command.env), step.name


def test_the_export_argv_carries_the_three_authentication_flags_as_secrets() -> None:
    argv = signed_steps()["export"].command.argv
    assert argv[:3] == ("xcodebuild", "-exportArchive", "-allowProvisioningUpdates")
    for flag, label in (
        ("-authenticationKeyPath", "key-path"),
        ("-authenticationKeyID", "key-id"),
        ("-authenticationKeyIssuerID", "issuer"),
    ):
        value = argv[argv.index(flag) + 1]
        assert isinstance(value, Secret) and repr(value) == f"<{label}>"
    assert not any(part in (KEY_ID, ISSUER, "/k.p8") for part in argv)


def test_the_signed_commands_display_tokens_and_never_the_key_values() -> None:
    steps = signed_steps()
    shown = steps["archive"].command.display(Redactor())
    for fragment in (
        "APPLE_API_KEY=<key-id>",
        "APPLE_API_ISSUER=<issuer>",
        "APPLE_API_KEY_PATH=<key-path>",
    ):
        assert fragment in shown
    exported = steps["export"].command.display(Redactor())
    for fragment in (
        "-authenticationKeyPath <key-path>",
        "-authenticationKeyID <key-id>",
        "-authenticationKeyIssuerID <issuer>",
    ):
        assert fragment in exported
    for text in (shown, exported):
        assert KEY_ID not in text and ISSUER not in text and "/k.p8" not in text


def test_the_redactor_of_a_signed_build_holds_the_team_and_all_three_key_values() -> None:
    redactor = ios_release.build_redactor(build_inputs(Signing.APP_STORE), Path("/work/repo"))
    assert (
        redactor.redact(f"{TEAM} {KEY_ID} {ISSUER} /k.p8") == "<team> <key-id> <issuer> <key-path>"
    )
    assert (
        ios_release.build_redactor(build_inputs(Signing.NONE), Path("/work/repo")).redact(KEY_ID)
        == KEY_ID
    )


def fake_tool(path: Path, exit_code: int, extra: str = "") -> None:
    path.write_text(f'#!/bin/sh\necho "argv: $@"\nenv\n{extra}exit {exit_code}\n')
    path.chmod(0o755)


def test_a_signed_archive_and_export_leak_the_key_into_no_log_tail_output_or_record(
    tmp_path: Path,
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_tool(bin_dir / "npx", 0)
    fake_tool(bin_dir / "xcodebuild", 1, "echo 'error: No Accounts'\n")
    layout = release_plan.Layout(tmp_path / "repo")
    (layout.tauri / "gen/apple/build").mkdir(parents=True)
    inputs = build_inputs(Signing.APP_STORE)
    steps = steps_by_name(
        release_plan.plan_build(inputs, layout, NOISY, f"{bin_dir}:/usr/bin:/bin")
    )
    redactor = ios_release.build_redactor(inputs, layout.root)
    logs = tmp_path / "logs"
    texts = []
    for name in ("archive", "export"):
        step = steps[name]
        result = release_run.spawn(step.command, redactor, logs / f"{name}.log")
        failure, sentence = step.interpret(result, release_plan.Workspace(out=tmp_path / "out"))
        texts += [(logs / f"{name}.log").read_text(), result.tail, result.output, sentence]
        assert (failure is None) is (name == "archive")
    joined = "\n".join(texts)
    for raw in (KEY_ID, ISSUER, "/k.p8"):
        assert raw not in joined
    assert "APPLE_API_KEY=<key-id>" in joined and "APPLE_API_ISSUER=<issuer>" in joined
    assert "-authenticationKeyID <key-id>" in joined
    out = tmp_path / "out"
    out.mkdir()
    ws = release_plan.Workspace(out=out, ipa=out / "a.ipa", sha256="0" * 64)
    release_plan.write_build_record(ws, inputs)
    record_file = out / "release.json"
    assert record_file.is_file()
    body = record_file.read_text()
    assert KEY_ID not in body and ISSUER not in body and "/k.p8" not in body


def test_the_unsigned_plan_signs_nothing_and_contacts_nobody() -> None:
    steps = release_plan.plan_build(build_inputs(Signing.NONE), LAYOUT, NOISY, "/p")
    names = [step.name for step in steps]
    assert "export" not in names and "signature" not in names
    assert not any(step.contacts_apple for step in steps)
    archive = steps_by_name(steps)["archive"].command
    assert archive.argv[-2:] == ("--archive-only", "--no-sign")
    assert names.index("record xcodebuild arguments") < names.index("archive")
    assert archive.env["APPLE_DEVELOPMENT_TEAM"] == "AAAAAAAAAA"


def test_the_dry_run_prints_the_apple_notice_before_any_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stage_signed_build(tmp_path, monkeypatch)
    assert ios_release.main(["build", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert out.index("Export signing is automatic.") < out.index(" 1 ")
    assert "may create an Apple Distribution certificate" in out
    assert TEAM not in out and "APPLE_DEVELOPMENT_TEAM=<team>" in out
    assert out.endswith("dry run: nothing was run\n")


def stage_signed_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    key = stage_key_file(home)
    secrets_file = tmp_path / "ios.env"
    secrets_file.write_text(
        f"APPLE_DEVELOPMENT_TEAM={TEAM}\nAPPLE_API_KEY={KEY_ID}\nAPPLE_API_ISSUER={ISSUER}\n"
    )
    secrets_file.chmod(0o600)
    monkeypatch.setattr(Path, "home", lambda: home)
    for name in release_inputs.SECRET_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SHARECUT_IOS_RELEASE_ENV", str(secrets_file))
    monkeypatch.setenv(
        "PODCAST_DISTRIBUTION_PROFILE", str(write_profile(tmp_path / "profile.json"))
    )
    monkeypatch.setattr(ios_release, "git_state", lambda root: ("c" * 40, False))
    monkeypatch.setattr(ios_release, "toolchain", lambda: ("/rustup:/usr/bin", None))
    monkeypatch.setattr(ios_release, "checkout_lock", lambda root: contextlib.nullcontext())
    return key


@pytest.mark.parametrize("candidate", ["wildcard", "explicit", "corrupt"])
def test_signed_build_reports_the_export_mode_after_reading_installed_profile_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    candidate: str,
) -> None:
    stage_signed_build(tmp_path, monkeypatch)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    security = bin_dir / "security"
    security.write_text('#!/bin/sh\n[ "$1 $2 $3" = "cms -D -i" ] || exit 2\ncat "$4"\n')
    security.chmod(0o700)
    monkeypatch.setattr(provisioning, "TOOL_PATH", f"{bin_dir}:/usr/bin:/bin")
    installed = Path.home() / provisioning.PROFILE_DIRECTORIES[0]
    installed.mkdir(parents=True)
    name = "iOS Team Store Provisioning Profile: ShareCut"
    profile = installed / "private-profile.mobileprovision"
    if candidate == "corrupt":
        profile.write_text("<plist><dict></array></plist>")
    else:
        bundle = "*" if candidate == "wildcard" else IDENTITY.bundle_identifier
        profile.write_bytes(
            plistlib.dumps(
                {
                    "Name": name,
                    "TeamIdentifier": [TEAM],
                    "Platform": ["iOS"],
                    "ExpirationDate": datetime.now(UTC).replace(tzinfo=None) + timedelta(days=1),
                    "Entitlements": {"application-identifier": f"{TEAM}.{bundle}"},
                }
            )
        )
    if candidate == "explicit":
        monkeypatch.setenv("APPLE_PROVISIONING_PROFILE", name)

    code = ios_release.main(["build", "--dry-run"])
    output = capsys.readouterr().out
    assert name not in output and profile.name not in output
    if candidate == "corrupt":
        assert code == Failure.INPUT.value
        assert "1 profile file(s) could not be read" in output
    else:
        assert code == 0
        style = "automatic" if candidate == "wildcard" else "manual"
        assert f"Export signing is {style}." in output
        export = next(line for line in output.splitlines() if "xcodebuild -exportArchive" in line)
        assert ("-authenticationKeyID <key-id>" in export) == (style == "automatic")


def test_the_signed_dry_run_shows_the_key_as_tokens_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    key = stage_signed_build(tmp_path, monkeypatch)
    assert ios_release.main(["build", "--dry-run"]) == 0
    out = capsys.readouterr().out
    for raw in (KEY_ID, ISSUER, str(key)):
        assert raw not in out
    for token in (
        "APPLE_API_KEY=<key-id>",
        "APPLE_API_ISSUER=<issuer>",
        "APPLE_API_KEY_PATH=<key-path>",
        "-authenticationKeyPath <key-path>",
        "-authenticationKeyID <key-id>",
        "-authenticationKeyIssuerID <issuer>",
    ):
        assert token in out


def test_a_signed_build_without_key_values_reports_them_once_with_the_missing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stage_missing_file(tmp_path, monkeypatch, explicit=True)
    monkeypatch.setenv("APPLE_DEVELOPMENT_TEAM", TEAM)
    assert ios_release.main(["build", "--dry-run"]) == Failure.INPUT.value
    out = capsys.readouterr().out
    assert out.count("gone/ios.env (private file): does not exist") == 1
    assert out.count("APPLE_API_KEY (private file or environment): missing") == 1
    assert out.count("APPLE_API_ISSUER (private file or environment): missing") == 1
    assert "APPLE_DEVELOPMENT_TEAM (private file" not in out


def test_a_signed_build_refuses_a_key_file_others_can_read_without_printing_the_key_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    key = stage_signed_build(tmp_path, monkeypatch)
    key.chmod(0o644)
    assert ios_release.main(["build", "--dry-run"]) == Failure.INPUT.value
    out = capsys.readouterr().out
    assert "is readable by others" in out and KEY_ID not in out and ISSUER not in out


def test_the_unsigned_rehearsal_never_resolves_or_passes_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stage_missing_file(tmp_path, monkeypatch, explicit=True)
    monkeypatch.setenv("APPLE_API_KEY", KEY_ID)
    monkeypatch.setenv("APPLE_API_ISSUER", ISSUER)
    assert ios_release.main(["build", "--unsigned", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "APPLE_API" not in out and "-authentication" not in out and KEY_ID not in out
    archive = steps_by_name(
        release_plan.plan_build(build_inputs(Signing.NONE), LAYOUT, NOISY, "/p")
    )["archive"].command
    assert archive.argv[-2:] == ("--archive-only", "--no-sign")


def good_facts(record: record_module.ReleaseRecord, **changes: object) -> record_module.GuardFacts:
    facts = {
        "sha256": record.ipa_sha256,
        "signing": Signing.APP_STORE,
        "tree_clean": True,
        "head": record.commit,
        "build_number_in_ipa": record.build_number,
    }
    facts.update(changes)
    return record_module.GuardFacts(**facts)


def make_record(**changes: object) -> record_module.ReleaseRecord:
    row = {
        "build_number": "2026.1114.153045",
        "marketing_version": "0.1.4",
        "bundle_identifier": "studio.sharecut.app",
        "signing": "app-store",
        "commit": "a" * 40,
        "ipa_sha256": "9f" * 32,
        "ipa_name": "2026.1114.153045.ipa",
    }
    row.update(changes)
    return record_module.ReleaseRecord(**row)


def test_the_guard_passes_only_with_the_exact_token_and_a_matching_artifact() -> None:
    record = make_record()
    assert record.token() == "2026.1114.153045:" + "9f" * 6
    assert record_module.upload_preconditions(record, record.token(), good_facts(record)) == []


@pytest.mark.parametrize(
    ("change", "refusal"),
    [
        ({"sha256": "00" * 32}, "hash changed"),
        ({"signing": Signing.NONE}, "not signed for the App Store"),
        ({"tree_clean": False}, "uncommitted changes"),
        ({"head": "f" * 40}, "HEAD is not the commit"),
        ({"build_number_in_ipa": "2026.1114.153046"}, "build number is not the recorded build"),
    ],
)
def test_each_guard_clause_refuses_alone(change: dict[str, object], refusal: str) -> None:
    record = make_record()
    facts = good_facts(record, **change)
    confirm = f"{facts.build_number_in_ipa}:{facts.sha256[:12]}"
    refusals = record_module.upload_preconditions(record, confirm, facts)
    assert len(refusals) == 1 and refusal in refusals[0]


def test_a_wrong_token_or_a_delivered_build_is_refused() -> None:
    record = make_record()
    assert (
        "--confirm must be"
        in record_module.upload_preconditions(record, "2026.1114.153045", good_facts(record))[0]
    )
    record.uploads.append({"outcome": {"verdict": "ok"}})
    assert (
        "already delivered"
        in record_module.upload_preconditions(record, record.token(), good_facts(record))[0]
    )
    duplicate = make_record()
    duplicate.validations.append({"verdict": "apple_reports_duplicate"})
    assert duplicate.delivered()
    interrupted = make_record()
    interrupted.uploads.append({"outcome": None})
    assert not interrupted.delivered()


def test_the_record_round_trips_holds_public_fields_and_refuses_a_secret(tmp_path: Path) -> None:
    record = make_record(checks={"path scan": {"hits": 0}})
    record_module.write_record(tmp_path, record)
    assert oct((tmp_path / "release.json").stat().st_mode & 0o777) == "0o600"
    assert record_module.read_record(tmp_path) == record
    record.checks["leak"] = Secret(TEAM, "team")
    with pytest.raises(TypeError):
        record_module.write_record(tmp_path, record)
    (tmp_path / "release.json").write_text('{"schema": 99}')
    with pytest.raises(record_module.RecordError, match="unknown schema"):
        record_module.read_record(tmp_path)


def test_the_record_replaces_a_planted_link_and_a_loose_older_temp_file(tmp_path: Path) -> None:
    target = tmp_path / "victim.txt"
    target.write_text("untouched")
    target.chmod(0o644)
    temporary = tmp_path / ".release.json.tmp"
    temporary.symlink_to(target)
    record = make_record()
    record_module.write_record(tmp_path, record)
    assert target.read_text() == "untouched"
    assert oct(target.stat().st_mode & 0o777) == "0o644"
    assert not temporary.exists()

    temporary.write_text("old")
    temporary.chmod(0o644)
    record_module.write_record(tmp_path, record)
    assert oct((tmp_path / "release.json").stat().st_mode & 0o777) == "0o600"
    assert record_module.read_record(tmp_path) == record


def test_the_newest_build_is_keyed_by_version_and_partials_are_ignored(tmp_path: Path) -> None:
    rows = [("2026.1114.153045", "0.1.4"), ("2026.1201.1", "0.1.4"), ("2026.1102.1", "0.2.0")]
    for number, version in rows:
        directory = tmp_path / number
        directory.mkdir()
        record_module.write_record(
            directory, make_record(build_number=number, marketing_version=version)
        )
    (tmp_path / "2027.101.1.partial").mkdir()
    found = record_module.newest(tmp_path)
    assert found is not None and found[1].build_number == "2026.1102.1"
    assert record_module.newest(tmp_path, "2026.1114.153045")[1].marketing_version == "0.1.4"
    assert sorted(record_module.recorded_numbers(tmp_path, "0.1.4")) == [
        BuildNumber.parse("2026.1114.153045"),
        BuildNumber.parse("2026.1201.1"),
    ]


def test_the_lock_serializes_runs_and_the_stage_is_private_and_refuses_symlinks(
    tmp_path: Path,
) -> None:
    with record_module.checkout_lock(tmp_path):
        with pytest.raises(record_module.LockHeld), record_module.checkout_lock(tmp_path):
            pass
    ipa = tmp_path / "a.ipa"
    ipa.write_bytes(b"ipa")
    copy = record_module.stage_copy(ipa, tmp_path / "stage")
    assert copy.read_bytes() == b"ipa"
    assert oct((tmp_path / "stage").stat().st_mode & 0o777) == "0o700"
    link = tmp_path / "link.ipa"
    link.symlink_to(ipa)
    with pytest.raises(record_module.RecordError, match="symlinks are refused"):
        record_module.stage_copy(link, tmp_path / "stage2")


ALTOOL_OK = json.dumps(
    {"tool-version": "26.10.1", "success-message": "No errors validating archive."}
)


def altool_error(message: str) -> str:
    return json.dumps({"product-errors": [{"code": -19232, "message": message}]})


APP = "studio.sharecut.app"
RELATIONSHIPS = (
    "routingAppCoverage",
    "appStoreVersionLocalizations",
    "appStoreReviewDetail",
    "appStoreVersionSubmission",
    "appStoreVersionExperiments",
    "customerReviews",
    "alternativeDistributionPackage",
    "appStoreVersionPhasedRelease",
    "appClipDefaultExperience",
    "gameCenterAppVersion",
    "appStoreVersionExperimentsV2",
    "build",
)
API = "https://api.appstoreconnect.apple.com/v1/appStoreVersions"
VERSION_ID = "00000000-0000-0000-0000-000000000000"
ALTOOL_BANNER = (
    "Running altool at path "
    "'/Applications/Xcode.app/Contents/SharedFrameworks/ContentDelivery.framework/Resources/altool'..."
    "\n\n"
)
RETRY = (
    "2026-11-17 11:38:04.076 ERROR: [CDASCAPI.105A07020] APP STORE CONNECT API list-apps: "
    "received status code 500; internal server error. (5TF655OIIDKQQPKUO57UI3TZQY) (500)"
)
RETRY_LINES = RETRY + "\n" + RETRY.replace("04.076", "09.152").replace("5TF655", "5M5N7B") + "\n"


def listed_app(bundle_identifier: str = APP, name: str = "ShareCut") -> dict:
    relationships = {
        relation: {
            "links": {
                "related": f"{API}/{VERSION_ID}/{relation}",
                "self": f"{API}/{VERSION_ID}/relationships/{relation}",
            }
        }
        for relation in RELATIONSHIPS
    }
    version = {
        "id": VERSION_ID,
        "relationships": relationships,
        "links": {"self": f"{API}/{VERSION_ID}"},
        "type": "appStoreVersions",
        "attributes": {
            "releaseType": "AFTER_APPROVAL",
            "platform": "IOS",
            "versionString": "1.0",
            "appStoreState": "PREPARE_FOR_SUBMISSION",
        },
    }
    return {
        "appStoreVersions": [version],
        "streamlinedPurchasingEnabled": True,
        "id": "1234567890",
        "sku": "sss-sssssss-sss",
        "primaryLocale": "en-US",
        "bundleId": bundle_identifier,
        "type": "apps",
        "name": name,
        "isOrEverWasMadeForKids": False,
    }


def altool_listing(*apps: dict) -> str:
    return json.dumps(list(apps), indent=2, separators=(",", " : ")) + "\n"


REAL_LISTING = altool_listing(listed_app())
REAL_CAPTURE = ALTOOL_BANNER + RETRY_LINES + REAL_LISTING


def apple_error(message: str, **fields: object) -> str:
    return json.dumps({"product-errors": [{"code": "ITMS-90022", "message": message, **fields}]})


@pytest.mark.parametrize(
    ("code", "text", "verdict"),
    [
        (0, ALTOOL_OK, Verdict.OK),
        (
            1,
            altool_error("Redundant Binary Upload. There already exists a binary upload"),
            Verdict.DUPLICATE,
        ),
        (
            1,
            altool_error("The bundle version must be higher than the previously uploaded version"),
            Verdict.DUPLICATE,
        ),
        (1, altool_error("Authentication failed: 401 unauthorized"), Verdict.AUTH_FAILED),
        (1, altool_error("Could not connect to the server"), Verdict.UNREACHABLE),
        (1, altool_error("Invalid Bundle. The bundle is missing an icon"), Verdict.REJECTED),
        (1, "plain text failure", Verdict.REJECTED),
    ],
)
def test_altool_answers_are_classified(code: int, text: str, verdict: Verdict) -> None:
    assert release_classify.classify_altool(code, text).verdict is verdict


def test_the_app_record_lookup_reads_the_real_list_apps_output() -> None:
    assert release_classify.app_record_lookup(REAL_CAPTURE, APP) is Lookup.FOUND
    assert release_classify.app_record_lookup(REAL_LISTING, APP) is Lookup.FOUND


@pytest.mark.parametrize(
    "listing",
    [
        altool_listing(listed_app("studio.sharecut.other")),
        altool_listing(listed_app("studio.sharecut.app2")),
        altool_listing(listed_app("xstudio.sharecut.app")),
        altool_listing(listed_app("studio.sharecut.other", name=APP)),
        altool_listing({**listed_app("studio.sharecut.other"), "sku": APP}),
        altool_listing({**listed_app("studio.sharecut.other"), "BundleId": APP}),
        "[]\n",
        "[\n\n]\n",
        '{"applications": []}',
        RETRY_LINES + "[]\n",
    ],
    ids=[
        "other-id",
        "id-with-a-suffix",
        "id-with-a-prefix",
        "id-only-in-a-name",
        "id-only-in-another-field",
        "capitalised-key",
        "empty-array",
        "empty-array-with-a-blank-line",
        "empty-object-form",
        "empty-array-after-retry-lines",
    ],
)
def test_a_parsed_list_without_the_bundle_identifier_means_no_app_record(listing: str) -> None:
    assert release_classify.app_record_lookup(listing, APP) is Lookup.MISSING


@pytest.mark.parametrize(
    "listing",
    [
        '[1, "studio.sharecut.app", null, ["studio.sharecut.app"]]',
        json.dumps([listed_app(), 1]),
        '{"applications": "studio.sharecut.app"}',
        '{"applications": null}',
        '[{"name": "ShareCut"}]',
        '{"applications": [{"BundleId": "studio.sharecut.app"}]}',
        '[{"type": "apps", "code": "NOT_AUTHORIZED"}]',
        '[{"bundleId": null}, {"bundleId": ["studio.sharecut.app"]}]',
        '{"applications": [{"type": "apps", "BundleId": "studio.sharecut.app"}]}',
        '[{"code": 500, "message": "An unexpected error occurred."}]',
        '[{"product-errors": [{"code": 500}]}]',
        '[{"code": 500, "user-info": {"bundleId": "studio.sharecut.app"}}]',
        '[{"applications": [{"bundleId": "studio.sharecut.app"}]}]',
        json.dumps([listed_app("studio.sharecut.other"), {"code": 500}]),
        '{"bundleId": "studio.sharecut.app"}',
        "{}",
        "5",
        '"studio.sharecut.app"',
        "not json",
        "",
        "   \n",
    ],
    ids=[
        "non-dict-elements",
        "one-non-dict-element-beside-the-app",
        "applications-is-a-string",
        "applications-is-null",
        "entry-without-an-app-shape",
        "applications-entry-with-the-wrong-key-case",
        "app-type-on-error",
        "nonstring-bundle-ids",
        "object-form-with-the-old-invented-key",
        "list-of-error-objects",
        "list-of-product-errors-objects",
        "bundle-id-only-inside-an-error",
        "nested-applications-in-a-list",
        "an-error-entry-beside-an-app",
        "single-object",
        "empty-object",
        "scalar",
        "string",
        "not-json",
        "empty-output",
        "blank-output",
    ],
)
def test_output_that_is_not_a_parsed_list_is_no_answer_about_the_app_record(listing: str) -> None:
    assert release_classify.app_record_lookup(listing, APP) is Lookup.UNANSWERED


def test_the_app_record_lookup_keeps_the_applications_object_form() -> None:
    listing = json.dumps({"applications": [listed_app("studio.sharecut.other"), listed_app()]})
    assert release_classify.app_record_lookup(listing, APP) is Lookup.FOUND
    empty = json.dumps({"applications": []})
    assert release_classify.app_record_lookup(empty, APP) is Lookup.MISSING


def test_the_app_record_is_found_among_several_apps() -> None:
    listing = altool_listing(listed_app("studio.sharecut.other"), listed_app())
    assert release_classify.app_record_lookup(RETRY_LINES + listing, APP) is Lookup.FOUND


REAL_5XX_OBJECT = r"""{
  "os-version" : "Version 26.7.1 (Build 25G241)",
  "product-errors" : [
    {
      "code" : 500,
      "message" : "An unexpected error occurred.",
      "underlying-errors" : [
        {
          "code" : -19241,
          "message" : "An unexpected error occurred.",
          "underlying-errors" : [

          ],
          "user-info" : {
            "NSLocalizedDescription" : "An unexpected error occurred.",
            "NSLocalizedFailureReason" : "An unexpected error occurred on the server side. If this issue continues, contact us at https://developer.apple.com/contact/.",
            "code" : "UNEXPECTED_ERROR",
            "detail" : "An unexpected error occurred on the server side. If this issue continues, contact us at https://developer.apple.com/contact/.",
            "status" : "500",
            "title" : "An unexpected error occurred."
          }
        }
      ],
      "user-info" : {
        "NSLocalizedDescription" : "An unexpected error occurred.",
        "NSLocalizedFailureReason" : "An unexpected error occurred on the server side. If this issue continues, contact us at https://developer.apple.com/contact/. (ID: <req-id-26>)",
        "NSUnderlyingError" : "Error Domain=IrisAPI Code=-19241 \"An unexpected error occurred.\" UserInfo={status=500, code=UNEXPECTED_ERROR, title=An unexpected error occurred., detail=An unexpected error occurred on the server side. If this issue continues, contact us at https://developer.apple.com/contact/., NSLocalizedFailureReason=An unexpected error occurred on the server side. If this issue continues, contact us at https://developer.apple.com/contact/., NSLocalizedDescription=An unexpected error occurred.}",
        "iris-code" : "UNEXPECTED_ERROR"
      }
    }
  ],
  "tool-path" : "/Applications/Xcode.app/Contents/SharedFrameworks/ContentDelivery.framework/Resources",
  "tool-version" : "26.10.1 (171001)"
}
"""


REAL_5XX_ERRORS = "".join(
    f"2026-11-17 13:08:{seconds:02d}.{millis:03d} ERROR: [CDASCAPI.101283020] APP STORE CONNECT "
    "API list-apps: received status code 500; internal server error. (<req-id-26>) (500)\n"
    for seconds, millis in ((11, 140), (16, 215), (21, 290), (26, 366), (31, 441), (36, 517))
)
REAL_5XX_ALTOOL = REAL_5XX_ERRORS + REAL_5XX_OBJECT
REAL_5XX_TOOL_LINE = (
    "ios_release: app record failed: App Store Connect has no app record for this bundle "
    "identifier. Create the app in App Store Connect first.\n"
)
REAL_5XX_CAPTURE = REAL_5XX_ALTOOL + REAL_5XX_TOOL_LINE
NO_APP_RECORD = "App Store Connect has no app record for this bundle identifier"


@pytest.mark.parametrize(
    "text", [REAL_5XX_ALTOOL, ALTOOL_BANNER + REAL_5XX_ALTOOL, REAL_5XX_CAPTURE, REAL_5XX_OBJECT]
)
def test_the_real_apple_5xx_object_is_no_answer_about_the_app_record(text: str) -> None:
    assert release_classify.app_record_lookup(text, APP) is Lookup.UNANSWERED


def test_the_real_5xx_object_parses_as_the_error_object_it_is() -> None:
    document = release_classify.altool_document(REAL_5XX_ALTOOL)
    assert document is not None and document["product-errors"]
    assert release_classify.altool_document(REAL_5XX_CAPTURE) is None


@pytest.mark.parametrize(
    "text",
    [
        json.dumps({"product-errors": [], "applications": [listed_app()]}),
        json.dumps({"product-errors": [{"code": 500}], "applications": [listed_app()]}),
        json.dumps({"product-errors": [], "applications": []}),
        json.dumps({"errors": [{"code": 500}], "applications": [listed_app()]}),
        json.dumps({"errors": [{"code": 500}], "applications": []}),
        json.dumps({"status": 500, "applications": [listed_app()]}),
        '{"product-errors": []}',
        '{"product-errors": null}',
        '{"product-errors": "boom"}',
        '{"product-errors": [{}]}',
    ],
    ids=[
        "empty-errors-with-the-app",
        "errors-with-the-app",
        "empty-errors-with-no-apps",
        "errors-key-with-the-app",
        "errors-key-with-no-apps",
        "status-with-the-app",
        "empty-errors-only",
        "null-errors",
        "string-errors",
        "empty-error-entry",
    ],
)
def test_an_error_object_is_no_answer_even_when_it_also_carries_applications(text: str) -> None:
    assert release_classify.app_record_lookup(text, APP) is Lookup.UNANSWERED


def test_error_lines_inside_the_array_are_no_answer_and_not_a_missing_app() -> None:
    lines = REAL_LISTING.splitlines(keepends=True)
    interleaved = "".join(lines[:5]) + RETRY + "\n" + "".join(lines[5:])
    assert release_classify.app_record_lookup(interleaved, APP) is Lookup.UNANSWERED
    assert release_classify.app_record_lookup(REAL_LISTING + "uploaded\n", APP) is Lookup.UNANSWERED


def test_an_oversize_list_is_no_answer_and_not_a_missing_app() -> None:
    padding = "x" * release_run.OUTPUT_LIMIT
    text = altool_listing(listed_app("studio.sharecut.other", name=padding))
    assert len(text) >= release_run.OUTPUT_LIMIT
    assert release_classify.app_record_lookup(text, APP) is Lookup.UNANSWERED


def lookup_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: tuple[int, str]
) -> tuple[int, list[Command]]:
    code, ran, _, _ = drive_upload(tmp_path, monkeypatch, answers={"--list-apps": answer})
    return code, ran


@pytest.mark.parametrize(
    "text",
    [
        REAL_5XX_ALTOOL,
        REAL_5XX_CAPTURE,
        '{"product-errors": [{"code": 500, "message": "An unexpected error occurred."}]}',
        '{"product-errors": [{"status": "503", "message": "Try later."}]}',
    ],
)
def test_a_5xx_on_exit_0_says_apple_answered_with_an_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    text: str,
) -> None:
    code, ran = lookup_run(tmp_path, monkeypatch, (0, text))
    out = capsys.readouterr().out
    assert code == Failure.TOOL.value
    assert "Apple answered with a server error" in out
    assert "Check the network" not in out
    assert NO_APP_RECORD not in out and "Create the app" not in out
    assert not any("--validate-app" in c.argv for c in ran)
    assert record_module.read_record(tmp_path).validations == []


@pytest.mark.parametrize(
    "text",
    [
        '{"product-errors": [{"code": "NOT_AUTHORIZED", "message": "Key refused"}]}',
        '{"product-errors": [{"code": 401, "message": "Key refused"}]}',
        '{"product-errors": [{"status": "403", "message": "Key refused"}]}',
        '[{"type": "apps", "code": "NOT_AUTHORIZED"}]',
    ],
)
def test_an_exit_zero_app_lookup_failure_can_name_the_refused_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    text: str,
) -> None:
    code, ran = lookup_run(tmp_path, monkeypatch, (0, text))
    out = capsys.readouterr().out
    assert code == Failure.TOOL.value
    assert release_classify.SENTENCES[Verdict.AUTH_FAILED] in out
    assert NO_APP_RECORD not in out
    assert not any("--validate-app" in c.argv for c in ran)


def test_a_parsed_list_without_the_app_on_exit_0_still_means_create_the_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for text in (
        "[]\n",
        '{"applications": []}',
        altool_listing(listed_app("studio.sharecut.other")),
    ):
        code, ran = lookup_run(tmp_path, monkeypatch, (0, RETRY_LINES + text))
        out = capsys.readouterr().out
        assert code == Failure.APPLE_REJECTED.value and NO_APP_RECORD in out
        assert not any("--validate-app" in c.argv for c in ran)


def test_a_parsed_list_with_the_app_on_exit_0_goes_on_to_validate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, ran = lookup_run(tmp_path, monkeypatch, (0, REAL_CAPTURE))
    assert code == 0
    assert any("--validate-app" in c.argv for c in ran)


@pytest.mark.parametrize("text", [REAL_5XX_ALTOOL, "", "not json", REAL_CAPTURE, "[]"])
def test_a_lookup_that_exits_nonzero_keeps_its_old_answer_whatever_it_printed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    code, ran = lookup_run(tmp_path, monkeypatch, (1, text))
    assert code == Failure.APPLE_REJECTED.value
    assert not any("--validate-app" in c.argv for c in ran)


def test_the_value_reader_returns_the_array_and_the_dict_reader_never_does() -> None:
    assert release_classify.altool_value(REAL_CAPTURE) == [listed_app()]
    assert release_classify.altool_value(ALTOOL_OK) == json.loads(ALTOOL_OK)
    assert release_classify.altool_value("") is None
    assert release_classify.altool_document(REAL_CAPTURE) is None
    assert release_classify.altool_document("[]") is None
    assert release_classify.altool_document(ALTOOL_OK) == json.loads(ALTOOL_OK)


@pytest.mark.parametrize(
    ("code", "text", "verdict"),
    [
        (0, REAL_CAPTURE, Verdict.REJECTED),
        (0, REAL_LISTING, Verdict.OK),
        (0, '[{"product-errors":[{"code":"ENTITY_ERROR.X","message":"bad"}]}]', Verdict.REJECTED),
        (0, '[{"message":"network error"}]', Verdict.UNREACHABLE),
        (0, "could not connect\n" + REAL_LISTING, Verdict.OK),
        (1, REAL_CAPTURE, Verdict.REJECTED),
        (1, '[{"message":"network error"}]', Verdict.UNREACHABLE),
    ],
    ids=[
        "real-capture",
        "listing-without-error-words",
        "product-errors-in-an-array",
        "network-wording-in-an-array",
        "transport-line-before-a-listing",
        "real-capture-nonzero",
        "network-wording-nonzero",
    ],
)
def test_an_array_is_no_answer_to_the_validate_reader(
    code: int, text: str, verdict: Verdict
) -> None:
    assert release_classify.classify_altool(code, text).verdict is verdict


@pytest.mark.parametrize("document", [ALTOOL_OK, REAL_LISTING, ""], ids=["object", "array", "none"])
@pytest.mark.parametrize("code", [0, 1])
def test_a_retry_line_still_leaves_an_upload_unresolved(code: int, document: str) -> None:
    """Closing an upload attempt lifts the block on a second upload, and no real exit 0 upload
    capture exists to show these lines are harmless there."""
    answer = release_classify.classify_upload(code, ALTOOL_BANNER + RETRY_LINES + document)
    assert answer.verdict is Verdict.UNREACHABLE
    assert release_classify.classify_upload(0, ALTOOL_OK).verdict is Verdict.OK


@pytest.mark.parametrize(
    ("tail", "fragment"),
    [
        (
            "error: No Accounts: Add a new account in Accounts settings",
            "App Store Connect API key",
        ),
        (
            'error: No signing certificate "iOS Distribution" found',
            "Apple Distribution certificate",
        ),
        ("error: Cloud signing permission error", "Apple Distribution certificate"),
        ("error: No profiles for 'studio.sharecut.app' were found", "API key"),
        (
            "error: You already have a current Apple Distribution certificate or a pending request",
            "limit of distribution certificates",
        ),
        ("Missing private key for signing certificate", "private key is on another Mac"),
        ("Forbidden: You are not allowed to create certificates", "role cannot create"),
        (
            "A required agreement is missing: Program License Agreement has been updated",
            "agreement is waiting",
        ),
        (
            "Your team has no devices from which to generate a provisioning profile",
            "no registered device",
        ),
        ("error: No profiles for 'x' were found", "could not make a signing certificate"),
    ],
)
def test_signing_failures_get_one_sentence(tail: str, fragment: str) -> None:
    hint = release_classify.signing_hint(tail)
    assert hint is not None and fragment in hint
    assert release_classify.signing_hint("compiler error") is None


def test_the_certificate_and_cloud_signing_hints_name_both_fixes_in_either_line_order() -> None:
    cloud = "error: Cloud signing permission error"
    certificate = 'error: No signing certificate "iOS Distribution" found'
    for tail in (f"{certificate}\n{cloud}", f"{cloud}\n{certificate}"):
        hint = release_classify.signing_hint(tail)
        assert hint is not None and "API key" in hint and "Apple Distribution certificate" in hint


CLOUD_LINE = "error: exportArchive Cloud signing permission error"
NO_PROFILES_LINE = "error: exportArchive No profiles for 'studio.sharecut.app' were found"
FORBIDDEN_LINE = '    "code" : "FORBIDDEN_ERROR",'
NO_CERTIFICATE_LINE = 'error: No signing certificate "iOS Distribution" found'
FALLBACK_ID = "this app's bundle id"


def hint_for(tail: str) -> str:
    hint = release_classify.signing_hint(tail)
    assert hint is not None
    return hint


def assert_profile_hint(hint: str) -> None:
    assert "App Store profile" in hint and "Admin role" in hint
    assert "Settings > Accounts" not in hint and "Sign in to Xcode" not in hint
    assert hint.index("Admin role") < hint.index("APPLE_PROVISIONING_PROFILE")
    assert "manual export" in hint


@pytest.mark.parametrize(
    "tail",
    [
        f"{CLOUD_LINE}\n{NO_PROFILES_LINE}",
        f"{FORBIDDEN_LINE}\n{NO_PROFILES_LINE}",
        "ERROR: CLOUD SIGNING PERMISSION ERROR\n"
        "error: no profiles for 'studio.sharecut.app' were FOUND",
    ],
    ids=["cloud", "forbidden", "case"],
)
def test_a_forbidden_app_store_profile_names_the_admin_role_and_the_bundle_id(tail: str) -> None:
    hint = hint_for(tail)
    assert_profile_hint(hint)
    assert hint.count(APP) == 1
    assert len(hint.split()) <= 50


@pytest.mark.parametrize(
    ("extra", "fragment"),
    [
        ("error: Your team has no registered devices", "no registered device"),
        (
            "A required agreement: Program License Agreement has been updated",
            "agreement is waiting",
        ),
        (NO_CERTIFICATE_LINE, "Apple Distribution certificate"),
        ("No signing  certificate found", "Apple Distribution certificate"),
        (
            "No certificate for team 'ABCDE12345' matching 'Apple Distribution' found",
            "Apple Distribution certificate",
        ),
        ("error: Apple Distribution certificate not found", "Apple Distribution certificate"),
    ],
)
def test_the_specific_causes_keep_their_hints_over_the_profile_hint(
    extra: str, fragment: str
) -> None:
    hint = hint_for(f"{CLOUD_LINE}\n{NO_PROFILES_LINE}\n{extra}")
    assert fragment in hint and "Admin role (cloud" not in hint
    forbidden = hint_for(f"{NO_PROFILES_LINE}\n{FORBIDDEN_LINE}\n{extra}")
    assert forbidden == hint_for(f"{FORBIDDEN_LINE}\n{extra}")


def test_the_cloud_error_alone_is_not_the_profile_hint() -> None:
    assert "App Store profile" not in hint_for(CLOUD_LINE)


def test_the_hint_names_the_id_from_the_failing_line() -> None:
    widget = "error: exportArchive No profiles for 'studio.sharecut.app.widget' were found"
    hint = hint_for(f"{CLOUD_LINE}\n{widget}")
    assert hint.count("studio.sharecut.app.widget") == 1


@pytest.mark.parametrize("length", [154, 155])
def test_an_id_up_to_the_length_bound_is_named(length: int) -> None:
    identifier = "a" * length
    line = f"error: exportArchive No profiles for '{identifier}' were found"
    assert hint_for(f"{CLOUD_LINE}\n{line}").count(identifier) == 1


def test_the_last_no_profiles_line_names_the_id() -> None:
    first = "error: exportArchive No profiles for 'studio.sharecut.app' were found"
    last = "error: exportArchive No profiles for 'studio.sharecut.app.widget' were found"
    hint = hint_for(f"{CLOUD_LINE}\n{first}\n{last}")
    assert "studio.sharecut.app.widget" in hint


@pytest.mark.parametrize("identifier", ["a/b", "x" * 156, "bad{app}"])
def test_an_unusable_id_in_the_line_is_never_echoed(identifier: str) -> None:
    line = f"error: exportArchive No profiles for '{identifier}' were found"
    hint = hint_for(f"{CLOUD_LINE}\n{line}")
    assert_profile_hint(hint)
    assert hint.count(FALLBACK_ID) == 1 and identifier not in hint and "{app}" not in hint


def test_the_export_step_names_the_id_and_no_tool_output(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_tool(bin_dir / "npx", 0)
    private_key = f"/Users/someone/.appstoreconnect/private_keys/AuthKey_{KEY_ID}.p8"
    fake_tool(
        bin_dir / "xcodebuild",
        4,
        f'echo "{CLOUD_LINE}"\necho "{NO_PROFILES_LINE}"\n'
        f'echo "{FORBIDDEN_LINE} key {KEY_ID} issuer {ISSUER} {private_key}"\n',
    )
    layout = release_plan.Layout(tmp_path / "repo")
    (layout.tauri / "gen/apple/build").mkdir(parents=True)
    inputs = build_inputs(Signing.APP_STORE)
    steps = steps_by_name(
        release_plan.plan_build(inputs, layout, NOISY, f"{bin_dir}:/usr/bin:/bin")
    )
    redactor = ios_release.build_redactor(inputs, layout.root)
    step = steps["export"]
    result = release_run.spawn(step.command, redactor, tmp_path / "export.log")
    failure, sentence = step.interpret(result, release_plan.Workspace(out=tmp_path / "out"))
    assert failure is Failure.SIGNING and APP in sentence
    assert_profile_hint(sentence)
    for raw in (KEY_ID, ISSUER, "/k.p8", "private_keys"):
        assert raw not in sentence


@pytest.mark.parametrize(
    "text",
    [
        "agreement ",
        "private key ",
        "apple distribution ",
        "maximum number of ",
        "already have a current ",
        "provisioning profile ",
    ],
)
def test_the_signing_hints_stay_fast_on_a_long_repetitive_tail(text: str) -> None:
    tail = text * (64 * 1024 // len(text))
    started = time.perf_counter()
    assert release_classify.signing_hint(tail) is None
    assert time.perf_counter() - started < 1.5


def fake_key() -> release_inputs.AscKey:
    return release_inputs.AscKey(
        Secret(KEY_ID, "key-id"), Secret(ISSUER, "issuer"), Secret("/k.p8", "key-path")
    )


def test_validate_and_upload_plans_differ_by_the_guard_and_the_upload(tmp_path: Path) -> None:
    record = make_record()
    expect = checks.PlistExpectation(
        "studio.sharecut.app", "ShareCut", "0.1.4", record.build_number
    )
    arguments = (tmp_path, record, fake_key(), LAYOUT, NOISY, "/p", expect)
    validate = release_deliver.plan_deliver(
        *arguments, confirm=None, git_state=lambda: ("a" * 40, False)
    )
    upload = release_deliver.plan_deliver(
        *arguments, confirm=record.token(), git_state=lambda: ("a" * 40, False)
    )
    assert [s.name for s in validate] == [
        "stage ipa",
        "path scan",
        "info plist",
        "bundle layout",
        "ffmpeg framework",
        "whisper framework",
        "trust store",
        "privacy",
        "signature",
        "app record",
        "validate",
    ]
    assert [s.name for s in upload][-6:] == [
        "signature",
        "upload guard",
        "app record",
        "validate",
        "record upload attempt",
        "upload",
    ]
    for plan in (validate, upload):
        first = next(i for i, step in enumerate(plan) if step.contacts_apple)
        assert not any(step.contacts_apple for step in plan[:first])
        assert {s.name for s in plan[:first]} >= {"signature"}
    assert (
        sum("--upload-app" in s.command.argv for s in upload if isinstance(s, release_plan.Run))
        == 1
    )
    lookup = validate[-2].command
    assert lookup.argv[1:6] == (
        "altool",
        "--list-apps",
        "--filter-bundle-id",
        "studio.sharecut.app",
        "--output-format",
    )
    assert lookup.env.keys().isdisjoint({"APPLE_API_KEY", "APPLE_API_ISSUER", "APPLE_API_KEY_PATH"})
    shown = validate[-1].command.display(Redactor([Secret(KEY_ID, "key-id")]))
    assert KEY_ID not in shown and "--api-key <key-id>" in shown


def test_the_make_targets_never_upload() -> None:
    makefile = (SCRIPTS.parent / "Makefile").read_text()
    testflight = makefile.split("ios-testflight:\n", 1)[1].split("\n\n", 1)[0]
    assert "upload" not in testflight and "build" in testflight and "validate" in testflight
    rehearsal = makefile.split("ios-release-rehearsal:\n", 1)[1].split("\n\n", 1)[0]
    assert "build --unsigned" in rehearsal and "validate" not in rehearsal


CANARY = "CANARYSECRET42"


def test_a_canary_secret_reaches_no_output_log_or_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = Secret(CANARY, "team")
    session = ios_release.Session(tmp_path, dry_run=False)
    session.redactor = Redactor([secret], {"checkout": tmp_path})
    code = (
        "import json,sys,urllib.parse\n"
        f"c='{CANARY}'\n"
        "print('plain', c); print('json', json.dumps(c + '/'))\n"
        "print('pct', urllib.parse.quote(c)); sys.stderr.write('err ' + c[:6]); sys.stderr.flush()\n"
        "sys.stderr.write(c[6:] + '\\n'); sys.exit(1)\n"
    )
    failing = release_plan.Run(
        "child",
        Command((sys.executable, "-c", code), tmp_path, {"CANARY": secret}),
        False,
        release_plan.tool_outcome,
    )
    workspace = release_plan.Workspace(out=tmp_path)
    assert (
        ios_release.execute(session, [failing], workspace, tmp_path / "logs") == Failure.TOOL.value
    )
    shown = capsys.readouterr()
    assert CANARY not in shown.out + shown.err
    assert "<team>" in shown.out
    for log in (tmp_path / "logs").iterdir():
        assert CANARY not in log.read_text()

    def explode(session: ios_release.Session, unsigned: bool) -> int:
        session.redactor = Redactor([secret], {})
        raise RuntimeError(f"bad value {CANARY} in {tmp_path}")

    monkeypatch.setattr(ios_release, "build", explode)
    monkeypatch.setattr(ios_release, "checkout_lock", lambda root: contextlib.nullcontext())
    assert ios_release.main(["build", "--unsigned"]) == Failure.TOOL.value
    out = capsys.readouterr().out
    assert CANARY not in out and "Traceback" not in out and "<team>" in out
    assert not any(CANARY in path.read_text() for path in tmp_path.rglob("*") if path.is_file())


def test_the_environment_is_never_mentioned_by_value_in_an_input_error(tmp_path: Path) -> None:
    _, found = release_inputs.resolve_asc_key(
        {"APPLE_API_KEY": "short", "APPLE_API_ISSUER": "nope"}, tmp_path, tmp_path
    )
    text = " ".join(p.why for p in found)
    assert "short" not in text and "nope" not in text
    assert "is not 10 capital letters or digits" in text and "is not a UUID" in text


def test_the_unsigned_rehearsal_records_the_arguments_xcodebuild_receives(tmp_path: Path) -> None:
    shim = tmp_path / "partial" / "xcodebuild-shim"
    release_plan.write_shim(shim)
    script = (shim / "xcodebuild").read_text()
    assert script.endswith('exec /usr/bin/xcodebuild "$@"\n')
    assert os.access(shim / "xcodebuild", os.X_OK)
    (shim / release_plan.SHIM_LOG).write_text(
        "xcodebuild archive -project /Users/someone/p.xcodeproj\n"
    )
    workspace = release_plan.Workspace(
        out=tmp_path / "partial", redact=Redactor(directories={"home": "/Users/someone"}).redact
    )
    assert release_plan.keep_shim_log(workspace, shim) is None
    assert (tmp_path / "partial/logs/xcodebuild-args.log").read_text() == (
        "xcodebuild archive -project <home>/p.xcodeproj\n"
    )
    assert not shim.exists()


def test_the_kept_arguments_log_is_private_and_never_written_through_a_link(
    tmp_path: Path,
) -> None:
    shim = tmp_path / "partial" / "xcodebuild-shim"
    release_plan.write_shim(shim)
    (shim / release_plan.SHIM_LOG).write_text("xcodebuild archive\n")
    workspace = release_plan.Workspace(out=tmp_path / "partial")
    log = tmp_path / "partial/logs/xcodebuild-args.log"
    log.parent.mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("untouched")
    log.symlink_to(elsewhere)
    assert release_plan.keep_shim_log(workspace, shim) is None
    assert not log.is_symlink() and stat.S_IMODE(log.stat().st_mode) == 0o600
    assert log.read_text() == "xcodebuild archive\n" and elsewhere.read_text() == "untouched"


def test_url_userinfo_is_masked_in_output_and_exception_lines() -> None:
    redactor = Redactor()
    assert redactor.redact("fetch http://user:hunter2@proxy:8080/x and https://tok@host/y") == (
        "fetch http://<userinfo>@proxy:8080/x and https://<userinfo>@host/y"
    )
    line = redactor.exception_line(OSError("tunnel via http://user:hunter2@proxy:8080 failed"))
    assert "hunter2" not in line and "http://<userinfo>@proxy:8080" in line


def test_a_dry_run_never_prints_a_proxy_password_or_an_unlisted_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stage_signed_build(tmp_path, monkeypatch)
    monkeypatch.setenv("HTTPS_PROXY", "http://user:hunter2@proxy.example:8080")
    monkeypatch.setenv("SSL_CERT_FILE", "/ca/CERTVALUE.pem")
    monkeypatch.setenv("CARGO_BUILD_JOBS", "4")
    assert ios_release.main(["build", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "hunter2" not in out and "CERTVALUE" not in out
    assert "HTTPS_PROXY=<set>" in out and "SSL_CERT_FILE=<set>" in out
    assert "CARGO_BUILD_JOBS=4" in out and "APPLE_DEVELOPMENT_TEAM=<team>" in out


def test_a_device_id_is_masked_by_shape() -> None:
    assert Redactor().redact("id:00001111-AAAABBBBCCCCDDDD, name:x") == "id:<device-id>, name:x"


def stage_deliver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> record_module.ReleaseRecord:
    home = tmp_path / "home"
    key = home / ".appstoreconnect/private_keys" / f"AuthKey_{KEY_ID}.p8"
    key.parent.mkdir(parents=True)
    key.write_text("not read")
    key.chmod(0o600)
    secrets_file = tmp_path / "ios.env"
    secrets_file.write_text(f"APPLE_API_KEY={KEY_ID}\nAPPLE_API_ISSUER={ISSUER}\n")
    secrets_file.chmod(0o600)
    profile = write_profile(tmp_path / "profile.json")
    release_root = tmp_path / "repo/gui/desktop/src-tauri/target/ios-release"
    record = make_record()
    (release_root / record.build_number).mkdir(parents=True)
    record_module.write_record(release_root / record.build_number, record)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("SHARECUT_IOS_RELEASE_ENV", str(secrets_file))
    monkeypatch.setenv("PODCAST_DISTRIBUTION_PROFILE", str(profile))
    monkeypatch.setattr(ios_release, "ROOT", tmp_path / "repo")
    monkeypatch.setattr(ios_release, "toolchain", lambda: ("/p", None))
    monkeypatch.setattr(ios_release, "git_state", lambda root: (record.commit, False))
    monkeypatch.setattr(ios_release, "marketing_version", lambda root: ("0.1.4", []))
    return record


def test_validate_and_upload_dry_runs_show_the_plan_and_the_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    record = stage_deliver(tmp_path, monkeypatch)
    assert ios_release.main(["validate", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert KEY_ID not in out and ISSUER not in out and "--api-key <key-id>" in out
    assert "upload --confirm" not in out.split("dry run")[0] and "\n11 validate" in out
    assert ios_release.main(["upload", "--dry-run", "--confirm", record.token()]) == 0
    out = capsys.readouterr().out
    assert " upload guard" in out and "--upload-app" in out


def stage_missing_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, explicit: bool) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    for name in release_inputs.SECRET_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PODCAST_DISTRIBUTION_PROFILE", str(write_profile(tmp_path / "p.json")))
    monkeypatch.setattr(ios_release, "toolchain", lambda: ("/p", None))
    monkeypatch.setattr(ios_release, "git_state", lambda root: ("c" * 40, False))
    monkeypatch.setattr(ios_release, "checkout_lock", lambda root: contextlib.nullcontext())
    missing = tmp_path / "gone" / "ios.env"
    if explicit:
        monkeypatch.setenv("SHARECUT_IOS_RELEASE_ENV", str(missing))
    else:
        monkeypatch.delenv("SHARECUT_IOS_RELEASE_ENV", raising=False)
    return missing


def test_a_missing_explicit_file_is_named_and_every_value_the_build_needs_is_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = stage_missing_file(tmp_path, monkeypatch, explicit=True)
    assert ios_release.main(["build", "--dry-run"]) == Failure.INPUT.value
    out = capsys.readouterr().out
    assert "gone/ios.env (private file): does not exist" in out and str(missing) not in out
    assert "APPLE_DEVELOPMENT_TEAM (private file or environment): missing" in out
    for name in ("APPLE_API_KEY", "APPLE_API_ISSUER"):
        assert f"{name} (private file or environment): missing" in out
    first = next(line for line in out.splitlines() if line.startswith("  "))
    assert "gone/ios.env (private file): does not exist" in first


def test_a_signed_build_with_every_value_in_the_environment_needs_no_private_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stage_missing_file(tmp_path, monkeypatch, explicit=True)
    stage_key_file(tmp_path / "home")
    monkeypatch.setenv("APPLE_DEVELOPMENT_TEAM", TEAM)
    monkeypatch.setenv("APPLE_API_KEY", KEY_ID)
    monkeypatch.setenv("APPLE_API_ISSUER", ISSUER)
    assert ios_release.main(["build", "--dry-run"]) == 0
    assert "does not exist" not in capsys.readouterr().out


def test_a_dangling_link_at_the_private_file_is_refused_not_called_absent(tmp_path: Path) -> None:
    link = tmp_path / "ios.env"
    link.symlink_to(tmp_path / "nowhere")
    values, problems = release_inputs.private_values(
        {"SHARECUT_IOS_RELEASE_ENV": str(link)},
        tmp_path / "repo",
        tmp_path,
        release_inputs.TEAM_SECRETS,
    )
    assert values == {}
    assert "is not a regular file" in [p.why for p in problems]
    assert not any("does not exist" in p.why for p in problems)


def test_a_missing_key_id_is_one_problem_not_two(tmp_path: Path) -> None:
    key, problems = release_inputs.resolve_asc_key({"APPLE_API_ISSUER": ISSUER}, tmp_path, tmp_path)
    assert key is None and [p.name for p in problems] == ["APPLE_API_KEY"]
    key, problems = release_inputs.resolve_asc_key(
        {"APPLE_API_ISSUER": ISSUER, "APPLE_API_KEY": KEY_ID}, tmp_path, tmp_path
    )
    assert [(p.name, p.why) for p in problems] == [
        ("APPLE_API_KEY_PATH", "the key file does not exist")
    ]


def test_key_problems_alone_are_an_input_error_not_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stage_deliver(tmp_path, monkeypatch)
    monkeypatch.setenv("APPLE_API_KEY", "bad")
    assert ios_release.main(["validate", "--dry-run"]) == Failure.INPUT.value
    out = capsys.readouterr().out
    assert "APPLE_API_KEY (private file or environment): is not 10 capital letters" in out
    assert "private file): does not exist" not in out


def test_the_banner_follows_the_subcommand_even_for_an_empty_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stage_deliver(tmp_path, monkeypatch)
    ios_release.main(["upload", "--dry-run", "--confirm", ""])
    assert "ios_release upload 2026" in capsys.readouterr().out
    ios_release.main(["validate", "--dry-run"])
    assert "ios_release validate 2026" in capsys.readouterr().out


def test_the_unsigned_rehearsal_needs_no_secrets_file_at_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stage_missing_file(tmp_path, monkeypatch, explicit=True)
    assert ios_release.main(["build", "--unsigned", "--dry-run"]) == 0
    assert "does not exist" not in capsys.readouterr().out


@pytest.mark.parametrize("command", [["validate"], ["upload", "--confirm", "x:y"]])
def test_a_missing_explicit_file_lists_every_key_value_for_validate_and_upload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    missing = stage_missing_file(tmp_path, monkeypatch, explicit=True)
    monkeypatch.setattr(ios_release, "ROOT", tmp_path / "repo")
    monkeypatch.setattr(ios_release, "marketing_version", lambda root: ("0.1.4", []))
    release_root = tmp_path / "repo/gui/desktop/src-tauri/target/ios-release"
    record = make_record()
    (release_root / record.build_number).mkdir(parents=True)
    record_module.write_record(release_root / record.build_number, record)
    assert ios_release.main(command) == Failure.INPUT.value
    out = capsys.readouterr().out
    assert "gone/ios.env (private file): does not exist" in out and str(missing) not in out
    first = next(line for line in out.splitlines() if line.startswith("  "))
    assert "gone/ios.env (private file): does not exist" in first
    for name in ("APPLE_API_KEY", "APPLE_API_ISSUER"):
        assert f"{name} (private file or environment): missing" in out
    assert "APPLE_API_KEY_PATH" not in out


def test_a_missing_default_file_says_where_it_is_expected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stage_missing_file(tmp_path, monkeypatch, explicit=False)
    assert ios_release.main(["build", "--dry-run"]) == Failure.INPUT.value
    out = capsys.readouterr().out
    assert ".config/sharecut/ios-release.env (default private file): does not exist" in out
    assert "set SHARECUT_IOS_RELEASE_ENV" in out
    assert ios_release.main(["build", "--unsigned", "--dry-run"]) == 0


def test_validate_without_a_build_or_key_is_an_input_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stage_deliver(tmp_path, monkeypatch)
    assert ios_release.main(["validate", "--dry-run", "--build", "2020.1.1"]) == Failure.INPUT.value
    assert "no finished build" in capsys.readouterr().out
    monkeypatch.setenv("SHARECUT_IOS_RELEASE_ENV", str(tmp_path / "missing.env"))
    assert ios_release.main(["validate", "--dry-run"]) == Failure.INPUT.value
    assert "APPLE_API_KEY (private file or environment): missing" in capsys.readouterr().out


def test_deliver_redactor_carries_the_key_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage_deliver(tmp_path, monkeypatch)
    key = Path.home() / ".appstoreconnect/private_keys" / f"AuthKey_{KEY_ID}.p8"
    captured: list[Redactor] = []
    probe = release_plan.Run(
        "probe", Command(("probe",), tmp_path, {}, ()), False, lambda *_: release_plan.OK
    )
    monkeypatch.setattr(ios_release, "plan_deliver", lambda *args, **kwargs: [probe])

    def fake_spawn(cmd: Command, redactor: Redactor, log: Path) -> release_run.SpawnResult:
        captured.append(redactor)
        return release_run.SpawnResult(0, "", "")

    monkeypatch.setattr(ios_release, "spawn", fake_spawn)
    assert ios_release.main(["validate"]) == 0
    assert len(captured) == 1
    assert captured[0].redact(f"{key} {KEY_ID} {ISSUER}") == "<key-path> <key-id> <issuer>"


def test_main_build_redacts_key_id_echoed_by_fake_xcodebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    key = stage_signed_build(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    (repo / "gui/desktop/src-tauri/gen/apple/build").mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_tool(bin_dir / "xcodebuild", 1, f"echo {KEY_ID} {ISSUER} {key}\n")
    monkeypatch.setattr(ios_release, "ROOT", repo)
    monkeypatch.setattr(ios_release, "marketing_version", lambda root: ("0.1.4", []))
    monkeypatch.setattr(release_inputs, "marketing_version", lambda root: ("0.1.4", []))
    monkeypatch.setattr(ios_release, "toolchain", lambda: (f"{bin_dir}:/usr/bin:/bin", None))
    real_plan = release_plan.plan_build
    monkeypatch.setattr(
        ios_release,
        "plan_build",
        lambda *args: [step for step in real_plan(*args) if step.name == "export"],
    )
    assert ios_release.main(["build"]) != 0
    out = capsys.readouterr().out
    logs = list((repo / "gui/desktop/src-tauri/target/ios-release").rglob("01-export.log"))
    assert len(logs) == 1
    log_text = logs[0].read_text()
    for raw in (KEY_ID, ISSUER, str(key)):
        assert raw not in out and raw not in log_text
    assert "<key-id>" in log_text and "<issuer>" in log_text and "<key-path>" in log_text


@pytest.mark.parametrize("command", [["validate"], ["upload", "--confirm", "x:y"]])
def test_an_unsigned_rehearsal_is_refused_before_anything_is_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    record = stage_deliver(tmp_path, monkeypatch)
    release_root = tmp_path / "repo/gui/desktop/src-tauri/target/ios-release"
    rehearsal = make_record(build_number="2026.1115.1", signing="none")
    (release_root / rehearsal.build_number).mkdir()
    record_module.write_record(release_root / rehearsal.build_number, rehearsal)
    ran: list[Command] = []
    monkeypatch.setattr(ios_release, "spawn", lambda cmd, *rest: ran.append(cmd))
    assert ios_release.main(command) == Failure.INPUT.value
    out = capsys.readouterr().out
    assert ran == [] and "unsigned rehearsal and cannot be sent to Apple" in out
    assert "build (2026.1115.1)" in out and record.build_number not in out


def upload_plan(tmp_path: Path, record: record_module.ReleaseRecord, **options: bool):
    expect = checks.PlistExpectation(
        "studio.sharecut.app", "ShareCut", "0.1.4", record.build_number
    )
    steps = release_deliver.plan_deliver(
        tmp_path,
        record,
        fake_key(),
        LAYOUT,
        NOISY,
        "/p",
        expect,
        confirm=record.token(),
        git_state=lambda: (record.commit, False),
        **options,
    )
    workspace = release_plan.Workspace(
        out=tmp_path,
        sha256=record.ipa_sha256,
        build_number=record.build_number,
        signing=Signing.APP_STORE,
    )
    return steps_by_name(steps), workspace


def interrupted_record() -> record_module.ReleaseRecord:
    record = make_record()
    record.uploads.append({"ipa_sha256": record.ipa_sha256, "started_at": "t", "outcome": None})
    return record


def test_an_upload_with_no_recorded_outcome_blocks_a_retry_until_overridden(
    tmp_path: Path,
) -> None:
    record = interrupted_record()
    steps, workspace = upload_plan(tmp_path, record)
    report = steps["upload guard"].action(workspace)
    assert len(report.problems) == 1
    assert "check TestFlight for build 2026.1114.153045" in report.problems[0]
    assert "--retry-unknown-upload" in report.problems[0]

    steps, workspace = upload_plan(tmp_path, record, retry_unknown_upload=True)
    assert steps["upload guard"].action(workspace).problems == ()


def test_a_finished_attempt_or_another_files_open_attempt_does_not_block(tmp_path: Path) -> None:
    record = make_record()
    record.uploads.append(
        {"ipa_sha256": record.ipa_sha256, "outcome": {"verdict": "rejected", "at": "t"}}
    )
    record.uploads.append({"ipa_sha256": "00" * 32, "outcome": None})
    steps, workspace = upload_plan(tmp_path, record)
    assert steps["upload guard"].action(workspace).problems == ()


def test_the_attempt_is_on_disk_before_the_upload_and_the_override_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synced: list[int] = []
    monkeypatch.setattr(os, "fsync", synced.append)
    record = interrupted_record()
    steps, workspace = upload_plan(tmp_path, record, retry_unknown_upload=True)
    steps["record upload attempt"].action(workspace)
    assert synced
    on_disk = record_module.read_record(tmp_path).uploads
    assert [row["outcome"] for row in on_disk] == [None, None]
    assert on_disk[-1]["retried_unknown_upload"] is True
    assert "retried_unknown_upload" not in on_disk[0]

    fresh = make_record()
    steps, workspace = upload_plan(tmp_path, fresh, retry_unknown_upload=True)
    steps["record upload attempt"].action(workspace)
    assert "retried_unknown_upload" not in record_module.read_record(tmp_path).uploads[-1]


def test_the_retry_flag_belongs_to_upload_only() -> None:
    parsed = ios_release.parser().parse_args(
        ["upload", "--confirm", "x:y", "--retry-unknown-upload"]
    )
    assert parsed.retry_unknown_upload is True
    with pytest.raises(SystemExit):
        ios_release.parser().parse_args(["validate", "--retry-unknown-upload"])


GUARD_EXIT = 10
GOOD_LISTING = altool_listing(listed_app())


def fake_apple(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    ipa_bytes: bytes = b"the ipa",
    ipa_build: str = "2026.1114.153045",
    signing: Signing = Signing.APP_STORE,
    answers: dict[str, tuple[int, str]] | None = None,
) -> list[Command]:
    """Fake the Mac-only checks and altool; *answers* maps an altool flag to its exit code and
    output, and a flag without one gets a success."""
    answers = {} if answers is None else answers

    def plist(ws: release_plan.Workspace, expect: object) -> checks.CheckReport:
        ws.build_number = ipa_build
        return checks.CheckReport("info plist")

    def signature(ws: release_plan.Workspace) -> checks.CheckReport:
        ws.signing = signing
        return checks.CheckReport("signature")

    monkeypatch.setattr(release_plan, "unpack", lambda ws: tmp_path)
    monkeypatch.setattr(
        release_plan, "scan_check", lambda ws, root: checks.CheckReport("path scan")
    )
    monkeypatch.setattr(release_plan, "plist_check", plist)
    monkeypatch.setattr(release_plan, "privacy_check", lambda ws: checks.CheckReport("privacy"))
    monkeypatch.setattr(release_plan, "signature_check", signature)
    monkeypatch.setattr(checks, "check_layout", lambda app: checks.CheckReport("bundle layout"))
    monkeypatch.setattr(
        checks, "check_ffmpeg_framework", lambda app: checks.CheckReport("ffmpeg framework")
    )
    monkeypatch.setattr(
        checks, "check_whisper_framework", lambda app: checks.CheckReport("whisper framework")
    )
    monkeypatch.setattr(checks, "check_trust_store", lambda app: checks.CheckReport("trust store"))

    ran: list[Command] = []

    def fake_spawn(command: Command, redactor: Redactor, log: Path | None = None):
        ran.append(command)
        assert all(isinstance(part, (str, Secret)) for part in command.argv)
        flag = next(
            (f for f in ("--list-apps", "--validate-app", "--upload-app") if f in command.argv), ""
        )
        default = (0, GOOD_LISTING if flag == "--list-apps" else ALTOOL_OK)
        code, text = answers.get(flag, default)
        staged = [str(p) for p in command.argv if str(p).endswith("app.ipa")]
        assert all(Path(p).read_bytes() == ipa_bytes for p in staged)
        return release_run.SpawnResult(code, "", text)

    monkeypatch.setattr(ios_release, "spawn", fake_spawn)
    return ran


def drive_upload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    dirty: bool = False,
    head: str = "a" * 40,
    ipa_bytes: bytes = b"the ipa",
    ipa_build: str = "2026.1114.153045",
    signing: Signing = Signing.APP_STORE,
    answers: dict[str, tuple[int, str]] | None = None,
    record: record_module.ReleaseRecord | None = None,
    retry_unknown_upload: bool = False,
) -> tuple[int, list[Command], record_module.ReleaseRecord, Path]:
    """Run the real upload plan with the Mac-only checks and altool faked; pass the returned
    record back in to run a second attempt against what the first one wrote."""
    ipa = tmp_path / "2026.1114.153045.ipa"
    if record is None:
        ipa.write_bytes(b"the ipa")
        record = make_record(ipa_sha256=record_module.sha256_file(ipa), ipa_name=ipa.name)
    ipa.write_bytes(ipa_bytes)
    record_module.write_record(tmp_path, record)
    ran = fake_apple(
        monkeypatch,
        tmp_path,
        ipa_bytes=ipa_bytes,
        ipa_build=ipa_build,
        signing=signing,
        answers=answers,
    )
    expect = checks.PlistExpectation(
        "studio.sharecut.app", "ShareCut", "0.1.4", record.build_number
    )
    steps = release_deliver.plan_deliver(
        tmp_path,
        record,
        fake_key(),
        LAYOUT,
        NOISY,
        "/p",
        expect,
        confirm=f"{record.build_number}:{record.ipa_sha256[:12]}",
        git_state=lambda: (head, dirty),
        retry_unknown_upload=retry_unknown_upload,
    )
    session = ios_release.Session(tmp_path, dry_run=False)
    workspace = release_plan.Workspace(out=tmp_path, build_number=record.build_number)
    try:
        code = ios_release.execute(session, steps, workspace, tmp_path / "logs")
    finally:
        workspace.cleanup()
    return code, ran, record, ipa


def test_an_upload_that_agrees_everywhere_sends_the_staged_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, ran, record, ipa = drive_upload(tmp_path, monkeypatch)
    assert code == 0
    sent = [c for c in ran if any(a in c.argv for a in ("--validate-app", "--upload-app"))]
    assert [("--validate-app" in c.argv) for c in sent] == [True, False]
    for command in sent:
        file = Path(str(command.argv[command.argv.index("-f") + 1]))
        assert file != ipa and file.name == "app.ipa"
        assert file.parent.name.startswith("sharecut-ios-stage-")
    attempt = record_module.read_record(tmp_path).uploads[0]
    assert attempt["outcome"]["verdict"] == "ok" and attempt["ipa_sha256"] == record.ipa_sha256


@pytest.mark.parametrize(
    "change",
    [
        {"dirty": True},
        {"head": "f" * 40},
        {"ipa_bytes": b"another ipa"},
        {"ipa_build": "2026.1114.153046"},
        {"signing": Signing.NONE},
    ],
    ids=["dirty-tree", "other-head", "other-ipa-bytes", "other-ipa-build", "not-app-store"],
)
def test_the_upload_guard_judges_the_ipa_and_the_checkout_not_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: dict[str, object]
) -> None:
    code, ran, _, _ = drive_upload(tmp_path, monkeypatch, **change)
    assert code == GUARD_EXIT != Failure.HYGIENE.value
    assert ran == []


UNREACHABLE = (1, altool_error("Could not connect to the server"))
REFUSED = (1, apple_error("Invalid binary"))


def uploads_sent(ran: list[Command]) -> int:
    return sum("--upload-app" in command.argv for command in ran)


def test_an_unreachable_upload_is_unresolved_and_a_retry_needs_the_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    unreachable = {"--upload-app": UNREACHABLE}
    code, ran, record, _ = drive_upload(tmp_path, monkeypatch, answers=unreachable)
    assert code == Failure.TOOL.value and uploads_sent(ran) == 1
    attempt = record_module.read_record(tmp_path).uploads[0]
    assert attempt["outcome"] is None
    assert attempt["last_answer"]["verdict"] == "unreachable"
    assert attempt["last_answer"]["messages"] == [
        "altool exited 1 without an answer",
        UNREACHABLE[1],
    ]
    assert "nothing was changed" not in capsys.readouterr().out

    code, ran, record, _ = drive_upload(tmp_path, monkeypatch, record=record)
    assert code == GUARD_EXIT and ran == []
    assert "--retry-unknown-upload" in capsys.readouterr().out

    code, ran, record, _ = drive_upload(
        tmp_path, monkeypatch, record=record, retry_unknown_upload=True
    )
    assert code == 0 and uploads_sent(ran) == 1
    retry = record_module.read_record(tmp_path).uploads[1]
    assert retry["retried_unknown_upload"] is True and retry["outcome"]["verdict"] == "ok"


def test_a_rejected_upload_is_a_finished_attempt_that_does_not_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, _, record, _ = drive_upload(tmp_path, monkeypatch, answers={"--upload-app": REFUSED})
    assert code == Failure.APPLE_REJECTED.value
    attempt = record_module.read_record(tmp_path).uploads[0]
    assert attempt["outcome"]["verdict"] == "rejected" and "last_answer" not in attempt

    code, ran, _, _ = drive_upload(tmp_path, monkeypatch, record=record)
    assert code == 0 and uploads_sent(ran) == 1


def test_the_unreachable_sentence_says_the_upload_may_have_arrived(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    drive_upload(tmp_path, monkeypatch, answers={"--upload-app": UNREACHABLE})
    uploaded = capsys.readouterr().out.split("upload failed: ")[1].splitlines()[0]
    assert uploaded.count(".") == 1 and "nothing was changed" not in uploaded
    assert "Apple may or may not have received the build" in uploaded
    assert "TestFlight" in uploaded and "only if it is not there" in uploaded
    assert "--retry-unknown-upload" in uploaded

    drive_upload(tmp_path, monkeypatch, answers={"--validate-app": UNREACHABLE})
    validated = capsys.readouterr().out
    assert "validate: Apple could not be reached; nothing was changed." in validated


def test_an_unreachable_validate_records_a_finished_row_and_blocks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, ran, record, _ = drive_upload(
        tmp_path, monkeypatch, answers={"--validate-app": UNREACHABLE}
    )
    assert code == Failure.TOOL.value and uploads_sent(ran) == 0
    assert record_module.read_record(tmp_path).validations[0]["verdict"] == "unreachable"
    assert record.unresolved_uploads(record.ipa_sha256) == []


class Answer(NamedTuple):
    """What altool printed, and the verdict ``validate`` reads from it (it is looser than upload)."""

    code: int
    text: str
    validate: str

    @property
    def altool(self) -> tuple[int, str]:
        return self.code, self.text


DEEP = '{"a": ' + "[" * 200_000 + "]" * 200_000 + "}"
HUGE_INT = '{"a": ' + "9" * 5000 + "}"
NO_ANSWER = {
    "killed-9": Answer(-9, "", "rejected"),
    "killed-15": Answer(-15, "", "rejected"),
    "exit-137": Answer(137, "", "rejected"),
    "ssl-handshake": Answer(1, "SSL error: handshake failed", "rejected"),
    "broken-pipe": Answer(1, "Broken pipe", "rejected"),
    "unexpected-eof": Answer(1, "Unexpected EOF", "rejected"),
    "dns": Answer(1, "nodename nor servname provided, or not known", "rejected"),
    "dns-resolve": Answer(
        1, "Could not resolve host: contentdelivery.itunes.apple.com", "rejected"
    ),
    "proxy-502-html": Answer(
        1, "<html><body><h1>Proxy Error 502 Bad Gateway</h1></body></html>", "rejected"
    ),
    "proxy-503-text": Answer(1, "Service Unavailable (503)", "rejected"),
    "server-500": Answer(1, "Server error 500", "rejected"),
    "network-with-403": Answer(1, "network error contacting the server, status 403", "auth_failed"),
    "empty-nonzero": Answer(1, "", "rejected"),
    "exit-0-no-answer": Answer(0, "", "ok"),
    "exit-0-text": Answer(0, "uploading... done", "ok"),
    "structured-transport": Answer(
        1, altool_error("An SSL error occurred (NSURLErrorDomain -1200)"), "rejected"
    ),
    "structured-hostname": Answer(
        1, altool_error("A server with the specified hostname could not be found."), "rejected"
    ),
    "structured-500": Answer(1, altool_error("Internal Server Error (500)"), "rejected"),
    "structured-posix": Answer(
        1,
        altool_error("The operation couldn't be completed. (NSPOSIXErrorDomain error 54.)"),
        "rejected",
    ),
    "structured-apple-code-with-transport": Answer(
        1, apple_error("ITMS-90000 proxy error"), "rejected"
    ),
    "apple-code-with-refused": Answer(1, apple_error("Connection refused"), "rejected"),
    "apple-token-with-5xx": Answer(1, altool_error("HTTP status code 503 ITMS-90000"), "rejected"),
    "empty-entry": Answer(1, '{"product-errors": [{}]}', "rejected"),
    "malformed-string": Answer(1, '{"product-errors": "boom"}', "rejected"),
    "malformed-int": Answer(1, '{"product-errors": 5}', "rejected"),
    "malformed-int-exit-0": Answer(0, '{"product-errors": 5}', "ok"),
    "malformed-dict": Answer(1, '{"product-errors": {"a": 1}}', "rejected"),
    "malformed-string-entry": Answer(1, '{"product-errors": ["boom"]}', "rejected"),
    "malformed-null-entry": Answer(1, '{"product-errors": [null]}', "rejected"),
    "malformed-user-info": Answer(1, '{"product-errors": [{"userInfo": "x"}]}', "rejected"),
    "json-list": Answer(0, "[]", "ok"),
    "json-list-exit-1": Answer(1, "[]", "rejected"),
    "json-scalar": Answer(0, "5", "ok"),
    "empty-object-exit-0": Answer(0, "{}", "ok"),
    "object-without-errors-exit-1": Answer(1, ALTOOL_OK, "rejected"),
    "warning-before-truncated-json": Answer(
        0, 'warning: slow\n{"tool-version": "26.10.1", "succ', "ok"
    ),
    "truncated-outer-with-inner-object": Answer(
        0, '{\n  "success-message": "ok",\n  "detail":\n{"inner": 1}\n', "ok"
    ),
    "json-list-before-object": Answer(0, "[1]\n" + ALTOOL_OK, "rejected"),
    "text-after-json": Answer(0, ALTOOL_OK + "\nuploaded", "rejected"),
    "network-warning-before-success": Answer(
        0, "network connection lost, retrying\n" + ALTOOL_OK, "ok"
    ),
    "deep-nesting-exit-0": Answer(0, DEEP, "ok"),
    "deep-nesting-exit-1": Answer(1, DEEP, "rejected"),
    "huge-integer-exit-0": Answer(0, HUGE_INT, "ok"),
    "huge-integer-exit-1": Answer(1, HUGE_INT, "rejected"),
    "braces-flood": Answer(0, "{}\n" * 32_000, "ok"),
}


@pytest.mark.parametrize("case", sorted(NO_ANSWER))
def test_an_upload_with_no_answer_from_apple_stays_unresolved_until_retried(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: str,
) -> None:
    code, ran, record, _ = drive_upload(
        tmp_path, monkeypatch, answers={"--upload-app": NO_ANSWER[case].altool}
    )
    out = capsys.readouterr().out
    assert code == Failure.TOOL.value and uploads_sent(ran) == 1
    assert "Apple may or may not have received the build" in out
    attempt = record_module.read_record(tmp_path).uploads[0]
    assert attempt["outcome"] is None
    assert attempt["last_answer"]["verdict"] == "unreachable" and attempt["last_answer"]["messages"]

    code, ran, record, _ = drive_upload(tmp_path, monkeypatch, record=record)
    assert code == GUARD_EXIT and uploads_sent(ran) == 0 and ran == []
    assert "--retry-unknown-upload" in capsys.readouterr().out

    code, ran, _, _ = drive_upload(tmp_path, monkeypatch, record=record, retry_unknown_upload=True)
    assert code == 0 and uploads_sent(ran) == 1
    retry = record_module.read_record(tmp_path).uploads[1]
    assert retry["retried_unknown_upload"] is True and retry["outcome"]["verdict"] == "ok"


@pytest.mark.parametrize("case", sorted(NO_ANSWER))
def test_validate_and_the_app_record_lookup_keep_their_answers_for_the_same_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    code, ran, record, _ = drive_upload(
        tmp_path, monkeypatch, answers={"--validate-app": NO_ANSWER[case].altool}
    )
    row = record_module.read_record(tmp_path).validations[0]
    assert row["verdict"] == NO_ANSWER[case].validate
    assert record.unresolved_uploads(record.ipa_sha256) == []
    assert uploads_sent(ran) == (1 if NO_ANSWER[case].validate == "ok" else 0)

    tmp = tmp_path / "lookup"
    tmp.mkdir()
    code, ran, _, _ = drive_upload(
        tmp, monkeypatch, answers={"--list-apps": NO_ANSWER[case].altool}
    )
    exit_0_list = NO_ANSWER[case].code == 0 and NO_ANSWER[case].text == "[]"
    missing = NO_ANSWER[case].code != 0 or exit_0_list
    assert code == (Failure.APPLE_REJECTED if missing else Failure.TOOL).value
    assert not any("--validate-app" in c.argv for c in ran)
    assert record_module.read_record(tmp).validations == []


def test_a_duplicate_upload_is_apples_answer_and_blocks_a_second_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    duplicate = (1, altool_error("Redundant Binary Upload. There already exists a binary upload"))
    code, _, record, _ = drive_upload(tmp_path, monkeypatch, answers={"--upload-app": duplicate})
    assert code == Failure.DUPLICATE_BUILD.value
    attempt = record_module.read_record(tmp_path).uploads[0]
    assert attempt["outcome"]["verdict"] == "apple_reports_duplicate"
    assert "last_answer" not in attempt
    code, ran, _, _ = drive_upload(tmp_path, monkeypatch, record=record)
    assert code == GUARD_EXIT and ran == []


def test_a_duplicate_named_only_in_user_info_is_a_duplicate_everywhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = altool_error("Validation failed").replace(
        '"Validation failed"',
        '"Validation failed", "userInfo": {"NSLocalizedFailureReason": "Redundant Binary Upload"}',
    )
    assert release_classify.classify_upload(1, text).verdict is Verdict.DUPLICATE
    assert release_classify.classify_altool(1, text).verdict is Verdict.DUPLICATE
    code, _, record, _ = drive_upload(tmp_path, monkeypatch, answers={"--upload-app": (1, text)})
    assert code == Failure.DUPLICATE_BUILD.value
    code, ran, _, _ = drive_upload(tmp_path, monkeypatch, record=record)
    assert code == GUARD_EXIT and ran == []


APPLE_ANSWERS = {
    "itms": (apple_error("Invalid Bundle"), Verdict.REJECTED),
    "itms-in-user-info": (
        json.dumps(
            {"product-errors": [{"userInfo": {"NSLocalizedDescription": "ITMS-90161: bad"}}]}
        ),
        Verdict.REJECTED,
    ),
    "api-code": (
        json.dumps(
            {"product-errors": [{"code": "ENTITY_ERROR.ATTRIBUTE.INVALID", "message": "x"}]}
        ),
        Verdict.REJECTED,
    ),
    "api-auth-code": (
        json.dumps({"product-errors": [{"code": "NOT_AUTHORIZED", "message": "x"}]}),
        Verdict.REJECTED,
    ),
    "apple-domain": (
        json.dumps(
            {"product-errors": [{"domain": "ITunesSoftwareServiceErrorDomain", "message": "x"}]}
        ),
        Verdict.REJECTED,
    ),
    "apple-domain-in-text": (
        json.dumps(
            {
                "product-errors": [
                    {
                        "message": "x",
                        "userInfo": {
                            "NSUnderlyingError": "Error Domain=ContentDeliveryErrorDomain Code=1"
                        },
                    }
                ]
            }
        ),
        Verdict.REJECTED,
    ),
    "itms-auth": (apple_error("401 unauthorized"), Verdict.AUTH_FAILED),
}
NOT_APPLE_ANSWERS = {
    "system-domain": {"domain": "NSURLErrorDomain", "message": "x"},
    "posix-domain": {"domain": "NSPOSIXErrorDomain", "message": "x"},
    "cocoa-domain": {"domain": "NSCocoaErrorDomain", "message": "x"},
    "cfnetwork-domain": {"domain": "kCFErrorDomainCFNetwork", "message": "x"},
    "lowercase-code": {"code": "connection_refused", "message": "x"},
    "unlisted-code": {"code": "CONNECTION_REFUSED", "message": "x"},
    "numeric-code": {"code": 54, "message": "x"},
    "code-in-message-only": {"message": "ENTITY_ERROR"},
    "lookalike-domain": {"domain": "MyITunesDomain", "message": "x"},
}


@pytest.mark.parametrize("case", sorted(APPLE_ANSWERS))
def test_a_structured_error_with_an_apple_shape_finishes_the_attempt(case: str) -> None:
    text, verdict = APPLE_ANSWERS[case]
    assert release_classify.classify_upload(1, text).verdict is verdict


@pytest.mark.parametrize("case", sorted(NOT_APPLE_ANSWERS))
def test_a_structured_error_without_an_apple_shape_leaves_the_attempt_unresolved(
    case: str,
) -> None:
    text = json.dumps({"product-errors": [NOT_APPLE_ANSWERS[case]]})
    assert release_classify.classify_upload(1, text).verdict is Verdict.UNREACHABLE


@pytest.mark.parametrize(
    "wording",
    [
        "could not connect",
        "network",
        "timed out",
        "offline",
        "unreachable",
        "connection was lost",
        "connection reset",
        "SSL",
        "TLS",
        "handshake",
        "broken pipe",
        "unexpected EOF",
        "could not resolve host",
        "nodename nor servname",
        "name or service not known",
        "DNS",
        "proxy",
        "bad gateway",
        "service unavailable",
        "gateway timeout",
        "NSURLErrorDomain",
        "NSPOSIXErrorDomain",
        "NSCocoaErrorDomain",
        "kCFErrorDomainCFNetwork",
        "secure connection",
        "hostname could not be found",
        "A server with the specified hostname could not be found",
        "cannot connect to host",
        "cannot find host",
        "connection refused",
        "connection closed unexpectedly",
        "socket closed by remote peer",
        "Internal Server Error (500)",
        "HTTP status code 500",
        "status code 503",
        "HTTP/1.1 502",
        "server error 500",
        "service is temporarily unavailable",
    ],
)
def test_transport_wording_beside_an_apple_code_leaves_the_attempt_unresolved(
    wording: str,
) -> None:
    in_code_field = apple_error(f"{wording} while uploading")
    in_message = altool_error(f"{wording} while uploading ITMS-90022")
    for text in (in_code_field, in_message):
        assert release_classify.classify_upload(1, text).verdict is Verdict.UNREACHABLE


@pytest.mark.parametrize(
    "message",
    [
        "Invalid Bundle. The icon is 500 bytes",
        "ITMS-90500: the bundle is missing an icon",
        "Invalid Bundle, build 2026.1114.153045 ITMS-90022",
        "Invalid Bundle. Error code 5000 ITMS-90022",
        "The status of the bundle is 404 ITMS-90022",
    ],
)
def test_a_three_digit_number_without_http_context_is_not_transport_wording(message: str) -> None:
    answer = release_classify.classify_upload(1, apple_error(message))
    assert answer.verdict is Verdict.REJECTED


def test_the_cfnetwork_domain_is_transport_wording() -> None:
    assert release_classify.NETWORK.search("kCFErrorDomainCFNetwork")
    answer = release_classify.classify_upload(1, apple_error("kCFErrorDomainCFNetwork 2"))
    assert answer.verdict is Verdict.UNREACHABLE


@pytest.mark.parametrize(
    ("code", "text", "verdict"),
    [
        (0, "warning: slow link\n" + ALTOOL_OK, Verdict.OK),
        (0, "w1\nw2\n" + ALTOOL_OK, Verdict.OK),
        (
            0,
            json.dumps({"success-message": "uploaded; App Store processing the build"}),
            Verdict.OK,
        ),
        (1, "warning: slow link\n" + apple_error("Invalid Bundle"), Verdict.REJECTED),
        (0, "warning: slow link\n" + apple_error("Invalid Bundle"), Verdict.REJECTED),
        (0, "warning\n" + ALTOOL_OK + "\nuploaded", Verdict.UNREACHABLE),
        (0, "warning\n" + ALTOOL_OK[:-4], Verdict.UNREACHABLE),
        (0, "warning: {not json}\n" + ALTOOL_OK + "}", Verdict.UNREACHABLE),
        (0, "warning\n[1]", Verdict.UNREACHABLE),
        (0, "[1]\n" + ALTOOL_OK, Verdict.UNREACHABLE),
        (0, '"warning"\n' + ALTOOL_OK, Verdict.UNREACHABLE),
        (0, "  {\n" + ALTOOL_OK, Verdict.UNREACHABLE),
        (0, "warning: network connection lost\n" + ALTOOL_OK, Verdict.UNREACHABLE),
        (1, "warning: slow link\n" + altool_error("Invalid Bundle"), Verdict.UNREACHABLE),
    ],
)
def test_a_warning_line_before_apples_json_does_not_hide_the_answer_but_trailing_text_does(
    code: int, text: str, verdict: Verdict
) -> None:
    assert release_classify.classify_upload(code, text).verdict is verdict


def test_a_success_object_with_a_message_on_exit_0_is_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = "warning: slow link\n" + json.dumps({"success-message": "uploaded; App Store processing"})
    code, ran, _, _ = drive_upload(tmp_path, monkeypatch, answers={"--upload-app": (0, out)})
    attempt = record_module.read_record(tmp_path).uploads[0]
    assert code == 0 and uploads_sent(ran) == 1
    assert attempt["outcome"]["verdict"] == "ok" and "last_answer" not in attempt


def test_an_unresolved_upload_keeps_the_exit_line_and_a_bounded_copy_of_the_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = [f"line {n} " + "x" * 300 for n in range(8)]
    out = "\n\n".join(lines)
    code, _, _, _ = drive_upload(tmp_path, monkeypatch, answers={"--upload-app": (1, out)})
    kept = record_module.read_record(tmp_path).uploads[0]["last_answer"]["messages"]
    assert code == Failure.TOOL.value
    assert kept == ["altool exited 1 without an answer", *(line[:200] for line in lines[:5])]


@pytest.mark.parametrize(
    ("text", "verdict"),
    [
        (apple_error("Authentication failed: 401 unauthorized"), "auth_failed"),
        (apple_error("Invalid Bundle. The bundle is missing an icon"), "rejected"),
    ],
    ids=["structured-auth", "structured-rejection"],
)
def test_apples_own_structured_errors_finish_the_upload_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, verdict: str
) -> None:
    code, _, record, _ = drive_upload(tmp_path, monkeypatch, answers={"--upload-app": (1, text)})
    assert code == Failure.APPLE_REJECTED.value
    attempt = record_module.read_record(tmp_path).uploads[0]
    assert attempt["outcome"]["verdict"] == verdict and "last_answer" not in attempt
    code, ran, _, _ = drive_upload(tmp_path, monkeypatch, record=record)
    assert code == 0 and uploads_sent(ran) == 1


@pytest.mark.parametrize(
    ("code", "text", "verdict"),
    [
        (0, ALTOOL_OK, Verdict.OK),
        (0, "", Verdict.UNREACHABLE),
        (0, apple_error("Invalid Bundle"), Verdict.REJECTED),
        (0, altool_error("Invalid Bundle"), Verdict.UNREACHABLE),
        (1, altool_error("Redundant Binary Upload"), Verdict.DUPLICATE),
        (1, "Redundant Binary Upload", Verdict.UNREACHABLE),
        (1, apple_error("Authentication failed: 401 unauthorized"), Verdict.AUTH_FAILED),
        (1, altool_error("Authentication failed: 401 unauthorized"), Verdict.UNREACHABLE),
        (1, apple_error("network error, status 403"), Verdict.UNREACHABLE),
        (1, apple_error("Invalid Bundle. The bundle is missing an icon"), Verdict.REJECTED),
        (1, altool_error("Invalid Bundle. The bundle is missing an icon"), Verdict.UNREACHABLE),
        (1, "plain text failure", Verdict.UNREACHABLE),
        (1, "null", Verdict.UNREACHABLE),
        (1, "[]", Verdict.UNREACHABLE),
        (0, "[]", Verdict.UNREACHABLE),
        (0, "5", Verdict.UNREACHABLE),
        (0, "{}", Verdict.UNREACHABLE),
        (1, "{}", Verdict.UNREACHABLE),
        (1, ALTOOL_OK, Verdict.UNREACHABLE),
        (0, '{"product-errors": []}', Verdict.OK),
    ],
)
def test_the_upload_classifier_accepts_only_apples_own_answer(
    code: int, text: str, verdict: Verdict
) -> None:
    assert release_classify.classify_upload(code, text).verdict is verdict


def stage_main_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, interrupted: bool
) -> tuple[Path, list[Command]]:
    """The `main` entry over a staged release directory, with the Mac-only checks and altool faked."""
    stage_deliver(tmp_path, monkeypatch)
    directory = tmp_path / "repo/gui/desktop/src-tauri/target/ios-release/2026.1114.153045"
    ipa = directory / "2026.1114.153045.ipa"
    ipa.write_bytes(b"the ipa")
    sha256 = record_module.sha256_file(ipa)
    record = make_record(ipa_sha256=sha256, ipa_name=ipa.name)
    if interrupted:
        record.uploads.append({"ipa_sha256": sha256, "started_at": "t", "outcome": None})
    record_module.write_record(directory, record)
    return directory, fake_apple(monkeypatch, directory)


@pytest.mark.parametrize(
    ("interrupted", "flags", "confirm", "code", "sent"),
    [
        (False, [], "token", 0, 1),
        (False, ["--retry-unknown-upload"], "token", 0, 1),
        (True, [], "token", GUARD_EXIT, 0),
        (True, ["--retry-unknown-upload"], "token", 0, 1),
        (False, [], "2026.1114.153045:000000000000", GUARD_EXIT, 0),
        (True, ["--retry-unknown-upload"], "2026.1114.153045:000000000000", GUARD_EXIT, 0),
    ],
    ids=[
        "fresh",
        "fresh-with-flag",
        "interrupted-without-flag",
        "interrupted-with-flag",
        "wrong-token",
        "wrong-token-with-flag",
    ],
)
def test_main_passes_the_confirm_token_and_the_retry_flag_to_the_upload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    interrupted: bool,
    flags: list[str],
    confirm: str,
    code: int,
    sent: int,
) -> None:
    directory, ran = stage_main_upload(tmp_path, monkeypatch, interrupted=interrupted)
    record = record_module.read_record(directory)
    token = record.token() if confirm == "token" else confirm
    assert ios_release.main(["upload", "--confirm", token, *flags]) == code
    assert uploads_sent(ran) == sent
    attempts = record_module.read_record(directory).uploads
    assert len(attempts) == len(record.uploads) + sent
    if sent:
        assert attempts[-1].get("retried_unknown_upload", False) is (interrupted and bool(flags))
        assert attempts[-1]["outcome"]["verdict"] == "ok"


def test_main_needs_a_confirm_token_to_upload_and_validate_never_uploads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory, ran = stage_main_upload(tmp_path, monkeypatch, interrupted=False)
    with pytest.raises(SystemExit):
        ios_release.main(["upload"])
    assert ran == []
    assert ios_release.main(["validate"]) == 0
    assert uploads_sent(ran) == 0 and any("--validate-app" in c.argv for c in ran)
    assert record_module.read_record(directory).uploads == []


TRUNCATED_OUTER = '{\n  "success-message": "ok",\n  "detail":\n{"inner": 1}\n'


@pytest.mark.parametrize(
    ("text", "found"),
    [
        (ALTOOL_OK, True),
        ("warning: slow link\n" + ALTOOL_OK, True),
        ("warning\n" + json.dumps({"a": {"b": 1}}, indent=2), True),
        (ALTOOL_OK + "\n\n", True),
        (TRUNCATED_OUTER, False),
        ("warning\n" + TRUNCATED_OUTER, False),
        ('{"a": 1}\n{"b": 2}', False),
        ("{}\n{}", False),
        ("[1]\n" + ALTOOL_OK, False),
        ("  " + ALTOOL_OK, False),
        ("{" + '"a": "' + "x" * release_run.OUTPUT_LIMIT + '"}', False),
        (REAL_LISTING, True),
        (ALTOOL_BANNER + RETRY_LINES + REAL_LISTING, True),
        (REAL_LISTING.rstrip().removesuffix("]"), False),
        (REAL_LISTING + "done\n", False),
        (REAL_LISTING + REAL_LISTING, False),
        ("{}\n" + REAL_LISTING, False),
        ("  " + REAL_LISTING, False),
        ("[" + '"a' * release_run.OUTPUT_LIMIT + '"]', False),
    ],
    ids=[
        "object",
        "warning-then-object",
        "pretty-object-with-a-nested-one",
        "trailing-blank-lines",
        "truncated-outer-with-an-inner-object-that-parses",
        "warning-then-truncated-outer",
        "two-objects",
        "two-empty-objects",
        "json-looking-line-before",
        "indented-start",
        "output-as-long-as-the-captured-tail",
        "array",
        "banner-retry-lines-then-array",
        "truncated-array",
        "array-then-text",
        "two-arrays",
        "object-line-before-an-array",
        "indented-array",
        "array-as-long-as-the-captured-tail",
    ],
)
def test_the_document_is_the_one_value_that_ends_the_output(text: str, found: bool) -> None:
    assert (release_classify.altool_value(text) is not None) is found


@pytest.mark.parametrize("flood", ["{}\n" * 32_000, "{\n" * 32_000, ('{"a":\n' * 20_000)])
def test_parsing_never_searches_the_output_for_a_start(
    monkeypatch: pytest.MonkeyPatch, flood: str
) -> None:
    attempts = []
    real = json.loads

    def counting(*args: object, **kwargs: object) -> object:
        attempts.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(json, "loads", counting)
    assert release_classify.altool_document(flood) is None
    assert release_classify.classify_upload(0, flood).verdict is Verdict.UNREACHABLE
    assert release_classify.classify_altool(0, flood).verdict is Verdict.OK
    assert release_classify.app_record_lookup(flood, "studio.sharecut.app") is Lookup.UNANSWERED
    assert len(attempts) <= 4


@pytest.mark.parametrize("text", [DEEP, HUGE_INT], ids=["deep-nesting", "huge-integer"])
@pytest.mark.parametrize("code", [0, 1])
def test_a_parser_limit_is_no_document_on_upload_validate_and_the_lookup(
    text: str, code: int
) -> None:
    assert release_classify.altool_document(text) is None
    assert release_classify.classify_upload(code, text).verdict is Verdict.UNREACHABLE
    assert release_classify.classify_altool(code, text).verdict is (
        Verdict.OK if code == 0 else Verdict.REJECTED
    )
    assert release_classify.app_record_lookup(text, "studio.sharecut.app") is Lookup.UNANSWERED


@pytest.mark.parametrize("flag", ["--validate-app", "--list-apps"])
@pytest.mark.parametrize(
    "text",
    ['{"product-errors": "boom"}', '{"product-errors": [{}]}', '{"product-errors": [null]}'],
)
def test_an_answer_with_no_message_still_prints_a_complete_sentence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag: str,
    text: str,
) -> None:
    code, _, _, _ = drive_upload(tmp_path, monkeypatch, answers={flag: (1, text)})
    out = capsys.readouterr().out
    assert code == Failure.APPLE_REJECTED.value
    assert "Apple rejected the build and gave no readable reason" in out
    assert not any(line.rstrip().endswith(":") for line in out.splitlines())


@pytest.mark.parametrize("flag", ["--validate-app", "--list-apps"])
def test_a_rejection_with_a_message_prints_the_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag: str,
) -> None:
    drive_upload(tmp_path, monkeypatch, answers={flag: (1, apple_error("Invalid Bundle"))})
    assert "Apple rejected the build: Invalid Bundle" in capsys.readouterr().out


def many_errors(count: int, message: str) -> str:
    entries = [{"code": "ITMS-90022", "message": f"{n} {message}"} for n in range(count)]
    return json.dumps({"product-errors": entries})


@pytest.mark.parametrize(
    ("text", "verdict"),
    [
        (apple_error("Invalid Bundle " + "x" * 1_000_000), "rejected"),
        (many_errors(12, "Invalid Bundle " + "y" * 500), "rejected"),
        (apple_error("401 unauthorized " + "z" * 1_000_000), "auth_failed"),
        (altool_error("Redundant Binary Upload " + "d" * 1_000_000), "apple_reports_duplicate"),
    ],
    ids=["one-long-message", "many-long-messages", "long-auth-message", "long-duplicate"],
)
def test_a_finished_answer_is_stored_with_the_same_caps_as_an_unresolved_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, verdict: str
) -> None:
    drive_upload(tmp_path, monkeypatch, answers={"--upload-app": (1, text)})
    messages = record_module.read_record(tmp_path).uploads[0]["outcome"]["messages"]
    assert 1 <= len(messages) <= 5
    assert all(len(message) <= 200 for message in messages)
    validating = tmp_path / "validate"
    validating.mkdir()
    drive_upload(validating, monkeypatch, answers={"--validate-app": (1, text)})
    stored = record_module.read_record(validating).validations[0]["messages"]
    assert len(stored) <= 5 and all(len(message) <= 200 for message in stored)


@pytest.mark.parametrize(
    "field",
    [
        {"message": "Redundant Binary Upload"},
        {"message": "x", "extra": "Redundant Binary Upload"},
        {"message": "x", "userInfo": {"anything": "already been uploaded"}},
    ],
    ids=["message", "unknown-field", "unknown-user-info-field"],
)
def test_duplicate_wording_planted_in_any_field_is_a_duplicate_even_without_an_apple_shape(
    field: dict[str, object],
) -> None:
    text = json.dumps({"product-errors": [{"code": -1, **field}]})
    assert release_classify.classify_upload(1, text).verdict is Verdict.DUPLICATE


@pytest.mark.parametrize(
    ("entry", "shaped"),
    [
        ({"message": "ITMS-90062"}, True),
        ({"message": "ITMS-1"}, True),
        ({"message": "ITMS-"}, False),
        ({"message": "ITMS-abc"}, False),
        ({"message": "xITMS-90062"}, False),
        ({"message": "ITMS-90062x"}, False),
        ({"message": "itms-90062"}, False),
        ({"code": "ITMS-90062"}, True),
        ({"userInfo": {"NSLocalizedDescription": "ITMS-90062"}}, True),
        ({"message": "Error Domain=ITunesConnectErrorDomain Code=1"}, True),
        ({"message": "Error Domain=NSURLErrorDomain Code=-1"}, False),
        ({"code": "ENTITY_ERROR"}, True),
        ({"code": "ENTITY_ERROR.ATTRIBUTE.INVALID"}, True),
        ({"code": "STATE_ERROR.FIRST_ERROR"}, True),
        ({"code": "ENTITY_ERROR "}, False),
        ({"code": " ENTITY_ERROR"}, False),
        ({"code": "ENTITY_ERRORS"}, False),
        ({"code": "ENTITY_ERROR."}, False),
        ({"code": "CONFLICTING"}, False),
        ({"code": "entity_error"}, False),
        ({"code": ["ENTITY_ERROR"]}, False),
        ({"code": 409}, False),
        ({"message": "ENTITY_ERROR"}, False),
        ({"userInfo": {"code": "ENTITY_ERROR"}}, False),
        ({"domain": "ITunesSoftwareServiceErrorDomain"}, True),
        ({"domain": "ContentDeliveryErrorDomain"}, True),
        ({"domain": "AppStoreConnectError"}, True),
        ({"domain": "NSURLErrorDomain"}, False),
        ({"domain": "MyITunesDomain"}, False),
        ({"domain": "itunes"}, False),
        ({"userInfo": {"domain": "ContentDeliveryErrorDomain"}}, True),
        ({"userInfo": {"domain": "NSPOSIXErrorDomain"}}, False),
        ({"userInfo": {"domain": ["ITunesError"]}}, False),
        ({"anything": "see ITMS-90062"}, True),
        ({}, False),
    ],
)
def test_the_apple_shape_allow_list_rows(entry: dict[str, object], shaped: bool) -> None:
    assert release_classify.apple_shaped(entry) is shaped


def key_files(tmp_path: Path) -> tuple[Path, Path, Path]:
    repo = tmp_path / "repo"
    repo.mkdir()
    keys = []
    for name in ("named.p8", "from-env.p8"):
        key = tmp_path / "keys" / name
        key.parent.mkdir(exist_ok=True)
        key.write_text("not read")
        key.chmod(0o600)
        keys.append(key)
    return repo, keys[0], keys[1]


def test_an_explicit_key_path_comes_from_the_private_file_and_the_environment_overrides_it(
    tmp_path: Path,
) -> None:
    repo, named, from_env = key_files(tmp_path)
    secrets_file = tmp_path / "ios.env"
    secrets_file.write_text(
        f"APPLE_API_KEY={KEY_ID}\nAPPLE_API_ISSUER={ISSUER}\nAPPLE_API_KEY_PATH={named}\n"
    )
    secrets_file.chmod(0o600)
    environ = {"SHARECUT_IOS_RELEASE_ENV": str(secrets_file)}
    values, problems = release_inputs.private_values(environ, repo, tmp_path)
    key, found = release_inputs.resolve_asc_key(values, tmp_path, repo)
    assert problems == [] and found == [] and key is not None
    assert key.key_path.reveal() == str(named)

    override = {**environ, "APPLE_API_KEY_PATH": str(from_env)}
    values, _ = release_inputs.private_values(override, repo, tmp_path)
    key, found = release_inputs.resolve_asc_key(values, tmp_path, repo)
    assert found == [] and key is not None and key.key_path.reveal() == str(from_env)


def test_an_explicit_key_path_from_the_environment_needs_no_private_file(tmp_path: Path) -> None:
    repo, _, from_env = key_files(tmp_path)
    environ = {
        "SHARECUT_IOS_RELEASE_ENV": str(tmp_path / "absent.env"),
        "APPLE_API_KEY": KEY_ID,
        "APPLE_API_ISSUER": ISSUER,
        "APPLE_API_KEY_PATH": str(from_env),
    }
    values, problems = release_inputs.private_values(
        environ, repo, tmp_path, release_inputs.KEY_SECRETS
    )
    key, found = release_inputs.resolve_asc_key(values, tmp_path, repo)
    assert problems == [] and found == [] and key is not None
    assert key.key_path.reveal() == str(from_env)


def test_an_explicit_key_path_that_is_missing_is_not_replaced_by_the_default(
    tmp_path: Path,
) -> None:
    repo, named, _ = key_files(tmp_path)
    default = tmp_path / ".appstoreconnect/private_keys" / f"AuthKey_{KEY_ID}.p8"
    default.parent.mkdir(parents=True)
    default.write_text("not read")
    default.chmod(0o600)
    values = {
        "APPLE_API_KEY": KEY_ID,
        "APPLE_API_ISSUER": ISSUER,
        "APPLE_API_KEY_PATH": str(named.with_name("gone.p8")),
    }
    key, found = release_inputs.resolve_asc_key(values, tmp_path, repo)
    assert key is None and [p.why for p in found] == ["the key file does not exist"]


def test_reading_a_private_file_that_is_not_there_needs_no_check_first(tmp_path: Path) -> None:
    assert release_inputs.read_private_file(tmp_path / "none.env", tmp_path) == ({}, [])


def test_a_retry_that_apple_then_rejects_leaves_the_first_attempt_open_and_the_flag_needed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, _, record, _ = drive_upload(tmp_path, monkeypatch, answers={"--upload-app": UNREACHABLE})
    code, ran, record, _ = drive_upload(
        tmp_path,
        monkeypatch,
        record=record,
        retry_unknown_upload=True,
        answers={"--upload-app": REFUSED},
    )
    assert code == Failure.APPLE_REJECTED.value and uploads_sent(ran) == 1
    first, retry = record_module.read_record(tmp_path).uploads
    assert first["outcome"] is None and retry["outcome"]["verdict"] == "rejected"
    assert retry["retried_unknown_upload"] is True
    capsys.readouterr()

    code, ran, record, _ = drive_upload(tmp_path, monkeypatch, record=record)
    assert code == GUARD_EXIT and ran == []
    assert "--retry-unknown-upload" in capsys.readouterr().out
    assert record_module.read_record(tmp_path).uploads == [first, retry]


def test_main_prints_the_success_banner_only_for_an_upload_apple_answered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    directory, _ = stage_main_upload(tmp_path, monkeypatch, interrupted=False)
    token = record_module.read_record(directory).token()
    banner = "uploaded; App Store processing usually takes 5 to 30 minutes"

    fake_apple(monkeypatch, directory, answers={"--upload-app": UNREACHABLE})
    assert ios_release.main(["upload", "--confirm", token]) == Failure.TOOL.value
    assert banner not in capsys.readouterr().out

    assert ios_release.main(["validate"]) == 0
    assert f"to upload after the owner says so: ios_release.py upload --confirm {token}" in (
        capsys.readouterr().out
    )

    fake_apple(monkeypatch, directory)
    assert ios_release.main(["upload", "--confirm", token, "--retry-unknown-upload"]) == 0
    assert banner in capsys.readouterr().out
