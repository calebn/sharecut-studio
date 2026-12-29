"""The committed iOS project template and overlay carry what the embedded engine needs."""

from __future__ import annotations

import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from tests.strict_yaml import DuplicateKeyError, load_strict, load_template

from podcast_mcp.gui.routes.bundle_files import KIT_FILE_TYPE, SEGMENT_FILE_TYPE

ROOT = Path(__file__).resolve().parents[1]
TAURI = ROOT / "gui/desktop/src-tauri"
TEMPLATE = (TAURI / "ios/project.yml").read_text(encoding="utf-8")
OVERLAY = json.loads((TAURI / "tauri.ios.conf.json").read_text(encoding="utf-8"))


def test_python_xcframework_is_linked_embedded_and_signed() -> None:
    assert (
        "      - framework: ../../ios-payload/Python.xcframework\n"
        "        embed: true\n"
        "        codeSign: true\n"
        "        link: true\n"
    ) in TEMPLATE


def test_ffmpeg_xcframework_is_linked_embedded_and_signed_like_python() -> None:
    entry = (
        "      - framework: ../../ios-payload/FFmpeg.xcframework\n"
        "        embed: true\n"
        "        codeSign: true\n"
        "        link: true\n"
    )
    assert TEMPLATE.count(entry) == 1
    assert TEMPLATE.index(entry) > TEMPLATE.index("Python.xcframework\n")
    assert TEMPLATE.index(entry) < TEMPLATE.index("      - sdk: CoreGraphics.framework")


def ffmpeg_guard() -> str:
    start = TEMPLATE.index("      - script: |\n          set -eu\n")
    end = TEMPLATE.index("        name: Check FFmpeg framework\n")
    return TEMPLATE[start:end]


def test_the_ffmpeg_guard_runs_first_on_every_build_before_the_rust_build() -> None:
    guard = TEMPLATE.index("        name: Check FFmpeg framework\n")
    rust = TEMPLATE.index("        name: Build Rust Code\n")
    assert guard < rust
    assert TEMPLATE.index("preBuildScripts:") < guard
    block = TEMPLATE[guard:rust]
    assert "        basedOnDependencyAnalysis: false\n" in block
    assert TEMPLATE.count("Check FFmpeg framework") == 1


def test_the_ffmpeg_guard_asks_the_checker_about_the_sdk_being_built() -> None:
    script = ffmpeg_guard()
    assert (
        'python3 -I "$PROJECT_DIR/../../../../../scripts/ios/ffmpeg_framework.py" '
        'check --sdk "${PLATFORM_NAME:?}"'
    ) in script
    assert "build_payload.py" not in script


