"""Dry-run freeze of the desktop sidecar launcher."""

from __future__ import annotations

import base64
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from script_loader import load_script

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "build_sidecar.py"


def _load_build_sidecar():
    return load_script("build_sidecar")


def test_dry_run_emits_posix_launcher(tmp_path: Path) -> None:
    subprocess.check_call(
        [
            sys.executable,
            str(SCRIPT),
            "--dry-run",
            "--out",
            str(tmp_path),
            "--triple",
            "aarch64-apple-darwin",
        ]
    )
    launcher = tmp_path / "sharecut-sidecar-aarch64-apple-darwin"
    text = launcher.read_text(encoding="utf-8")
    assert "PODCAST_GUI_DIST" in text
    assert "python" in text
    assert "-m podcast_mcp.cli.main" in text
    assert "gui --host 127.0.0.1 --port" in text
    assert "PODCAST_SIDECAR_EPHEMERAL" in text
    assert "PODCAST_GUI_OPENAPI=0" in text
    assert '"$@"' not in text
    assert "../lib/SharecutStudio" in text
    assert "PYTHONHOME" in text
    assert "${PYTHONHOME:-}" in text
    assert ".python-home" in text
    assert "pyvenv.cfg" in text
    assert "PODCAST_MAGIC_LINK_PRINT" in text
    assert (tmp_path / "sharecut-runtime" / "web-dist").is_dir()


def test_dry_run_emits_windows_cmd(tmp_path: Path) -> None:
    subprocess.check_call(
        [
            sys.executable,
            str(SCRIPT),
            "--dry-run",
            "--out",
            str(tmp_path),
            "--triple",
            "x86_64-pc-windows-msvc",
        ]
    )
    launcher = tmp_path / "sharecut-sidecar-x86_64-pc-windows-msvc.cmd"
    text = launcher.read_text(encoding="utf-8")
    assert "PODCAST_GUI_DIST" in text
    assert "podcast_mcp.cli.main" in text
    assert "8765" in text
    assert "PODCAST_SIDECAR_EPHEMERAL" in text
    assert "PODCAST_GUI_OPENAPI=0" in text
    assert "PYTHONHOME" in text
    assert "cpython-*" in text
    assert "PODCAST_MAGIC_LINK_PRINT" in text
    assert "%*" not in text


def test_sidecar_output_names() -> None:
    mod = _load_build_sidecar()
    assert (
        mod.sidecar_output_name("aarch64-apple-darwin") == "sharecut-sidecar-aarch64-apple-darwin"
    )
    assert (
        mod.sidecar_output_name("x86_64-pc-windows-msvc")
        == "sharecut-sidecar-x86_64-pc-windows-msvc.exe"
    )
    assert (
        mod.launcher_output_name("podcast", "aarch64-apple-darwin")
        == "podcast-aarch64-apple-darwin"
    )
    assert (
        mod.launcher_output_name("podcast-mcp", "x86_64-pc-windows-msvc")
        == "podcast-mcp-x86_64-pc-windows-msvc.exe"
    )


@pytest.mark.parametrize(
    ("triple", "expected"),
    [
        ("aarch64-apple-darwin", "sharecut-sidecar-aarch64-apple-darwin"),
        ("x86_64-pc-windows-msvc", "sharecut-sidecar-x86_64-pc-windows-msvc.exe"),
    ],
)
def test_print_output_name(triple: str, expected: str) -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--triple", triple, "--print-output-name"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == expected


def test_is_macho_magic(tmp_path: Path) -> None:
    mod = _load_build_sidecar()
    script = tmp_path / "notes.txt"
    script.write_text("not macho\n", encoding="utf-8")
    assert mod.is_macho(script) is False
    macho = tmp_path / "fake.dylib"
    macho.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x00" * 16)
    assert mod.is_macho(macho) is True
    assert mod.iter_macho_files(tmp_path) == [macho]


def test_dev_stub_copies_bash_sidecar(tmp_path: Path) -> None:
    src = tmp_path / "sharecut-sidecar"
    src.write_text("#!/bin/sh\necho stub\n", encoding="utf-8")
    subprocess.check_call(
        [
            sys.executable,
            str(SCRIPT),
            "--dev-stub",
            "--out",
            str(tmp_path),
            "--triple",
            "aarch64-apple-darwin",
        ]
    )
    dest = tmp_path / "sharecut-sidecar-aarch64-apple-darwin"
    assert dest.is_file()
    for stem in ("podcast", "podcast-mcp"):
        cli = tmp_path / f"{stem}-aarch64-apple-darwin"
        assert cli.is_file()
        assert cli.stat().st_mode & 0o111
        assert "requires a frozen desktop build" in cli.read_text(encoding="utf-8")
    assert dest.read_text(encoding="utf-8") == src.read_text(encoding="utf-8")


def test_slim_python_runtime_drops_tk(tmp_path: Path) -> None:
    mod = _load_build_sidecar()
    runtime = tmp_path / "sharecut-runtime"
    tk_so = runtime / "python" / "cpython" / "lib" / "libtcl9tk9.0.so"
    tk_so.parent.mkdir(parents=True)
    tk_so.write_bytes(b"fake")
    dyn = runtime / "python" / "lib-dynload" / "_tkinter.cpython-312.so"
    dyn.parent.mkdir(parents=True)
    dyn.write_bytes(b"fake")
    pkg = runtime / "venv" / "lib" / "python3.12" / "tkinter" / "__init__.py"
    pkg.parent.mkdir(parents=True)
    pkg.write_text("pass\n", encoding="utf-8")
    keep = runtime / "venv" / "lib" / "python3.12" / "fastapi" / "__init__.py"
    keep.parent.mkdir(parents=True)
    keep.write_text("ok\n", encoding="utf-8")
    assert mod.slim_python_runtime(runtime) >= 1
    assert not tk_so.exists()
    assert not dyn.exists()
    assert not pkg.parent.exists()
    assert keep.is_file()


def test_slim_python_runtime_keeps_stdlib_threading(tmp_path: Path) -> None:
    """Do not delete stdlib threading.py when slimming Tcl thread2.* dirs.

    Windows Path.glob is case-insensitive, so ``lib/thread*`` also matches
    ``Lib/threading.py``. Place the survivor at ``lib/threading.py`` so
    case-sensitive CI exercises the same collision.
    """
    mod = _load_build_sidecar()
    runtime = tmp_path / "sharecut-runtime"
    py_lib = runtime / "python" / "cpython-3.12-windows-x86_64-none" / "lib"
    threading_py = py_lib / "threading.py"
    threading_py.parent.mkdir(parents=True)
    threading_py.write_text("# stdlib\n", encoding="utf-8")
    tcl_thread = py_lib / "thread2.8.8"
    tcl_thread.mkdir(parents=True)
    (tcl_thread / "pkgIndex.tcl").write_text("# tcl\n", encoding="utf-8")
    assert mod.slim_python_runtime(runtime) >= 1
    assert threading_py.is_file()
    assert not tcl_thread.exists()


def test_freeze_uses_gui_extras() -> None:
    mod = _load_build_sidecar()
    assert "gui" in mod.GUI_EXTRAS


def _fail(*_args, **_kwargs):
    raise AssertionError("must not be reached")


