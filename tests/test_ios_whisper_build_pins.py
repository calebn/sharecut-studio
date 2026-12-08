"""build_whisper.sh reads every pin once and stops before CMake on a missing or bad pin or a path with whitespace."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "ios" / "build_whisper.sh"
CONTRACT = ROOT / "contracts" / "whisper-build.json"
POSIX = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX shell")


def build_probe(tmp_path: Path):
    """A copy of the script in a fake repo whose cmake is a stub that writes its arguments and stops."""
    script = tmp_path / "scripts" / "ios" / SCRIPT.name
    script.parent.mkdir(parents=True)
    shutil.copy2(SCRIPT, script)
    (tmp_path / "gui" / "desktop" / "src-tauri" / "ios" / "whisper").mkdir(parents=True)
    recipe: dict[str, Any] = json.loads(CONTRACT.read_text(encoding="utf-8"))
    recipe["patches"] = []
    pinned = recipe["sources"]["whisper"]
    source = tmp_path / "gui" / "desktop" / "src-tauri" / "ios-whisper" / "src"
    source.mkdir(parents=True)
    tree = tmp_path / "tree" / pinned["directory"]
    tree.mkdir(parents=True)
    (tree / "CMakeLists.txt").write_text("project(probe)\n", encoding="utf-8")
    archive = source / pinned["archive"]
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(tree, arcname=pinned["directory"])
    pinned["sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
    log = tmp_path / "cmake-args.txt"
    stubs = tmp_path / "tools.sh"
    stubs.write_text(f'cmake() {{ printf \'%s\\n\' "$@" > "{log}"; exit 37; }}\n', encoding="utf-8")
    contract_file = tmp_path / "contracts" / CONTRACT.name
    contract_file.parent.mkdir()

    def run(**env: str) -> tuple[subprocess.CompletedProcess[str], list[str] | None]:
        contract_file.write_text(json.dumps(recipe), encoding="utf-8")
        log.unlink(missing_ok=True)
        done = subprocess.run(
            ["bash", str(script), "host"],
            capture_output=True,
            text=True,
            env={**os.environ, "BASH_ENV": str(stubs), "SC_WHISPER_JOBS": "1", **env},
            check=False,
        )
        args = log.read_text(encoding="utf-8").splitlines() if log.exists() else None
        return done, args

    return recipe, run


@pytest.fixture
def cmake_probe(tmp_path: Path):
    return build_probe(tmp_path)


def test_every_pin_call_is_the_value_of_a_plain_assignment() -> None:
    for line in SCRIPT.read_text(encoding="utf-8").splitlines():
        if "$(pin" not in line:
            continue
        stripped = line.strip()
        assert re.match(r"[A-Za-z_]\w*=", stripped), line
        assert "=(" not in stripped, line
        assert stripped.count("$(") == stripped.count("$(pin"), line
    assert "set -f" in SCRIPT.read_text(encoding="utf-8").splitlines()


@POSIX
def test_cmake_gets_each_pinned_option_as_one_argument(cmake_probe) -> None:
    recipe, run = cmake_probe

    done, args = run()

    assert done.returncode == 37, done.stderr
    assert args is not None
    flags = recipe["cmake_configure"]
    first = args.index(flags[0])
    assert args[first : first + len(flags)] == flags


@POSIX
@pytest.mark.parametrize(
    "field",
    [
        "minos",
        "version",
        "sources.whisper.directory",
        "sources.whisper.archive",
        "cmake_configure",
        "cli_sources",
        "exports",
    ],
)
def test_the_build_stops_before_cmake_if_a_pin_is_missing(cmake_probe, field: str) -> None:
    recipe, run = cmake_probe
    *parents, leaf = field.split(".")
    node = recipe
    for key in parents:
        node = node[key]
    del node[leaf]

    done, args = run()

    assert done.returncode != 0 and done.returncode != 37
    assert args is None, "cmake ran"
    assert f"Missing Whisper build pin: {field}" in done.stderr


@POSIX
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("cmake_configure", []),
        ("cmake_configure", "-DGGML_METAL=OFF"),
        ("cmake_configure", ["-DA=ON -DB=OFF"]),
        ("cmake_configure", ["--fresh"]),
        ("cmake_configure", ["-DA=ON\n-DB=OFF"]),
        ("cli_sources", ["/etc/passwd"]),
        ("cli_sources", ["../outside.cpp"]),
        ("exports", ["main"]),
        ("version", ""),
        ("sources.whisper.directory", "a/b"),
        ("sources.whisper.directory", ".."),
        ("sources.whisper.archive", "."),
    ],
)
def test_the_build_stops_before_cmake_if_a_pin_is_bad(cmake_probe, field: str, value) -> None:
    recipe, run = cmake_probe
    *parents, leaf = field.split(".")
    node = recipe
    for key in parents:
        node = node[key]
    node[leaf] = value

    done, args = run()

    assert done.returncode != 0 and done.returncode != 37
    assert args is None, "cmake ran"
    assert f"Whisper build pin {field} must be" in done.stderr


@POSIX
def test_the_build_stops_before_cmake_on_whitespace_in_the_repo_path(tmp_path: Path) -> None:
    _, run = build_probe(tmp_path / "a b")

    done, args = run()

    assert done.returncode == 1
    assert args is None, "cmake ran"
    assert "ROOT contains whitespace" in done.stderr


@POSIX
def test_the_build_stops_before_cmake_when_the_compiler_path_holds_whitespace(
    cmake_probe,
) -> None:
    _, run = cmake_probe

    done, args = run(SC_WHISPER_CC="/opt/my tools/cc")

    assert done.returncode == 1
    assert args is None, "cmake ran"
    assert "CC starts with /opt/my, which is not a command" in done.stderr