def test_the_ffmpeg_guard_fails_the_build_and_names_the_make_target(tmp_path: Path) -> None:
    root = tmp_path / "checkout"
    tool = root / "scripts/ios/ffmpeg_framework.py"
    tool.parent.mkdir(parents=True)
    shutil.copy(ROOT / "scripts/ios/ffmpeg_framework.py", tool)
    (root / "gui/desktop/src-tauri/ios-payload").mkdir(parents=True)
    project = root / "gui/desktop/src-tauri/gen/apple"
    project.mkdir(parents=True)
    lines = ffmpeg_guard().splitlines()[1:]
    script = "\n".join(line[10:] for line in lines) + "\n"
    result = subprocess.run(
        ["bash", "-c", script],
        env={**os.environ, "PROJECT_DIR": str(project), "PLATFORM_NAME": "iphonesimulator"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "make ios-ffmpeg-sim" in result.stderr


def test_whisper_xcframework_is_linked_embedded_and_signed_after_ffmpeg() -> None:
    entry = (
        "      - framework: ../../ios-payload/Whisper.xcframework\n"
        "        embed: true\n"
        "        codeSign: true\n"
        "        link: true\n"
    )
    assert TEMPLATE.count(entry) == 1
    assert TEMPLATE.index(entry) > TEMPLATE.index("FFmpeg.xcframework\n")
    assert TEMPLATE.index(entry) < TEMPLATE.index("      - sdk: CoreGraphics.framework")


def whisper_guard() -> str:
    start = TEMPLATE.index("      - script: |\n          set -eu\n", TEMPLATE.index("Check FFmpeg"))
    end = TEMPLATE.index("        name: Check Whisper framework\n")
    return TEMPLATE[start:end]


def test_the_whisper_guard_runs_after_the_ffmpeg_guard_and_before_the_rust_build() -> None:
    ffmpeg = TEMPLATE.index("        name: Check FFmpeg framework\n")
    whisper = TEMPLATE.index("        name: Check Whisper framework\n")
    rust = TEMPLATE.index("        name: Build Rust Code\n")
    assert ffmpeg < whisper < rust
    assert "        basedOnDependencyAnalysis: false\n" in TEMPLATE[whisper:rust]
    assert TEMPLATE.count("Check Whisper framework") == 1


def test_the_whisper_guard_asks_the_checker_about_the_whisper_framework_and_sdk() -> None:
    script = whisper_guard()
    assert (
        'python3 -I "$PROJECT_DIR/../../../../../scripts/ios/ffmpeg_framework.py" '
        '--framework whisper check --sdk "${PLATFORM_NAME:?}"'
    ) in script
    assert "build_payload.py" not in script


def test_the_whisper_guard_fails_the_build_and_names_the_make_target(tmp_path: Path) -> None:
    root = tmp_path / "checkout"
    tool = root / "scripts/ios/ffmpeg_framework.py"
    tool.parent.mkdir(parents=True)
    shutil.copy(ROOT / "scripts/ios/ffmpeg_framework.py", tool)
    (root / "gui/desktop/src-tauri/ios-payload").mkdir(parents=True)
    project = root / "gui/desktop/src-tauri/gen/apple"
    project.mkdir(parents=True)
    lines = whisper_guard().splitlines()[1:]
    script = "\n".join(line[10:] for line in lines) + "\n"
    result = subprocess.run(
        ["bash", "-c", script],
        env={**os.environ, "PROJECT_DIR": str(project), "PLATFORM_NAME": "iphoneos"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "make ios-whisper-device" in result.stderr


def test_the_payload_folder_is_a_bundle_resource_outside_gen() -> None:
    assert (
        "      - path: ../../ios-payload/app_packages\n"
        "        buildPhase: resources\n"
        "        type: folder\n"
    ) in TEMPLATE


def test_every_binary_module_becomes_a_framework_after_the_build() -> None:
    assert "install_python ../../ios-payload/Python.xcframework app_packages" in TEMPLATE
    assert TEMPLATE.count("postBuildScripts:") == 1
    assert "ENABLE_USER_SCRIPT_SANDBOXING: NO" in TEMPLATE


def test_nested_framework_plists_are_fixed_and_resigned_after_install_python() -> None:
    install = TEMPLATE.index("install_python ../../ios-payload")
    fix = TEMPLATE.index('python3 -I "$FW_TOOL" fix "$CODESIGNING_FOLDER_PATH"')
    assert install < fix < TEMPLATE.index("/usr/bin/codesign --force --sign", fix)
    assert "scripts/ios/framework_plists.py" in TEMPLATE
    assert "while IFS= read -r FW; do" in TEMPLATE
    assert "--preserve-metadata=identifier" not in TEMPLATE


def test_the_plist_lets_files_show_projects_and_loopback_work() -> None:
    for line in (
        "UIFileSharingEnabled: true",
        "LSSupportsOpeningDocumentsInPlace: true",
        "NSAllowsLocalNetworking: true",
    ):
        assert line in TEMPLATE


def test_the_template_never_names_a_team_or_certificate() -> None:
    assert "DEVELOPMENT_TEAM: {{apple.development-team}}" in TEMPLATE
    assert not re.search(r"DEVELOPMENT_TEAM:\s*[A-Z0-9]{10}\b", TEMPLATE)
    assert not re.search(r"(?<!EXPANDED_)CODE_SIGN_IDENTITY", TEMPLATE)
    assert "PROVISIONING_PROFILE" not in TEMPLATE


def test_the_overlay_has_no_sidecar_and_runs_the_payload_script() -> None:
    assert OVERLAY["bundle"]["externalBin"] is None
    assert OVERLAY["bundle"]["resources"] is None
    assert OVERLAY["bundle"]["iOS"] == {
        "minimumSystemVersion": "17.0",
        "template": "src-tauri/ios/project.yml",
    }
    assert OVERLAY["build"]["beforeBuildCommand"] == (
        "uv run --project ../.. --no-sync python ../../scripts/ios/build_payload.py --ensure"
    )
    assert "developmentTeam" not in OVERLAY["bundle"]["iOS"]


def test_the_splash_paints_one_canvas_over_the_whole_screen() -> None:
    splash = (TAURI.parent / "splash/index.html").read_text(encoding="utf-8")
    assert "viewport-fit=cover" in splash
    assert "      html {\n        background: var(--color-bg-canvas);\n      }\n" in splash
    assert "min-height: 100vh;\n        min-height: 100dvh;" in splash
    assert "max(var(--s1), env(safe-area-inset-bottom))" in splash


def test_the_retry_control_is_never_displayed_while_hidden() -> None:
    splash = (TAURI.parent / "splash/index.html").read_text(encoding="utf-8")
    assert '<a id="retry" class="retry" href="sharecut-retry:" hidden>' in splash
    style = re.search(r"<style>(.*?)</style>", splash, re.S)
    assert style is not None
    rules = re.findall(r"([^{}]+)\{([^{}]*)\}", style.group(1))
    displaying = [sel.strip() for sel, body in rules if "display:" in body and "retry" in sel]
    assert displaying == [".retry:not([hidden])"]


def test_the_simulator_script_ensures_the_payload_before_the_xcode_project_is_generated(
    tmp_path: Path,
) -> None:
    root = tmp_path / "checkout"
    script = root / "scripts/ios/ios_sim.sh"
    script.parent.mkdir(parents=True)
    shutil.copy(ROOT / "scripts/ios/ios_sim.sh", script)
    for module in ("gui/web", "gui/desktop"):
        (root / module / "node_modules").mkdir(parents=True)
    calls = tmp_path / "calls.log"
    fakes = tmp_path / "fakes"
    fakes.mkdir()
    for tool in ("uv", "npm"):
        shim = fakes / tool
        shim.write_text(f'#!/bin/sh\necho "{tool} $*" >> {calls}\necho "{fakes}"\n')
        shim.chmod(0o755)
    env = {**os.environ, "PATH": f"{fakes}{os.pathsep}{os.environ['PATH']}"}
    subprocess.run(["bash", str(script), "build"], env=env, check=True, capture_output=True)
    steps = calls.read_text().splitlines()
    ensure = next(i for i, s in enumerate(steps) if "build_payload.py --ensure" in s)
    init = next(i for i, s in enumerate(steps) if "ios init" in s)
    build = next(i for i, s in enumerate(steps) if "ios build" in s)
    assert ensure < init < build
    assert all("--sdk iphonesimulator" in s for s in steps if "build_payload.py" in s)


def test_the_simulator_script_checks_the_ffmpeg_framework_before_the_xcode_project(
    tmp_path: Path,
) -> None:
    root = tmp_path / "checkout"
    script = root / "scripts/ios/ios_sim.sh"
    script.parent.mkdir(parents=True)
    shutil.copy(ROOT / "scripts/ios/ios_sim.sh", script)
    for module in ("gui/web", "gui/desktop"):
        (root / module / "node_modules").mkdir(parents=True)
    calls = tmp_path / "calls.log"
    fakes = tmp_path / "fakes"
    fakes.mkdir()
    for tool in ("uv", "npm"):
        shim = fakes / tool
        shim.write_text(f'#!/bin/sh\necho "{tool} $*" >> {calls}\necho "{fakes}"\n')
        shim.chmod(0o755)
    env = {**os.environ, "PATH": f"{fakes}{os.pathsep}{os.environ['PATH']}"}
    subprocess.run(["bash", str(script), "build"], env=env, check=True, capture_output=True)
    steps = calls.read_text().splitlines()
    ensure = next(i for i, s in enumerate(steps) if "build_payload.py --ensure" in s)
    check = [i for i, s in enumerate(steps) if "ffmpeg_framework.py check" in s]
    init = next(i for i, s in enumerate(steps) if "ios init" in s)
    assert len(check) == 1
    assert ensure < check[0] < init
    assert steps[check[0]].endswith("ffmpeg_framework.py check --sdk iphonesimulator")
    assert "build_payload.py" not in steps[check[0]]


def test_the_simulator_script_checks_the_whisper_framework_before_the_xcode_project(
    tmp_path: Path,
) -> None:
    root = tmp_path / "checkout"
    script = root / "scripts/ios/ios_sim.sh"
    script.parent.mkdir(parents=True)
    shutil.copy(ROOT / "scripts/ios/ios_sim.sh", script)
    for module in ("gui/web", "gui/desktop"):
        (root / module / "node_modules").mkdir(parents=True)
    calls = tmp_path / "calls.log"
    fakes = tmp_path / "fakes"
    fakes.mkdir()
    for tool in ("uv", "npm"):
        shim = fakes / tool
        shim.write_text(f'#!/bin/sh\necho "{tool} $*" >> {calls}\necho "{fakes}"\n')
        shim.chmod(0o755)
    env = {**os.environ, "PATH": f"{fakes}{os.pathsep}{os.environ['PATH']}"}
    subprocess.run(["bash", str(script), "build"], env=env, check=True, capture_output=True)
    steps = calls.read_text().splitlines()
    ensure = next(i for i, s in enumerate(steps) if "build_payload.py --ensure" in s)
    check = [i for i, s in enumerate(steps) if "--framework whisper check" in s]
    init = next(i for i, s in enumerate(steps) if "ios init" in s)
    assert len(check) == 1
    assert ensure < check[0] < init
    assert steps[check[0]].endswith(
        "ffmpeg_framework.py --framework whisper check --sdk iphonesimulator"
    )


def test_a_release_build_keeps_builder_paths_out_of_the_rust_library() -> None:
    assert (
        '          if [ "${CONFIGURATION:?}" = release ]; then\n'
        '            eval "$(python3 "$PROJECT_DIR/../../../../../scripts/ios/private_paths.py" rust-env)"\n'
        "          fi\n"
    ) in TEMPLATE
    assert TEMPLATE.index("private_paths.py") < TEMPLATE.index("{{ shell-escape tauri-binary }}")


def test_an_unsigned_build_signs_the_python_frameworks_ad_hoc() -> None:
    assert (
        '          if [ -z "${EXPANDED_CODE_SIGN_IDENTITY:-}" ]; then '
        "export EXPANDED_CODE_SIGN_IDENTITY=-; fi\n"
    ) in TEMPLATE


def test_the_plist_declares_no_non_exempt_encryption_and_the_name_comes_from_the_profile() -> None:
    assert "        ITSAppUsesNonExemptEncryption: false\n" in TEMPLATE
    assert "CFBundleDisplayName" not in TEMPLATE
    assert "      PRODUCT_NAME: {{app.stylized-name}}\n" in TEMPLATE
    assert OVERLAY["bundle"]["iOS"]["minimumSystemVersion"] == "17.0"


def test_the_privacy_manifest_ships_as_a_bundle_resource() -> None:
    assert (
        "      - path: ../../ios/PrivacyInfo.xcprivacy\n        buildPhase: resources\n"
    ) in TEMPLATE


def test_the_privacy_manifest_declares_the_required_reason_apis_the_binaries_call() -> None:
    manifest = plistlib.loads((TAURI / "ios/PrivacyInfo.xcprivacy").read_bytes())
    assert manifest == {
        "NSPrivacyTracking": False,
        "NSPrivacyTrackingDomains": [],
        "NSPrivacyCollectedDataTypes": [],
        "NSPrivacyAccessedAPITypes": [
            {
                "NSPrivacyAccessedAPIType": "NSPrivacyAccessedAPICategoryFileTimestamp",
                "NSPrivacyAccessedAPITypeReasons": ["C617.1"],
            },
            {
                "NSPrivacyAccessedAPIType": "NSPrivacyAccessedAPICategorySystemBootTime",
                "NSPrivacyAccessedAPITypeReasons": ["35F9.1"],
            },
            {
                "NSPrivacyAccessedAPIType": "NSPrivacyAccessedAPICategoryDiskSpace",
                "NSPrivacyAccessedAPITypeReasons": ["E174.1"],
            },
        ],
    }


def phase_script() -> str:
    start = TEMPLATE.index("      - script: |\n          set -e\n")
    end = TEMPLATE.index("        name: Process Python libraries")
    lines = TEMPLATE[start:end].splitlines()[1:]
    return "\n".join(line[10:] for line in lines) + "\n"


def run_phase(
    tmp_path: Path,
    plists: dict[str, dict[str, object]],
    valid: set[str],
    shell: str = "bash",
):
    gen = tmp_path / "gui/desktop/src-tauri/gen/apple"
    gen.mkdir(parents=True)
    build = tmp_path / "gui/desktop/src-tauri/ios-payload/Python.xcframework/build"
    build.mkdir(parents=True)
    (build / "utils.sh").write_text("install_python() { :; }\n", encoding="utf-8")
    tool = tmp_path / "scripts/ios"
    tool.mkdir(parents=True)
    (tool / "framework_plists.py").symlink_to(ROOT / "scripts/ios/framework_plists.py")
    app = tmp_path / "ShareCut.app"
    app.mkdir()
    (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "studio.sharecut.app"}))
    for name, plist in plists.items():
        folder = app / "Frameworks" / f"{name}.framework"
        folder.mkdir(parents=True)
        (folder / name).write_bytes(b"x")
        (folder / "Info.plist").write_bytes(plistlib.dumps(plist))
    log = tmp_path / "codesign.log"
    stub = tmp_path / "codesign"
    stub.write_text(
        '#!/bin/sh\necho "$@" >> "$LOG"\n'
        'if [ "$1" = --verify ]; then\n'
        '  case "$3" in *"$VALID") exit 0;; esac\n  exit 1\nfi\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "python3").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    (shim / "python3").chmod(0o755)
    script = phase_script().replace("/usr/bin/codesign", str(stub))
    env = {
        "PATH": f"{shim}:/usr/bin:/bin",
        "PROJECT_DIR": str(gen),
        "CODESIGNING_FOLDER_PATH": str(app),
        "EXPANDED_CODE_SIGN_IDENTITY": "ID",
        "LOG": str(log),
        "VALID": "|".join(valid) or "none-valid",
    }
    result = subprocess.run(
        [shell, "-c", script], env=env, capture_output=True, text=True, check=False
    )
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return result, calls, app


def appl(name: str) -> dict[str, object]:
    return {
        "CFBundleExecutable": name,
        "CFBundleIdentifier": f"studio.sharecut.app.{name.replace('_', '-')}",
        "CFBundlePackageType": "APPL",
    }


def test_the_phase_verifies_generated_frameworks_and_resigns_only_stale_ones(
    tmp_path: Path,
) -> None:
    python: dict[str, object] = {
        "CFBundleExecutable": "Python",
        "CFBundleIdentifier": "org.python.python",
        "CFBundlePackageType": "FMWK",
    }
    result, calls, app = run_phase(
        tmp_path,
        {"mod_a": appl("mod_a"), "mod_b": appl("mod_b"), "Python": python},
        valid={"mod_b.framework"},
    )
    assert result.returncode == 0, result.stderr
    target_a = f"{app}/Frameworks/mod_a.framework"
    target_b = f"{app}/Frameworks/mod_b.framework"
    assert [c for c in calls if "--verify" in c] == [
        f"--verify --strict {target_a}",
        f"--verify --strict {target_b}",
    ]
    forced = [c for c in calls if "--force" in c]
    assert len(forced) == 1 and forced[0].endswith(f"--generate-entitlement-der {target_a}")
    assert "--preserve-metadata=entitlements,flags" in forced[0]
    assert not any("Python.framework" in c for c in calls)


def test_a_failing_fix_aborts_the_phase_before_any_codesign(tmp_path: Path) -> None:
    bad = appl("bad!name")
    result, calls, _ = run_phase(tmp_path, {"bad!name": bad, "mod_a": appl("mod_a")}, valid=set())
    assert result.returncode != 0
    assert calls == []


def test_the_phase_runs_with_errexit() -> None:
    assert phase_script().startswith("set -e\n")


def app_target_block() -> str:
    return TEMPLATE[TEMPLATE.index("targets:\n  {{app.name}}_iOS:\n") :]


def test_the_app_target_has_exactly_one_settings_mapping_with_a_base_block() -> None:
    """A second ``settings:`` key would silently replace the first: YAML keeps only the last."""
    block = app_target_block()
    assert block.count("\n    settings:\n") == 1
    assert block.count("\n      base:\n") == 1
    assert TEMPLATE.count("\n  {{app.name}}_iOS:\n") == 1
    assert TEMPLATE.count("targets:\n") == 1
    assert [line for line in TEMPLATE.splitlines() if line.startswith("settings:")] == []


def test_the_app_target_base_settings_are_exactly_these_keys_in_order() -> None:
    block = app_target_block()
    start = block.index("    settings:\n      base:\n") + len("    settings:\n      base:\n")
    end = block.index("      groups: [app]\n", start)
    keys = [line.split(":", 1)[0].strip() for line in block[start:end].splitlines()]
    assert keys == [
        "ENABLE_BITCODE",
        "ENABLE_USER_SCRIPT_SANDBOXING",
        "ARCHS",
        "VALID_ARCHS",
        "LIBRARY_SEARCH_PATHS[arch=x86_64]",
        "LIBRARY_SEARCH_PATHS[arch=arm64]",
        "ALWAYS_EMBED_SWIFT_STANDARD_LIBRARIES",
        "EXCLUDED_ARCHS[sdk=iphoneos*]",
        "EXCLUDED_ARCHS[sdk=iphonesimulator*]",
        "OTHER_LDFLAGS",
    ]
    assert block[start:end].count("        ENABLE_BITCODE: false\n") == 1
    assert "        ALWAYS_EMBED_SWIFT_STANDARD_LIBRARIES: true\n" in block[start:end]
    assert "        EXCLUDED_ARCHS[sdk=iphoneos*]: x86_64\n" in block[start:end]
    assert "        EXCLUDED_ARCHS[sdk=iphonesimulator*]: x86_64\n" in block[start:end]


def test_the_template_sets_no_dead_strip_override() -> None:
    for name in ("DEAD_CODE_STRIPPING", "STRIP_STYLE"):
        assert name not in TEMPLATE
    assert TEMPLATE.count("groups: [app]") == 2


def test_the_app_exports_its_native_ffmpeg_symbols_from_the_target_base_block() -> None:
    targets = load_template(TEMPLATE)["targets"]
    assert list(targets) == ["t_iOS"]
    base = targets["t_iOS"]["settings"]["base"]
    assert base["OTHER_LDFLAGS"] == ["$(inherited)", "-Wl,-export_dynamic"]


def test_the_template_parses_without_a_repeated_key_anywhere() -> None:
    parsed = load_template(TEMPLATE)
    assert parsed["targets"]["t_iOS"]["info"]["properties"]["CFBundleVersion"] == "t"


def test_the_loader_rejects_a_duplicate_key_the_text_tests_skip() -> None:
    dup = TEMPLATE.replace(
        '        CFBundleVersion: "{{apple.bundle-version}}"\n',
        '        CFBundleVersion: "{{apple.bundle-version}}"\n'
        '        CFBundleVersion: "{{apple.bundle-version}}"\n',
    )
    assert dup != TEMPLATE
    with pytest.raises(DuplicateKeyError, match="CFBundleVersion"):
        load_template(dup)
    with pytest.raises(DuplicateKeyError):
        load_strict("a: 1\nb:\n  c: 1\n  c: 2\n")


def test_the_loader_refuses_a_merge_key() -> None:
    with pytest.raises(yaml.YAMLError):
        load_strict("b: &b {x: 1}\nm:\n  <<: *b\n  x: 2\n")


def test_minimum_os_is_one_value_everywhere() -> None:
    from scripts.ios import bundle_checks, framework_plists

    whisper = json.loads((ROOT / "contracts/whisper-build.json").read_text(encoding="utf-8"))
    ffmpeg_script = (ROOT / "scripts/ios/build_ffmpeg.sh").read_text(encoding="utf-8")
    ffmpeg_minos = re.findall(r"^MINOS=(\S+)$", ffmpeg_script, re.MULTILINE)
    assert len(ffmpeg_minos) == 1
    assert (
        framework_plists.FRAMEWORK_MINIMUM_OS
        == bundle_checks.MINIMUM_OS
        == OVERLAY["bundle"]["iOS"]["minimumSystemVersion"]
        == whisper["minos"]
        == ffmpeg_minos[0]
        == "17.0"
    )


def test_a_framework_outside_the_app_prefix_is_rewritten_and_resigned(tmp_path: Path) -> None:
    foreign = appl("mod_a")
    foreign["CFBundleIdentifier"] = "com.other.vendor.mod-a"
    result, calls, app = run_phase(tmp_path, {"mod_a": foreign}, valid=set())
    assert result.returncode == 0, result.stderr
    assert (
        plistlib.loads((app / "Frameworks/mod_a.framework/Info.plist").read_bytes())[
            "CFBundlePackageType"
        ]
        == "FMWK"
    )
    forced = [c for c in calls if "--force" in c]
    assert len(forced) == 1 and forced[0].endswith(f"{app}/Frameworks/mod_a.framework")


def test_the_phase_signs_a_framework_whose_name_has_a_space_by_its_exact_path(
    tmp_path: Path,
) -> None:
    spaced = appl("my mod")
    spaced["CFBundleIdentifier"] = "studio.sharecut.app.my-mod"
    result, calls, app = run_phase(tmp_path, {"my mod": spaced}, valid=set(), shell="/bin/sh")
    assert result.returncode == 0, result.stderr
    target = f"{app}/Frameworks/my mod.framework"
    assert [c for c in calls if "--verify" in c] == [f"--verify --strict {target}"]
    forced = [c for c in calls if "--force" in c]
    assert len(forced) == 1 and forced[0].endswith(f"--generate-entitlement-der {target}")


def test_the_phase_runs_under_posix_sh(tmp_path: Path) -> None:
    result, calls, _ = run_phase(tmp_path, {"mod_a": appl("mod_a")}, valid=set(), shell="/bin/sh")
    assert result.returncode == 0, result.stderr
    assert len([c for c in calls if "--force" in c]) == 1


def test_phase_with_no_python_modules_calls_codesign_nothing(tmp_path: Path) -> None:
    result, calls, _ = run_phase(tmp_path, {}, valid=set(), shell="/bin/sh")
    assert result.returncode == 0, result.stderr
    assert calls == []


SEG_ID = "studio.sharecut.bundle.segment"
KIT_ID = "studio.sharecut.bundle.kit"


def _ios_props() -> dict:
    return load_template(TEMPLATE)["targets"]["t_iOS"]["info"]["properties"]


def test_the_plist_declares_one_document_type_for_the_two_own_extensions() -> None:
    props = _ios_props()
    docs = props["CFBundleDocumentTypes"]
    assert len(docs) == 1
    assert docs[0]["CFBundleTypeRole"] == "Viewer"
    assert docs[0]["LSHandlerRank"] == "Owner"
    declared = [d["UTTypeIdentifier"] for d in props["UTExportedTypeDeclarations"]]
    assert len(declared) == len(set(declared)) == 2
    assert set(declared) == set(docs[0]["LSItemContentTypes"]) == {SEG_ID, KIT_ID}
    assert len(docs[0]["LSItemContentTypes"]) == 2
    assert props["UIFileSharingEnabled"] is True
    assert props["LSSupportsOpeningDocumentsInPlace"] is True


def test_the_document_type_names_its_types_by_uti_and_not_by_file_extension() -> None:
    doc = _ios_props()["CFBundleDocumentTypes"][0]
    assert "CFBundleTypeExtensions" not in doc
    assert set(doc) == {
        "CFBundleTypeName",
        "CFBundleTypeRole",
        "LSHandlerRank",
        "LSItemContentTypes",
    }


def test_the_plist_imports_no_type_of_its_own() -> None:
    assert "UTImportedTypeDeclarations" not in _ios_props()
    assert "UTImportedTypeDeclarations" not in TEMPLATE


def test_each_exported_type_is_a_zip_with_its_own_extension_and_mime() -> None:
    decls = _ios_props()["UTExportedTypeDeclarations"]
    by_id = {d["UTTypeIdentifier"]: d for d in decls}
    for d in decls:
        assert d["UTTypeConformsTo"] == ["public.data", "public.zip-archive"]
        assert d["UTTypeDescription"].strip()
    assert by_id[SEG_ID]["UTTypeDescription"] != by_id[KIT_ID]["UTTypeDescription"]
    tags = {i: d["UTTypeTagSpecification"] for i, d in by_id.items()}
    assert {i: t["public.filename-extension"] for i, t in tags.items()} == {
        SEG_ID: ["sharecutseg"],
        KIT_ID: ["sharecutkit"],
    }
    assert {i: t["public.mime-type"] for i, t in tags.items()} == {
        SEG_ID: ["application/vnd.sharecut.segment+zip"],
        KIT_ID: ["application/vnd.sharecut.kit+zip"],
    }
    # Studio serves each exported file with the type declared here, and the web knows both.
    assert {i: t["public.mime-type"] for i, t in tags.items()} == {
        SEG_ID: [SEGMENT_FILE_TYPE],
        KIT_ID: [KIT_FILE_TYPE],
    }
    web = (ROOT / "gui/web/src/system/importSheet/classifyBundle.ts").read_text(encoding="utf-8")
    web_types = dict(re.findall(r'export const (\w+_FILE_TYPE) = "([^"]+)";', web))
    assert web_types == {"SEGMENT_FILE_TYPE": SEGMENT_FILE_TYPE, "KIT_FILE_TYPE": KIT_FILE_TYPE}
    exts = {e for t in tags.values() for e in t["public.filename-extension"]}
    rust = (TAURI / "src/open_bundle.rs").read_text(encoding="utf-8")
    match = re.search(r"const BUNDLE_EXTENSIONS: \[&str; \d+\] = \[([^\]]*)\]", rust)
    assert match
    accepted = set(re.findall(r'"([^"]+)"', match.group(1)))
    assert exts <= accepted and accepted - exts == {"zip"}


def test_the_exporters_still_build_the_declared_extensions() -> None:
    routes = ROOT / "src/podcast_mcp/gui/routes"
    seg = (routes / "segments.py").read_text(encoding="utf-8")
    kit = (routes / "kits.py").read_text(encoding="utf-8")
    assert re.search(r"""f"\{export_stem\([^)]*\)\}\.sharecutseg",""", seg)
    assert re.search(r"""f"\{export_stem\([^)]*\)\}\.sharecutkit",""", kit)
    assert ".sharecutkit" not in re.sub(r'"""[^"]*"""', "", seg)
    assert ".sharecutseg" not in re.sub(r'"""[^"]*"""', "", kit)


def test_the_document_type_blocks_use_no_handlebars() -> None:
    start = TEMPLATE.index("CFBundleDocumentTypes")
    end = TEMPLATE.index("NSAppTransportSecurity")
    assert start < end
    assert "{{" not in TEMPLATE[start:end]
    assert TEMPLATE.index("LSSupportsOpeningDocumentsInPlace") < start


def test_a_repeated_key_inside_a_declaration_is_rejected() -> None:
    bad = TEMPLATE.replace(
        "            UTTypeDescription: ShareCut segment\n",
        "            UTTypeDescription: ShareCut segment\n"
        "            UTTypeDescription: ShareCut segment\n",
    )
    assert bad != TEMPLATE
    with pytest.raises(DuplicateKeyError):
        load_template(bad)