def test_packaged_build_requires_rustc_before_freeze(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mod = _load_build_sidecar()
    monkeypatch.setattr(mod.shutil, "which", lambda _name: None)
    monkeypatch.setattr(mod, "copy_web_dist", _fail)
    monkeypatch.setattr(mod, "freeze_python", _fail)

    with pytest.raises(SystemExit, match="rustc is required"):
        mod.main(["--out", str(tmp_path), "--triple", "aarch64-apple-darwin"])

    assert not (tmp_path / "sharecut-runtime" / ".freeze-complete").exists()


def test_launcher_compile_error_is_not_reported_as_missing_rustc(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mod = _load_build_sidecar()
    monkeypatch.setattr(mod.shutil, "which", lambda _name: "/usr/bin/rustc")

    def boom(cmd: list[str], **_kwargs: object) -> None:
        raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(mod.subprocess, "check_call", boom)
    with pytest.raises(SystemExit, match=r"rustc failed to compile sidecar_launcher\.rs") as exc:
        mod.compile_rust_launcher(tmp_path / "sharecut-sidecar")
    assert "required" not in str(exc.value)


@pytest.mark.parametrize("variant", ["sidecar", "podcast", "podcast_mcp"])
@pytest.mark.parametrize("test", [False, True])
@pytest.mark.parametrize("optimize", [False, True])
def test_launcher_compile_contract(
    monkeypatch, tmp_path: Path, variant: str, test: bool, optimize: bool
) -> None:
    mod = _load_build_sidecar()
    dest = tmp_path / "nested" / "launcher.exe"
    commands: list[list[str]] = []
    monkeypatch.setattr(mod, "require_rustc", lambda: "rustc")

    def compile_output(command: list[str], **_kwargs: object) -> None:
        commands.append(command)
        assert dest.parent.is_dir()
        dest.touch()

    monkeypatch.setattr(mod.subprocess, "check_call", compile_output)
    mod.compile_rust_launcher(dest, variant=variant, test=test, optimize=optimize)

    expected = ["rustc", "--edition", "2021"]
    if optimize:
        expected.extend(["-C", "opt-level=s"])
    expected.extend(["-o", str(dest), str(mod.LAUNCHER_RS)])
    if variant != "sidecar":
        expected.extend(["--cfg", f"{variant}_cli"])
    if test:
        expected.append("--test")
    assert commands == [expected]
    assert dest.is_file()


def _rustc_env(mod, monkeypatch: pytest.MonkeyPatch, dest: Path) -> dict[str, str]:
    seen: dict[str, str] = {}
    monkeypatch.setattr(mod, "require_rustc", lambda: "rustc")

    def compile_output(_command: list[str], *, env: dict[str, str]) -> None:
        seen.update(env)
        dest.touch()

    monkeypatch.setattr(mod.subprocess, "check_call", compile_output)
    mod.compile_rust_launcher(dest)
    return seen


def _keyed_profile(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, str]:
    point = (
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    )
    keys = {"prod-lease-1": base64.urlsafe_b64encode(point).rstrip(b"=").decode()}
    profile = json.loads((ROOT / "config" / "distribution.dev.json").read_text(encoding="utf-8"))
    profile["entitlement_keys"] = keys
    path = tmp_path / "distribution.json"
    path.write_text(json.dumps(profile), encoding="utf-8")
    monkeypatch.setenv("PODCAST_DISTRIBUTION_PROFILE", str(path))
    return keys


def test_launcher_compiles_in_the_distribution_profile_lease_keys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mod = _load_build_sidecar()
    keys = _keyed_profile(monkeypatch, tmp_path)
    monkeypatch.setenv(mod.LAUNCHER_KEYS_ENV, "inherited")

    env = _rustc_env(mod, monkeypatch, tmp_path / "launcher")

    assert json.loads(env[mod.LAUNCHER_KEYS_ENV]) == keys


def test_ensure_recompiles_every_launcher_with_the_profile_lease_keys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A release leg restores launchers built without the profile, then runs --ensure."""
    mod = _load_build_sidecar()
    keys = _keyed_profile(monkeypatch, tmp_path)
    triple = "x86_64-unknown-linux-gnu"
    runtime = tmp_path / mod.RUNTIME_NAME
    (runtime / "venv" / "bin").mkdir(parents=True)
    (runtime / "venv" / "bin" / "python").touch()
    (runtime / "web-dist").mkdir()
    (runtime / "web-dist" / "index.html").write_text("<html></html>", encoding="utf-8")
    mod.write_freeze_complete(runtime)
    stems = (mod.SIDECAR_STEM, "podcast", "podcast-mcp")
    launchers = [tmp_path / mod.launcher_output_name(stem, triple) for stem in stems]
    for launcher in launchers:
        launcher.write_text("prepared without the profile", encoding="utf-8")
    compiled: dict[Path, str] = {}

    def rustc(command: list[str], *, env: dict[str, str]) -> None:
        dest = Path(command[command.index("-o") + 1])
        compiled[dest] = env[mod.LAUNCHER_KEYS_ENV]
        dest.touch()

    monkeypatch.setattr(mod, "require_rustc", lambda: "rustc")
    monkeypatch.setattr(mod.subprocess, "check_call", rustc)
    for name in ("copy_web_dist", "freeze_python"):
        monkeypatch.setattr(mod, name, _fail)
    for name in ("ensure_ffmpeg_payload", "assert_ffmpeg_arnndn", "assert_runtime_has_kernels"):
        monkeypatch.setattr(mod, name, lambda *_args: None)
    monkeypatch.delenv("APPLE_SIGNING_IDENTITY", raising=False)

    assert mod.main(["--ensure", "--out", str(tmp_path), "--triple", triple]) == 0

    assert {path: json.loads(value) for path, value in compiled.items()} == dict.fromkeys(
        launchers, keys
    )


def test_launcher_env_names_match_between_python_and_rust() -> None:
    mod = _load_build_sidecar()
    rust = mod.LAUNCHER_RS.read_text(encoding="utf-8")
    host = (ROOT / "src/podcast_mcp/config/distribution.py").read_text(encoding="utf-8")

    assert re.findall(r'option_env!\("([A-Z_]+)"\)', rust) == [mod.LAUNCHER_KEYS_ENV]
    [runtime_name] = re.findall(r'const ENTITLEMENT_KEYS_ENV: &str = "([A-Z_]+)";', rust)
    assert f'"{runtime_name}"' in host


def test_launcher_compiles_without_inherited_lease_keys_when_the_profile_pins_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mod = _load_build_sidecar()
    monkeypatch.delenv("PODCAST_DISTRIBUTION_PROFILE", raising=False)
    monkeypatch.setenv(mod.LAUNCHER_KEYS_ENV, "inherited")

    env = _rustc_env(mod, monkeypatch, tmp_path / "launcher")

    assert mod.LAUNCHER_KEYS_ENV not in env


def test_launcher_compile_requires_output(monkeypatch, tmp_path: Path) -> None:
    mod = _load_build_sidecar()
    monkeypatch.setattr(mod, "require_rustc", lambda: "rustc")
    monkeypatch.setattr(mod.subprocess, "check_call", lambda _command, **_kwargs: None)

    with pytest.raises(SystemExit, match="rustc did not produce"):
        mod.compile_rust_launcher(tmp_path / "launcher")


@pytest.mark.parametrize("triple", ["x86_64-pc-windows-msvc", "x86_64-unknown-linux-gnu"])
@pytest.mark.parametrize("failure_at", [None, 1, 2, 3])
def test_check_launcher_compiles_and_runs_without_freezing(
    monkeypatch, tmp_path: Path, triple: str, failure_at: int | None
) -> None:
    mod = _load_build_sidecar()
    commands: list[list[str]] = []
    out = tmp_path / "check output"
    monkeypatch.setattr(mod, "require_rustc", lambda: "rustc")
    for name in ("copy_web_dist", "freeze_python", "ensure_ffmpeg_payload", "codesign_runtime"):
        monkeypatch.setattr(mod, name, _fail)

    def execute(command: list[str], **_kwargs: object) -> None:
        commands.append(command)
        if len(commands) == failure_at:
            raise subprocess.CalledProcessError(7, command)
        if command[0] == "rustc":
            Path(command[command.index("-o") + 1]).touch()

    monkeypatch.setattr(mod.subprocess, "check_call", execute)
    args = ["--check-launcher", "--out", str(out), "--triple", triple]
    if failure_at in (1, 2):
        with pytest.raises(SystemExit, match="rustc failed to compile"):
            mod.main(args)
    elif failure_at == 3:
        with pytest.raises(subprocess.CalledProcessError) as exc:
            mod.main(args)
        assert exc.value.returncode == 7
    else:
        assert mod.main(args) == 0

    suffix = ".exe" if "windows" in triple else ""
    expected = [
        [
            "rustc",
            "--edition",
            "2021",
            "-o",
            str(out / mod.sidecar_output_name(triple)),
            str(mod.LAUNCHER_RS),
        ],
        [
            "rustc",
            "--edition",
            "2021",
            "-o",
            str(out / f"sidecar-launcher-test{suffix}"),
            str(mod.LAUNCHER_RS),
            "--test",
        ],
        [str((out / f"sidecar-launcher-test{suffix}").resolve())],
    ]
    assert commands == expected[:failure_at]
    assert not (out / mod.RUNTIME_NAME).exists()


def test_compile_launchers_selects_three_modes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mod = _load_build_sidecar()
    commands: list[list[str]] = []
    monkeypatch.setattr(mod, "require_rustc", lambda: "/usr/bin/rustc")

    def record(cmd: list[str], **_kwargs: object) -> None:
        commands.append(cmd)
        Path(cmd[cmd.index("-o") + 1]).touch()

    monkeypatch.setattr(mod.subprocess, "check_call", record)
    mod.compile_launchers(tmp_path, "x86_64-pc-windows-msvc")
    assert [Path(cmd[cmd.index("-o") + 1]).name for cmd in commands] == [
        "sharecut-sidecar-x86_64-pc-windows-msvc.exe",
        "podcast-x86_64-pc-windows-msvc.exe",
        "podcast-mcp-x86_64-pc-windows-msvc.exe",
    ]
    assert all(cmd[1:5] == ["--edition", "2021", "-C", "opt-level=s"] for cmd in commands)
    assert "--cfg" not in commands[0]
    assert commands[1][-2:] == ["--cfg", "podcast_cli"]
    assert commands[2][-2:] == ["--cfg", "podcast_mcp_cli"]


def test_ensure_recompiles_stale_script_launcher(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mod = _load_build_sidecar()
    runtime = tmp_path / "sharecut-runtime"
    py = runtime / "venv" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text("#!/bin/sh\n", encoding="utf-8")
    mod.write_freeze_complete(runtime)
    web_dist = runtime / "web-dist"
    web_dist.mkdir()
    (web_dist / "index.html").write_text("<html></html>", encoding="utf-8")
    launcher = tmp_path / "sharecut-sidecar-aarch64-apple-darwin"
    launcher.write_text("#!/bin/sh\nexec python -m podcast_mcp.cli.main gui\n", encoding="utf-8")
    compiled: list[Path] = []
    monkeypatch.setattr(mod.shutil, "which", lambda _name: "/usr/bin/rustc")
    monkeypatch.setattr(
        mod, "compile_launchers", lambda _binaries, _triple: compiled.append(launcher)
    )
    monkeypatch.setattr(mod, "copy_web_dist", _fail)
    monkeypatch.setattr(mod, "freeze_python", _fail)
    monkeypatch.setattr(mod, "ensure_ffmpeg_payload", lambda *_a: None)
    monkeypatch.setattr(mod, "assert_ffmpeg_arnndn", lambda *_a: None)
    monkeypatch.setattr(mod, "assert_runtime_has_kernels", lambda *_a: None)

    assert mod.main(["--ensure", "--out", str(tmp_path), "--triple", "aarch64-apple-darwin"]) == 0
    assert compiled == [launcher]


def test_existing_web_dist_rejects_e2e_hooks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mod = _load_build_sidecar()
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    dist = tmp_path / "gui" / "web" / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    (assets / "app.js").write_text("window.__SHARECUT_E2E = true", encoding="utf-8")

    with pytest.raises(SystemExit, match="E2E test hook"):
        mod.ensure_web_dist(rebuild=False)

    (assets / "app.js").write_text("ordinary recording code", encoding="utf-8")
    (dist / "index.html").write_text("<script>__SHARECUT_E2E</script>", encoding="utf-8")
    with pytest.raises(SystemExit, match="E2E test hook"):
        mod.ensure_web_dist(rebuild=False)

    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    assert mod.ensure_web_dist(rebuild=False) == dist


def test_ensure_rejects_cached_e2e_web_dist(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mod = _load_build_sidecar()
    runtime = tmp_path / "sharecut-runtime"
    py = runtime / "venv" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text("#!/bin/sh\n", encoding="utf-8")
    web_dist = runtime / "web-dist"
    assets = web_dist / "assets"
    assets.mkdir(parents=True)
    (web_dist / "index.html").write_text("<html></html>", encoding="utf-8")
    (assets / "app.js").write_text("window.__recordSignalCount = 1", encoding="utf-8")
    mod.write_freeze_complete(runtime)
    monkeypatch.setattr(mod, "require_rustc", lambda: None)
    monkeypatch.setattr(mod, "compile_rust_launcher", _fail)

    with pytest.raises(SystemExit, match="E2E test hook"):
        mod.main(["--ensure", "--out", str(tmp_path), "--triple", "aarch64-apple-darwin"])


def test_extension_wheels_requires_exactly_one_top_level_wheel(tmp_path: Path) -> None:
    mod = _load_build_sidecar()
    with pytest.raises(SystemExit, match="exactly one top-level wheel"):
        mod.extension_wheels(tmp_path)
    wheel = tmp_path / "private_extension-1.0.0-py3-none-any.whl"
    wheel.write_bytes(b"wheel")
    assert mod.extension_wheels(tmp_path) == [wheel]
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "second.whl").write_bytes(b"wheel")
    with pytest.raises(SystemExit, match="exactly one top-level wheel"):
        mod.extension_wheels(tmp_path)


def test_install_extension_wheels_installs_one_and_requires_new_entry_point(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mod = _load_build_sidecar()
    first = tmp_path / "first.whl"
    first.write_bytes(b"")
    calls: list[list[str]] = []
    counts = iter((1, 2))
    monkeypatch.setattr(mod, "extension_entry_point_count", lambda _py: next(counts))
    monkeypatch.setattr(mod.subprocess, "check_call", lambda args: calls.append(args))

    mod.install_extension_wheels("uv", tmp_path / "python", tmp_path)

    assert calls == [
        [
            "uv",
            "pip",
            "install",
            "--no-deps",
            "--python",
            str(tmp_path / "python"),
            str(first),
        ]
    ]


def test_install_extension_wheels_rejects_missing_entry_point(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mod = _load_build_sidecar()
    (tmp_path / "private_extension.whl").write_bytes(b"")
    counts = iter((1, 1))
    monkeypatch.setattr(mod, "extension_entry_point_count", lambda _py: next(counts))
    monkeypatch.setattr(mod.subprocess, "check_call", lambda _args: None)

    with pytest.raises(SystemExit, match=r"did not add a podcast_mcp\.extensions entry point"):
        mod.install_extension_wheels("uv", tmp_path / "python", tmp_path)


def test_runtime_is_complete_requires_marker(tmp_path: Path) -> None:
    mod = _load_build_sidecar()
    runtime = tmp_path / "sharecut-runtime"
    py = runtime / "venv" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text("#!/bin/sh\n", encoding="utf-8")
    assert mod.runtime_is_complete(runtime, windows=False) is False
    mod.write_freeze_complete(runtime)
    assert mod.runtime_is_complete(runtime, windows=False) is True
    mod.clear_freeze_complete(runtime)
    assert mod.runtime_is_complete(runtime, windows=False) is False


def test_rust_launcher_searches_appimage_lib() -> None:
    text = (ROOT / "scripts" / "sidecar_launcher.rs").read_text(encoding="utf-8")
    shared = (ROOT / "scripts" / "sidecar_shared.rs").read_text(encoding="utf-8")
    assert "SharecutStudio" in text
    assert "lib" in text
    assert "args_os" in text
    assert '"-P"' in text
    assert "KILL_ON_JOB_CLOSE" in text
    assert "LOCALAPPDATA" in shared
    assert "0x0800_0000" in shared
    assert "current_dir" in text
    assert "PYTHONHOME" in text
    assert "cpython-" in text
    assert "mut child" in text
    assert "pyvenv.cfg" in text
    assert ".python-home" in text
    assert "PODCAST_MAGIC_LINK_PRINT" in text
    assert "PODCAST_GUI_OPENAPI" in text
    assert "PODCAST_SIDECAR_EPHEMERAL" in text
    assert "sidecar_shared" in text
    assert "detach_to_sidecar_log" in text
    assert "Stdio::null" in shared


def test_rewrite_pyvenv_cfg_windows_paths(tmp_path: Path) -> None:
    mod = _load_build_sidecar()
    runtime = tmp_path / "sharecut-runtime"
    prefix = runtime / "python" / "cpython-3.12-windows-x86_64-none"
    (prefix / "Lib" / "encodings").mkdir(parents=True)
    (prefix / "python.exe").write_bytes(b"")
    venv = runtime / "venv"
    venv.mkdir(parents=True)
    cfg = venv / "pyvenv.cfg"
    cfg.write_text(
        "home = D:\\a\\sharecut-studio\\sharecut-studio\\gui\\desktop\\binaries\\"
        "sharecut-runtime\\python\\cpython-3.12-windows-x86_64-none\n"
        "include-system-site-packages = false\n"
        "version = 3.12.0\n"
        "executable = D:\\a\\sharecut-studio\\sharecut-studio\\gui\\desktop\\binaries\\"
        "sharecut-runtime\\python\\cpython-3.12-windows-x86_64-none\\python.exe\n"
        "command = unused\n",
        encoding="utf-8",
    )
    mod.rewrite_pyvenv_cfg(runtime, prefix)
    text = cfg.read_text(encoding="utf-8")
    assert "D:\\a\\" not in text
    assert f"home = {prefix}" in text
    assert f"executable = {prefix / 'python.exe'}" in text
    assert "base-executable =" in text
    assert "include-system-site-packages = false" in text
    assert "command = unused" in text


def test_assert_frozen_interpreter_runs_smoke(tmp_path: Path) -> None:
    mod = _load_build_sidecar()
    py = tmp_path / "python"
    py.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    py.chmod(0o755)
    mod.assert_frozen_interpreter(py)


def test_managed_cpython_executable_passes_flags(monkeypatch) -> None:
    mod = _load_build_sidecar()
    seen: list[list[str]] = []

    def fake_output(argv, **kwargs):
        seen.append(list(argv))
        return "/tmp/managed/bin/python\n"

    monkeypatch.setattr(mod.subprocess, "check_output", fake_output)
    path = mod.managed_cpython_executable("uv", env={"UV_PYTHON_INSTALL_DIR": "/tmp"})
    assert path == "/tmp/managed/bin/python"
    assert seen[0][:5] == ["uv", "python", "find", "--managed-python", "--no-project"]
    assert seen[0][-1] == "3.12"
    mod = _load_build_sidecar()
    text = SCRIPT.read_text(encoding="utf-8")
    assert '"--managed-python"' in text
    assert '"--no-project"' in text
    assert "math" in mod.FREEZE_SMOKE
    assert "uvicorn" in mod.FREEZE_SMOKE


def test_freeze_refuses_an_openssl_older_than_35() -> None:
    """Post-quantum TLS for the host's tunnel needs OpenSSL 3.5 (#6557)."""
    mod = _load_build_sidecar()
    import ssl
    import subprocess
    import sys

    ok = ssl.OPENSSL_VERSION_INFO >= (3, 5)
    run = subprocess.run([sys.executable, "-c", mod.TLS_SMOKE], capture_output=True, text=True)
    assert (run.returncode == 0) is ok
    old = mod.TLS_SMOKE.replace(
        "import ssl; ", "import ssl; ssl.OPENSSL_VERSION_INFO = (3, 0, 16, 0, 0); "
    )
    refused = subprocess.run([sys.executable, "-c", old], capture_output=True, text=True)
    assert refused.returncode != 0
    assert "OpenSSL 3.5 or later" in refused.stderr


def test_bundled_cpython_prefix_skips_versionless_symlink(tmp_path: Path) -> None:
    mod = _load_build_sidecar()
    runtime = tmp_path / "sharecut-runtime"
    real = runtime / "python" / "cpython-3.12.13-macos-aarch64-none"
    (real / "lib" / "python3.12" / "encodings").mkdir(parents=True)
    alias = runtime / "python" / "cpython-3.12-macos-aarch64-none"
    alias.symlink_to(real)
    assert mod.bundled_cpython_prefix(runtime) == real


def test_write_python_home_marker(tmp_path: Path) -> None:
    mod = _load_build_sidecar()
    runtime = tmp_path / "sharecut-runtime"
    prefix = runtime / "python" / "cpython-3.12-windows-x86_64-none"
    prefix.mkdir(parents=True)
    mod.write_python_home_marker(runtime, prefix)
    marker = (runtime / mod.PYTHON_HOME_MARKER).read_text(encoding="utf-8").strip()
    assert marker == "python/cpython-3.12-windows-x86_64-none"


def test_release_workflow_has_rustc_for_compiled_launcher() -> None:
    workflow = ROOT / ".github/workflows/release-desktop-build.yml"
    yml = workflow.read_text(encoding="utf-8")
    assert "rustc --version" in yml
    assert "CARGO_HOME" in yml


def test_bundled_cpython_prefix_unix(tmp_path: Path) -> None:
    mod = _load_build_sidecar()
    runtime = tmp_path / "sharecut-runtime"
    encodings = (
        runtime
        / "python"
        / "cpython-3.12.14-linux-aarch64-gnu"
        / "lib"
        / "python3.12"
        / "encodings"
    )
    encodings.mkdir(parents=True)
    (encodings / "__init__.py").write_text("", encoding="utf-8")
    prefix = mod.bundled_cpython_prefix(runtime)
    assert prefix is not None
    assert prefix.name == "cpython-3.12.14-linux-aarch64-gnu"


def test_bundled_cpython_prefix_windows_lib(tmp_path: Path) -> None:
    mod = _load_build_sidecar()
    runtime = tmp_path / "sharecut-runtime"
    encodings = runtime / "python" / "cpython-3.12.14-windows-x86_64-none" / "Lib" / "encodings"
    encodings.mkdir(parents=True)
    (encodings / "__init__.py").write_text("", encoding="utf-8")
    prefix = mod.bundled_cpython_prefix(runtime)
    assert prefix is not None
    assert prefix.name.startswith("cpython-")


def test_bundled_cpython_prefix_missing(tmp_path: Path) -> None:
    mod = _load_build_sidecar()
    runtime = tmp_path / "sharecut-runtime"
    (runtime / "python").mkdir(parents=True)
    assert mod.bundled_cpython_prefix(runtime) is None


def test_ensure_payload_failure_clears_complete_marker(monkeypatch, tmp_path):
    mod = _load_build_sidecar()
    runtime = tmp_path / "sharecut-runtime"
    runtime.mkdir()
    mod.write_freeze_complete(runtime)
    monkeypatch.setattr(mod, "require_rustc", lambda: None)
    monkeypatch.setattr(mod, "runtime_is_complete", lambda *_a, **_k: True)
    monkeypatch.setattr(mod, "assert_production_web_dist", lambda *_a: None)

    def failure(*args):
        raise RuntimeError("FFprobe missing from payload")

    monkeypatch.setattr(mod, "ensure_ffmpeg_payload", failure)
    with pytest.raises(RuntimeError, match="FFprobe missing"):
        mod.main(["--ensure", "--out", str(tmp_path)])
    assert not (runtime / ".freeze-complete").exists()


@pytest.mark.parametrize("reuse", [False, True])
def test_payload_is_ensured_before_runtime_completion(monkeypatch, tmp_path, reuse):
    mod = _load_build_sidecar()
    order = []
    monkeypatch.setattr(mod, "require_rustc", lambda: None)
    monkeypatch.setattr(mod, "runtime_is_complete", lambda *_a, **_k: reuse)
    monkeypatch.setattr(mod, "assert_production_web_dist", lambda *_a: None)
    monkeypatch.setattr(mod, "copy_web_dist", lambda *_a, **_k: order.append("web"))
    monkeypatch.setattr(mod, "freeze_python", lambda *_a, **_k: order.append("python"))
    monkeypatch.setattr(mod, "compile_launchers", lambda *_a: order.append("launchers"))
    monkeypatch.setattr(mod, "ensure_ffmpeg_payload", lambda *_a: order.append("pair"))
    monkeypatch.setattr(mod, "assert_ffmpeg_arnndn", lambda *_a: None)
    monkeypatch.setattr(mod, "assert_runtime_has_kernels", lambda *_a: None)
    monkeypatch.setattr(mod, "write_freeze_complete", lambda *_a: order.append("complete"))
    assert mod.main(["--ensure", "--out", str(tmp_path)]) == 0
    assert order == (
        ["pair", "launchers", "complete"]
        if reuse
        else ["web", "python", "pair", "launchers", "complete"]
    )


def test_sidecar_uses_prebuilt_owner_with_standard_python(monkeypatch, tmp_path):
    mod = _load_build_sidecar()
    calls = []
    monkeypatch.setattr(mod.subprocess, "run", lambda argv, **kwargs: calls.append((argv, kwargs)))
    mod.ensure_ffmpeg_payload(tmp_path, "x86_64-pc-windows-msvc")
    argv, options = calls[0]
    assert argv == [
        sys.executable,
        str(ROOT / "scripts/ffmpeg_payload.py"),
        "--output",
        str(tmp_path / "ffmpeg"),
        "--target",
        "x86_64-pc-windows-msvc",
    ]
    assert "env" not in options
    assert options["check"] is True


@pytest.mark.parametrize("mode", ["fresh", "ensure", "repair"])
def test_sidecar_lifecycle_acquires_the_same_prebuilt_pair(monkeypatch, tmp_path, mode):
    mod = _load_build_sidecar()
    calls = []
    (tmp_path / "sharecut-runtime").mkdir()
    monkeypatch.delenv("APPLE_SIGNING_IDENTITY", raising=False)
    monkeypatch.setattr(mod, "require_rustc", lambda: None)
    monkeypatch.setattr(mod, "runtime_is_complete", lambda *_a, **_k: mode == "ensure")
    monkeypatch.setattr(mod, "assert_production_web_dist", lambda *_a: None)
    monkeypatch.setattr(mod, "copy_web_dist", lambda *_a, **_k: None)
    monkeypatch.setattr(mod, "freeze_python", lambda *_a, **_k: None)
    monkeypatch.setattr(mod, "compile_launchers", lambda *_a: None)
    monkeypatch.setattr(mod, "stage_owner_cdn", lambda: None)
    monkeypatch.setattr(mod, "assert_ffmpeg_arnndn", lambda *_a: None)
    monkeypatch.setattr(mod, "assert_runtime_has_kernels", lambda *_a: None)
    monkeypatch.setattr(mod, "unstage_owner_cdn", lambda: None)
    monkeypatch.setattr(mod.subprocess, "run", lambda argv, **kwargs: calls.append(argv))
    args = ["--out", str(tmp_path), "--triple", "x86_64-pc-windows-msvc"]
    if mode != "fresh":
        args.append("--ensure")
    assert mod.main(args) == 0
    assert calls == [
        [
            sys.executable,
            str(ROOT / "scripts/ffmpeg_payload.py"),
            "--output",
            str(tmp_path / "sharecut-runtime/ffmpeg"),
            "--target",
            "x86_64-pc-windows-msvc",
        ]
    ]
    assert (tmp_path / "sharecut-runtime/.freeze-complete").exists()


def test_codesign_only_admits_pair_before_signing_and_clears_marker_on_failure(
    monkeypatch, tmp_path
):
    mod = _load_build_sidecar()
    runtime = tmp_path / "sharecut-runtime"
    runtime.mkdir()
    mod.write_freeze_complete(runtime)
    monkeypatch.setenv("APPLE_SIGNING_IDENTITY", "Developer ID fixture")
    order = []
    monkeypatch.setattr(mod, "ensure_ffmpeg_payload", lambda *_: order.append("admitted"))
    monkeypatch.setattr(mod, "codesign_runtime", lambda *_: order.append("runtime-signed"))

    def failed_sign(*_):
        order.append("pair-sign-failed")
        raise RuntimeError("signature failed")

    monkeypatch.setattr(mod, "sign_ffmpeg_payload", failed_sign)
    with pytest.raises(RuntimeError, match="signature failed"):
        mod.main(["--codesign-only", "--out", str(tmp_path), "--triple", "aarch64-apple-darwin"])
    assert order == ["admitted", "runtime-signed", "pair-sign-failed"]
    assert not (runtime / ".freeze-complete").exists()


def test_runtime_signing_leaves_the_ffmpeg_pair_to_the_importer(monkeypatch, tmp_path):
    mod = _load_build_sidecar()
    runtime = tmp_path / "sharecut-runtime"
    pair = runtime / "ffmpeg/bin/ffmpeg"
    other = runtime / "python/lib/module.so"
    for path in (pair, other):
        path.parent.mkdir(parents=True)
        path.write_bytes(b"\xcf\xfa\xed\xfe")
    signed = []
    monkeypatch.setattr(mod.subprocess, "check_call", lambda argv: signed.append(argv[-1]))

    assert mod.codesign_runtime(runtime, "Developer ID fixture") == 1
    assert signed == [str(other)]


def test_sidecar_forwards_only_selected_prebuilt_inputs(monkeypatch, tmp_path):
    mod = _load_build_sidecar()
    monkeypatch.setenv("PODCAST_FFMPEG_CATALOG", str(tmp_path / "catalog.json"))
    monkeypatch.setenv("PODCAST_FFMPEG_ARCHIVE", str(tmp_path / "payload.tar.xz"))
    calls = []
    monkeypatch.setattr(mod.subprocess, "run", lambda argv, **kwargs: calls.append(argv))
    mod.ensure_ffmpeg_payload(tmp_path, "aarch64-apple-darwin")
    assert calls[0][-4:] == [
        "--catalog",
        str(tmp_path / "catalog.json"),
        "--archive",
        str(tmp_path / "payload.tar.xz"),
    ]
    mod.sign_ffmpeg_payload(tmp_path, "Developer ID fixture", "aarch64-apple-darwin")
    assert calls[1][-4:] == [
        "--catalog",
        str(tmp_path / "catalog.json"),
        "--sign-identity",
        "Developer ID fixture",
    ]
    assert "--archive" not in calls[1]


def test_freeze_smoke_requires_packaged_defaults(tmp_path: Path) -> None:
    """The frozen runtime must carry ``podcast_mcp/defaults``; without it defaults read ``{}`` (#1905)."""
    mod = _load_build_sidecar()
    pkg = tmp_path / "podcast_mcp"
    (pkg / "config").mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "config" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "config" / "defaults.py").write_text(
        "from pathlib import Path\n"
        "def defaults_dir():\n    return Path(__file__).resolve().parents[1] / 'defaults'\n"
        "def bundled_defaults():\n"
        "    f = defaults_dir() / 'pipeline.yaml'\n"
        "    return {'tighten': {'x': 1}} if f.is_file() else {}\n",
        encoding="utf-8",
    )
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    cmd = [sys.executable, "-c", mod.DEFAULTS_SMOKE]
    assert subprocess.run(cmd, env=env, capture_output=True).returncode != 0
    (pkg / "defaults").mkdir()
    (pkg / "defaults" / "pipeline.yaml").write_text("tighten: {x: 1}\n", encoding="utf-8")
    assert subprocess.run(cmd, env=env, capture_output=True).returncode == 0


def test_kernel_smoke_fails_a_runtime_without_the_compiled_kernels() -> None:
    mod = _load_build_sidecar()
    hidden = "import sys; sys.modules['podcast_mcp.engines._debleed_ckernels'] = None; "
    result = subprocess.run(
        [sys.executable, "-c", hidden + mod.KERNEL_SMOKE], capture_output=True, text=True
    )
    assert result.returncode != 0
    assert "de-bleed kernels: numpy (not built)" in result.stdout


_LOCK_TEXT = """
version = 1

[[package]]
name = "click"
version = "8.4.2"

[[package]]
name = "typer"
version = "0.28.0"
"""


def test_macos_freeze_bytecode_survives_file_copy(tmp_path: Path) -> None:
    from importlib.util import cache_from_source

    runtime = tmp_path / "frozen runtime"
    prefix = runtime / "python" / "cpython-3.12"
    for lib in (prefix / "lib", runtime / "venv" / "lib"):
        lib.mkdir(parents=True)
        source = lib / "example.py"
        source.write_text("VALUE = 42\n", encoding="utf-8")
        os.utime(source, (1_700_000_000, 1_700_000_000))

    _load_build_sidecar().compile_macos_bytecode(runtime, prefix, Path(sys.executable))

    for lib in (prefix / "lib", runtime / "venv" / "lib"):
        installed = tmp_path / lib.relative_to(runtime)
        shutil.copytree(lib, installed, copy_function=shutil.copyfile)
        source = installed / "example.py"
        pyc = Path(cache_from_source(str(source)))
        assert pyc.is_file()
        result = subprocess.run(
            [sys.executable, "-E", "-B", "-v", "-c", "from example import VALUE; print(VALUE)"],
            cwd=installed,
            capture_output=True,
            check=True,
            text=True,
        )
        assert result.stdout.strip() == "42"
        assert f"code object from {str(pyc.resolve())!r}" in result.stderr


def test_freeze_python_installs_locked_requirements_before_project(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mod = _load_build_sidecar()
    calls: list[list[str]] = []
    monkeypatch.setattr(mod, "_uv", lambda: "uv")
    monkeypatch.setattr(mod, "managed_cpython_executable", lambda _uv, env: "python")
    monkeypatch.setattr(mod, "assert_frozen_matches_lock", lambda _py: calls.append(["lock"]))
    monkeypatch.setattr(mod, "slim_python_runtime", lambda _runtime: 0)
    monkeypatch.setattr(mod, "bundled_cpython_prefix", lambda _runtime: tmp_path)
    monkeypatch.setattr(mod, "rewrite_pyvenv_cfg", lambda *_a: None)
    monkeypatch.setattr(mod, "write_python_home_marker", lambda *_a: None)
    monkeypatch.setattr(mod, "assert_frozen_interpreter", lambda _py: None)
    monkeypatch.setattr(mod.subprocess, "check_call", lambda args, **_k: calls.append(list(args)))

    mod.freeze_python(tmp_path / "runtime")

    installs = [c for c in calls if c[:3] == ["uv", "pip", "install"]]
    assert len(installs) == 2
    assert "-r" in installs[0]
    assert "--no-deps" not in installs[0]
    assert installs[1][-2:] == ["--no-deps", str(mod.ROOT)]
    assert "--build-constraints" in installs[1]
    export = next(c for c in calls if c[:2] == ["uv", "export"])
    assert "--locked" in export
    assert calls.index(export) < calls.index(installs[0]) < calls.index(installs[1])
    assert calls.index(installs[1]) < calls.index(["lock"])
    assert not any(c[-1] == f"{mod.ROOT}[gui]" for c in calls)


def test_assert_frozen_matches_lock_accepts_locked_versions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mod = _load_build_sidecar()
    lock = tmp_path / "uv.lock"
    lock.write_text(_LOCK_TEXT, encoding="utf-8")
    monkeypatch.setattr(
        mod, "installed_versions", lambda _py, _names: {"typer": "0.28.0", "click": "8.4.2"}
    )
    mod.assert_frozen_matches_lock(tmp_path / "python", lock)


def test_assert_frozen_matches_lock_rejects_drift(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mod = _load_build_sidecar()
    lock = tmp_path / "uv.lock"
    lock.write_text(_LOCK_TEXT, encoding="utf-8")
    monkeypatch.setattr(
        mod, "installed_versions", lambda _py, _names: {"typer": "0.29.1", "click": "8.4.2"}
    )
    with pytest.raises(SystemExit, match=r"typer 0\.29\.1 \(uv\.lock: 0\.28\.0\)"):
        mod.assert_frozen_matches_lock(tmp_path / "python", lock)


def test_locked_versions_reads_uv_lock() -> None:
    mod = _load_build_sidecar()
    assert mod.locked_versions(_LOCK_TEXT, ("typer", "absent")) == {
        "typer": {"0.28.0"},
        "absent": set(),
    }


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv not installed")
def test_uv_export_of_real_lock_pins_locked_typer(tmp_path: Path) -> None:
    mod = _load_build_sidecar()
    out = tmp_path / "requirements.txt"
    subprocess.check_call(
        [
            "uv",
            "export",
            "--locked",
            "--no-dev",
            *(argument for extra in mod.GUI_EXTRAS for argument in ("--extra", extra)),
            "--no-emit-project",
            "--no-hashes",
            "-o",
            str(out),
        ],
        cwd=ROOT,
    )
    (typer_version,) = mod.locked_versions((ROOT / "uv.lock").read_text(), ("typer",))["typer"]
    requirements = out.read_text(encoding="utf-8")
    assert f"typer=={typer_version}" in requirements
    (aaf_version,) = mod.locked_versions((ROOT / "uv.lock").read_text(), ("pyaaf2",))["pyaaf2"]
    assert f"pyaaf2=={aaf_version}" in requirements


def _owner_cdn_calls(monkeypatch, mod):
    calls = []
    monkeypatch.setattr(mod.subprocess, "run", lambda argv, **kwargs: calls.append(argv))
    return calls


def test_sidecar_writes_the_owner_cdn_base_only_when_one_is_set(monkeypatch):
    mod = _load_build_sidecar()
    monkeypatch.delenv("PODCAST_OWNER_CDN_BASE", raising=False)
    monkeypatch.delenv("PODCAST_REQUIRE_OWNER_CDN", raising=False)
    calls = _owner_cdn_calls(monkeypatch, mod)
    mod.stage_owner_cdn()
    assert [call[-1:] for call in calls] == [["clear"]]
    calls.clear()
    monkeypatch.setenv("PODCAST_OWNER_CDN_BASE", "https://cdn.example.test")
    mod.stage_owner_cdn()
    assert len(calls) == 1
    assert str(ROOT / "scripts/owner_cdn.py") in calls[0]
    assert calls[0][-3:] == ["write", "--base", "https://cdn.example.test"]


def test_official_sidecar_build_requires_the_generated_base(monkeypatch):
    mod = _load_build_sidecar()
    monkeypatch.setenv("PODCAST_REQUIRE_OWNER_CDN", "1")
    monkeypatch.delenv("PODCAST_OWNER_CDN_BASE", raising=False)
    calls = _owner_cdn_calls(monkeypatch, mod)
    mod.stage_owner_cdn()
    assert [call[-1] for call in calls] == ["clear", "--require"]
    calls.clear()
    monkeypatch.setenv("PODCAST_OWNER_CDN_BASE", "https://cdn.example.test")
    mod.stage_owner_cdn()
    assert [call[-3:] if "write" in call else call[-2:] for call in calls] == [
        ["write", "--base", "https://cdn.example.test"],
        ["check", "--require"],
    ]


def test_sidecar_clears_the_recorded_owner_base_after_the_wheel_is_built(monkeypatch):
    mod = _load_build_sidecar()
    calls = _owner_cdn_calls(monkeypatch, mod)
    mod.unstage_owner_cdn()
    assert [call[-2:] for call in calls] == [[str(ROOT / "scripts/owner_cdn.py"), "clear"]]


@pytest.mark.parametrize("failure", [None, "stage", "freeze"])
def test_sidecar_main_always_clears_the_recorded_owner_base(monkeypatch, tmp_path, failure):
    mod = _load_build_sidecar()
    events = []
    (tmp_path / "sharecut-runtime").mkdir()
    monkeypatch.delenv("APPLE_SIGNING_IDENTITY", raising=False)
    monkeypatch.setattr(mod, "require_rustc", lambda: None)
    monkeypatch.setattr(mod, "runtime_is_complete", lambda *_a, **_k: False)
    monkeypatch.setattr(mod, "assert_production_web_dist", lambda *_a: None)
    monkeypatch.setattr(mod, "copy_web_dist", lambda *_a, **_k: None)
    monkeypatch.setattr(mod, "ensure_ffmpeg_payload", lambda *_a, **_k: None)
    monkeypatch.setattr(mod, "assert_ffmpeg_arnndn", lambda *_a: None)
    monkeypatch.setattr(mod, "compile_launchers", lambda *_a: None)

    def stage():
        events.append("stage")
        if failure == "stage":
            raise RuntimeError("no owner base")

    def freeze(*_a, **_k):
        events.append("freeze")
        if failure == "freeze":
            raise RuntimeError("freeze failed")

    monkeypatch.setattr(mod, "stage_owner_cdn", stage)
    monkeypatch.setattr(mod, "freeze_python", freeze)
    monkeypatch.setattr(mod, "unstage_owner_cdn", lambda: events.append("unstage"))
    args = ["--out", str(tmp_path), "--triple", "x86_64-pc-windows-msvc"]
    if failure:
        with pytest.raises(RuntimeError):
            mod.main(args)
    else:
        assert mod.main(args) == 0
    expected = {
        None: ["stage", "freeze", "unstage"],
        "stage": ["stage", "unstage"],
        "freeze": ["stage", "freeze", "unstage"],
    }[failure]
    assert events == expected


# --- #1998 slice 6 (G5): model runtime smoke + packaged FFmpeg arnndn -------------------------


def test_model_runtime_smoke_names_the_model_runtime() -> None:
    mod = _load_build_sidecar()
    smoke = mod.MODEL_RUNTIME_SMOKE
    for name in ("onnxruntime", "SileroVAD", "speech_probs"):
        assert name in smoke
    # Passed as one argv item on Windows too: no double quotes, percent signs or newlines.
    assert '"' not in smoke
    assert "%" not in smoke
    assert "\n" not in smoke


def test_model_runtime_smoke_runs_in_the_repo_venv(tmp_path: Path) -> None:
    src = str(Path(__file__).resolve().parents[1] / "src")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([src, os.environ.get("PYTHONPATH", "")])}
    pytest.importorskip("onnxruntime")
    pytest.importorskip("faster_whisper")
    mod = _load_build_sidecar()
    result = subprocess.run(
        [sys.executable, "-c", mod.MODEL_RUNTIME_SMOKE],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr


def test_assert_frozen_interpreter_runs_five_checks_with_timeout_and_venv_cwd(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mod = _load_build_sidecar()
    py = tmp_path / "venv" / "bin" / "python"
    calls: list[tuple[list[str], dict]] = []
    monkeypatch.setattr(
        mod.subprocess, "check_call", lambda args, **kw: calls.append((list(args), kw))
    )
    mod.assert_frozen_interpreter(py)
    assert [args[:2] for args, _ in calls] == [[str(py), "-c"]] * 5
    assert [args[2] for args, _ in calls] == [
        mod.FREEZE_SMOKE,
        mod.TLS_SMOKE,
        mod.DEFAULTS_SMOKE,
        mod.MODEL_RUNTIME_SMOKE,
        mod.KERNEL_SMOKE,
    ]
    assert [kw.get("timeout") for _, kw in calls] == [120, 60, 120, 300, 120]
    for _args, kw in calls:
        assert Path(kw["cwd"]) == py.parent


def test_assert_frozen_interpreter_accepts_a_relative_venv_python(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mod = _load_build_sidecar()
    py = tmp_path / "venv" / "bin" / "python"
    py.parent.mkdir(parents=True)
    log = tmp_path / "argv.log"
    py.write_text(f'#!/bin/sh\necho "$1" >> "{log}"\nexit 0\n', encoding="utf-8")
    py.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    mod.assert_frozen_interpreter(Path("venv/bin/python"))
    assert log.read_text().split() == ["-c"] * 5


@pytest.mark.parametrize("relative", [False, True])
def test_assert_frozen_interpreter_runs_the_venv_symlink_not_its_target(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, relative: bool
) -> None:
    """The venv python is a symlink to the base interpreter; resolving it would skip the venv."""
    mod = _load_build_sidecar()
    target = tmp_path / "base" / "real_python.sh"
    target.parent.mkdir()
    log = tmp_path / "argv0.log"
    target.write_text(f'#!/bin/sh\necho "$0" >> "{log}"\nexit 0\n', encoding="utf-8")
    target.chmod(0o755)
    py = tmp_path / "venv" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.symlink_to(target)
    monkeypatch.chdir(tmp_path)
    mod.assert_frozen_interpreter(Path("venv/bin/python") if relative else py)
    ran = log.read_text().split()
    assert len(ran) == 5
    assert {Path(p).name for p in ran} == {"python"}
    assert {Path(p).parent.parent.name for p in ran} == {"venv"}


def test_assert_frozen_interpreter_rejects_a_python_failing_the_model_smoke(
    tmp_path: Path,
) -> None:
    mod = _load_build_sidecar()
    py = tmp_path / "python"
    py.write_text('#!/bin/sh\ncase "$2" in *SileroVAD*) exit 3;; esac\nexit 0\n', encoding="utf-8")
    py.chmod(0o755)
    with pytest.raises(subprocess.CalledProcessError) as exc:
        mod.assert_frozen_interpreter(py)
    assert exc.value.returncode == 3


def _fake_ffmpeg(runtime: Path, *, windows: bool, filters: str, code: int = 0) -> Path:
    exe = runtime / "ffmpeg" / "bin" / ("ffmpeg.exe" if windows else "ffmpeg")
    exe.parent.mkdir(parents=True)
    exe.write_text(f"#!/bin/sh\ncat <<'EOF_FILTERS'\n{filters}\nEOF_FILTERS\nexit {code}\n")
    exe.chmod(0o755)
    return exe


_FILTERS_WITH_ARNNDN = (
    "Filters:\n"
    "  T.. = Timeline support\n"
    " ... anull             A->A       Pass the source unchanged to the output.\n"
    " ... arnndn            A->A       Reduce noise from speech using Recurrent Neural Networks.\n"
)
_FILTERS_WITHOUT_ARNNDN = (
    "Filters:\n"
    " ... anull             A->A       Pass the source unchanged to the output.\n"
    " ... loudnorm          A->A       EBU R128 loudness normalization\n"
)


@pytest.mark.parametrize("windows", [False, True])
def test_assert_ffmpeg_arnndn_accepts_a_payload_listing_arnndn(tmp_path: Path, windows: bool):
    mod = _load_build_sidecar()
    _fake_ffmpeg(tmp_path, windows=windows, filters=_FILTERS_WITH_ARNNDN)
    mod.assert_ffmpeg_arnndn(tmp_path, windows)


@pytest.mark.parametrize("windows", [False, True])
def test_assert_ffmpeg_arnndn_rejects_a_payload_without_arnndn(tmp_path: Path, windows: bool):
    mod = _load_build_sidecar()
    _fake_ffmpeg(tmp_path, windows=windows, filters=_FILTERS_WITHOUT_ARNNDN)
    with pytest.raises(SystemExit, match="arnndn"):
        mod.assert_ffmpeg_arnndn(tmp_path, windows)


def test_assert_ffmpeg_arnndn_ignores_arnndn_in_a_description(tmp_path: Path):
    mod = _load_build_sidecar()
    _fake_ffmpeg(
        tmp_path,
        windows=False,
        filters=(
            " ... anull            A->A       not the arnndn filter, just mentioning it\n"
            " ... loudnorm         A->A       arnndn arnndn arnndn is only described here\n"
        ),
    )
    with pytest.raises(SystemExit, match="arnndn"):
        mod.assert_ffmpeg_arnndn(tmp_path, False)


def test_assert_ffmpeg_arnndn_does_not_cross_lines(tmp_path: Path):
    mod = _load_build_sidecar()
    _fake_ffmpeg(tmp_path, windows=False, filters="onetoken\narnndn A->A noise\n")
    with pytest.raises(SystemExit, match="arnndn"):
        mod.assert_ffmpeg_arnndn(tmp_path, False)


def test_assert_ffmpeg_arnndn_fails_clearly_when_ffmpeg_exits_nonzero(tmp_path: Path):
    mod = _load_build_sidecar()
    _fake_ffmpeg(tmp_path, windows=False, filters=_FILTERS_WITH_ARNNDN, code=1)
    with pytest.raises(SystemExit, match="failed"):
        mod.assert_ffmpeg_arnndn(tmp_path, False)


@pytest.mark.parametrize("windows", [False, True])
def test_assert_ffmpeg_arnndn_names_a_missing_binary(tmp_path: Path, windows: bool):
    mod = _load_build_sidecar()
    name = "ffmpeg.exe" if windows else "ffmpeg"
    with pytest.raises(SystemExit) as exc:
        mod.assert_ffmpeg_arnndn(tmp_path, windows)
    message = str(exc.value)
    assert name in message
    assert "ffmpeg" in message and "missing" in message.lower()


def test_assert_ffmpeg_arnndn_against_the_real_ffmpeg(tmp_path: Path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg is not on PATH")
    listing = subprocess.run(
        [ffmpeg, "-hide_banner", "-filters"], capture_output=True, text=True, timeout=60
    ).stdout
    if " arnndn " not in listing:
        pytest.skip("this ffmpeg does not list arnndn")
    mod = _load_build_sidecar()
    exe = tmp_path / "ffmpeg" / "bin" / "ffmpeg"
    exe.parent.mkdir(parents=True)
    exe.symlink_to(ffmpeg)
    mod.assert_ffmpeg_arnndn(tmp_path, False)


def _wire_main(monkeypatch: pytest.MonkeyPatch, mod, *, reuse: bool) -> list[str]:
    order: list[str] = []
    monkeypatch.delenv("APPLE_SIGNING_IDENTITY", raising=False)
    monkeypatch.setattr(mod, "require_rustc", lambda: None)
    monkeypatch.setattr(mod, "runtime_is_complete", lambda *_a, **_k: reuse)
    monkeypatch.setattr(mod, "assert_production_web_dist", lambda *_a: None)
    monkeypatch.setattr(mod, "copy_web_dist", lambda *_a, **_k: order.append("web"))
    monkeypatch.setattr(mod, "stage_owner_cdn", lambda: None)
    monkeypatch.setattr(mod, "unstage_owner_cdn", lambda: None)
    monkeypatch.setattr(mod, "freeze_python", lambda *_a, **_k: order.append("python"))
    monkeypatch.setattr(mod, "compile_launchers", lambda *_a: order.append("launchers"))
    monkeypatch.setattr(mod, "ensure_ffmpeg_payload", lambda *_a: order.append("pair"))
    monkeypatch.setattr(
        mod, "assert_ffmpeg_arnndn", lambda *_a, **_k: order.append("arnndn"), raising=False
    )
    monkeypatch.setattr(mod, "assert_runtime_has_kernels", lambda *_a: None)
    monkeypatch.setattr(mod, "write_freeze_complete", lambda *_a: order.append("complete"))
    return order


@pytest.mark.parametrize("reuse", [False, True])
def test_main_checks_arnndn_right_after_the_payload_is_ensured(monkeypatch, tmp_path, reuse):
    mod = _load_build_sidecar()
    order = _wire_main(monkeypatch, mod, reuse=reuse)
    assert mod.main(["--ensure", "--out", str(tmp_path)]) == 0
    assert order == (
        ["pair", "arnndn", "launchers", "complete"]
        if reuse
        else ["web", "python", "pair", "arnndn", "launchers", "complete"]
    )


def test_main_passes_the_runtime_and_windows_flag_to_the_arnndn_check(monkeypatch, tmp_path):
    mod = _load_build_sidecar()
    _wire_main(monkeypatch, mod, reuse=True)
    seen: list[tuple] = []
    monkeypatch.setattr(mod, "assert_ffmpeg_arnndn", lambda *a, **_k: seen.append(a), raising=False)
    triple = "x86_64-pc-windows-msvc"
    assert mod.main(["--ensure", "--out", str(tmp_path), "--triple", triple]) == 0
    assert seen == [(tmp_path / "sharecut-runtime", True)]


def test_main_arnndn_failure_stops_before_the_runtime_is_marked_complete(monkeypatch, tmp_path):
    mod = _load_build_sidecar()
    order = _wire_main(monkeypatch, mod, reuse=True)

    def reject(*_a, **_k):
        raise SystemExit("ffmpeg payload lacks the arnndn filter")

    monkeypatch.setattr(mod, "assert_ffmpeg_arnndn", reject, raising=False)
    with pytest.raises(SystemExit, match="arnndn"):
        mod.main(["--ensure", "--out", str(tmp_path)])
    assert "complete" not in order


@pytest.mark.parametrize("mode", ["--dry-run", "--slim-only", "--codesign-only"])
def test_main_skips_the_arnndn_check_outside_the_freeze_paths(monkeypatch, tmp_path, mode):
    mod = _load_build_sidecar()
    order = _wire_main(monkeypatch, mod, reuse=False)
    monkeypatch.setattr(mod, "slim_python_runtime", lambda *_a: order.append("slim"))
    monkeypatch.setattr(mod, "codesign_runtime", lambda *_a: order.append("signed"))
    monkeypatch.setattr(mod, "sign_ffmpeg_payload", lambda *_a: order.append("pair-signed"))
    monkeypatch.setenv("APPLE_SIGNING_IDENTITY", "Developer ID fixture")
    (tmp_path / "sharecut-runtime").mkdir()
    assert mod.main([mode, "--out", str(tmp_path), "--triple", "aarch64-apple-darwin"]) == 0
    assert "arnndn" not in order


def test_the_project_install_compiles_the_kernels_whatever_the_shell_exports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_build_sidecar()
    monkeypatch.setenv("PODCAST_BUILD_KERNELS", "0")
    project_installs: list[str] = []

    def fake_check_call(command, *, env=None, **_kwargs) -> None:
        if command[-1] == str(mod.ROOT):
            project_installs.append((env or os.environ)["PODCAST_BUILD_KERNELS"])

    monkeypatch.setattr(mod.subprocess, "check_call", fake_check_call)

    mod.install_locked_project("uv", tmp_path / "python")

    assert project_installs == ["1"]


@pytest.mark.parametrize(
    "site_packages, binary",
    [
        ("venv/lib/python3.12/site-packages", "_debleed_ckernels.abi3.so"),
        ("venv/Lib/site-packages", "_debleed_ckernels.pyd"),
    ],
)
def test_a_reused_freeze_needs_the_compiled_kernels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, site_packages: str, binary: str
) -> None:
    mod = _load_build_sidecar()
    runtime = tmp_path / "sharecut-runtime"
    engines = runtime / site_packages / "podcast_mcp" / "engines"
    engines.mkdir(parents=True)
    # A pure install carries the source, which must not pass for a binary.
    (engines / "_debleed_ckernels.c").write_text("", encoding="utf-8")
    mod.write_freeze_complete(runtime)
    monkeypatch.setattr(mod, "require_rustc", lambda: None)
    monkeypatch.setattr(mod, "runtime_is_complete", lambda *_a, **_k: True)
    monkeypatch.setattr(mod, "assert_production_web_dist", lambda *_a: None)
    monkeypatch.setattr(mod, "ensure_ffmpeg_payload", lambda *_a: None)
    monkeypatch.setattr(mod, "assert_ffmpeg_arnndn", lambda *_a: None)
    monkeypatch.setattr(mod, "compile_launchers", lambda *_a: None)
    # Nothing from the reused runtime may run: the release job that signs also takes this path.
    monkeypatch.setattr(mod.subprocess, "check_call", _fail)
    monkeypatch.setattr(mod.subprocess, "check_output", _fail)
    monkeypatch.delenv("APPLE_SIGNING_IDENTITY", raising=False)
    argv = ["--ensure", "--out", str(tmp_path), "--triple", "x86_64-unknown-linux-gnu"]

    with pytest.raises(SystemExit, match="REBUILD_SIDECAR=1"):
        mod.main(argv)
    assert not mod.freeze_complete_path(runtime).exists()

    (engines / binary).write_bytes(b"")
    mod.write_freeze_complete(runtime)
    assert mod.main(argv) == 0


def _project_install(
    mod, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[dict[str, str], str]:
    seen: list[tuple[dict[str, str], str]] = []
    run = subprocess.check_call

    def check_call(cmd: list[str], **kwargs: object) -> None:
        if "build-backend" in cmd:
            run(cmd, **kwargs)  # the real export: it reads uv.lock and needs no network
        elif cmd[-1] == str(mod.ROOT):
            constraints = Path(cmd[cmd.index("--build-constraints") + 1])
            seen.append((kwargs["env"], constraints.read_text(encoding="utf-8")))

    with monkeypatch.context() as patch:
        patch.setattr(mod.subprocess, "check_call", check_call)
        mod.install_locked_project("uv", tmp_path / "python")
    ((env, constraints),) = seen
    return env, constraints


def test_the_shells_compiler_flags_do_not_reach_the_shipped_kernels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_build_sidecar()
    flags = ("CFLAGS", "CPPFLAGS", "LDFLAGS", "CL", "_CL_", "ARCHFLAGS")
    for name in flags:
        monkeypatch.setenv(name, "-march=native")
    monkeypatch.setenv("CC", "my-cc")

    env, _ = _project_install(mod, monkeypatch, tmp_path)

    assert not set(flags) & env.keys()
    assert env["CC"] == "my-cc"


def test_the_macos_kernels_are_built_for_the_apps_oldest_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_build_sidecar()
    config = json.loads(mod.TAURI_CONFIG.read_text(encoding="utf-8"))
    oldest = config["bundle"]["macOS"]["minimumSystemVersion"]
    monkeypatch.setenv("MACOSX_DEPLOYMENT_TARGET", "26.0")
    monkeypatch.setattr(mod.sys, "platform", "darwin")

    env, _ = _project_install(mod, monkeypatch, tmp_path)

    assert env["MACOSX_DEPLOYMENT_TARGET"] == oldest
    # The wheel hook tags from the same variable, so the tag follows the build.
    hook = runpy.run_path(str(ROOT / "hatch_build.py"))
    monkeypatch.setenv("MACOSX_DEPLOYMENT_TARGET", env["MACOSX_DEPLOYMENT_TARGET"])
    monkeypatch.delenv("ARCHFLAGS", raising=False)
    monkeypatch.setattr("packaging.tags.platform_tags", lambda: iter(["macosx_26_0_arm64"]))
    monkeypatch.setattr("platform.machine", lambda: "arm64")
    assert hook["_platform_tag"]() == f"macosx_{oldest.replace('.', '_')}_arm64"


def test_the_project_build_takes_only_locked_and_hashed_build_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_build_sidecar()

    _, constraints = _project_install(mod, monkeypatch, tmp_path)

    requirements = [
        line
        for line in constraints.replace("\\\n", " ").splitlines()
        if line and not line.lstrip().startswith("#")
    ]
    pins = dict(line.split()[0].split("==") for line in requirements)
    assert {"hatchling", "setuptools", "packaging", "pathspec", "pluggy"} <= pins.keys()
    locked = mod.locked_versions(mod.LOCK_FILE.read_text(encoding="utf-8"), tuple(pins))
    assert {name: {version} for name, version in pins.items()} == locked
    assert all(" --hash=sha256:" in line for line in requirements)
    # hatch_build.py pins its own setuptools; a lock bump must move both or the freeze fails.
    monkeypatch.setenv("PODCAST_BUILD_KERNELS", "1")
    hook = runpy.run_path(str(ROOT / "hatch_build.py"))["SharecutBuildHook"]
    assert hook.dependencies(None) == [f"setuptools=={pins['setuptools']}"]
