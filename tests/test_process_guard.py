from __future__ import annotations

import ast
import subprocess
from pathlib import Path

import pytest

from podcast_mcp.util import process

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
OWNER = SRC / "podcast_mcp" / "util" / "process.py"

OS_SPAWNERS = ("system", "popen", "exec", "spawn", "posix_spawn", "fork", "vfork")
ASYNCIO_SPAWNERS = ("create_subprocess_exec", "create_subprocess_shell")
PTY_SPAWNERS = ("spawn", "fork")
MULTIPROCESSING_SPAWNERS = ("Process", "Pool", "get_context", "Manager")
LOADERS = ("import_module", "__import__")
LOADER_MODULES = {"subprocess", "pty", "multiprocessing"}


def _os_spawner(name: str) -> bool:
    return name.startswith(OS_SPAWNERS)


def _loader_call_name(node: ast.Call, aliases: dict[str, set[str]]) -> str:
    func = node.func
    if (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id in aliases["importlib"]
    ):
        return func.attr
    return func.id if isinstance(func, ast.Name) else ""


def _loader_module(node: ast.Call, aliases: dict[str, set[str]]) -> str | None:
    if _loader_call_name(node, aliases) not in LOADERS:
        return None
    target_node = node.args[0] if node.args else None
    if target_node is None:
        for kw in node.keywords:
            if kw.arg == "name":
                target_node = kw.value
                break
    if isinstance(target_node, ast.Constant) and isinstance(target_node.value, str):
        return target_node.value.split(".")[0]
    return None


def _direct_module_alias(aliases: dict[str, set[str]], node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        for canonical in ("os", "posix", "asyncio", "pty", "multiprocessing", "concurrent.futures"):
            if node.id in aliases[canonical]:
                return canonical
    elif (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id in aliases["concurrent"]
        and node.attr == "futures"
    ):
        return "concurrent.futures"
    return None


def _is_spawning_attr(canonical: str | None, attr: str) -> bool:
    if canonical in {"os", "posix"}:
        return _os_spawner(attr)
    if canonical == "asyncio":
        return attr in ASYNCIO_SPAWNERS
    if canonical == "pty":
        return attr in PTY_SPAWNERS
    if canonical == "multiprocessing":
        return attr in MULTIPROCESSING_SPAWNERS
    if canonical in {"concurrent", "concurrent.futures", "concurrent.futures.process"}:
        return attr == "ProcessPoolExecutor"
    return False


def _offences(source: str) -> list[tuple[int, str]]:
    """Line and text of each way a module can reach subprocess or start a program.

    A name computed at run time is an accepted limit: this is a tripwire, not a sandbox.
    """
    tree = ast.parse(source)
    aliases: dict[str, set[str]] = {
        "os": set(),
        "posix": set(),
        "asyncio": set(),
        "importlib": set(),
        "pty": set(),
        "multiprocessing": set(),
        "concurrent": set(),
        "concurrent.futures": set(),
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname is None:
                    top = alias.name.split(".")[0]
                    if top in aliases:
                        aliases[top].add(top)
                if alias.name in aliases:
                    aliases[alias.name].add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == "concurrent":
            for alias in node.names:
                if alias.name == "futures":
                    aliases["concurrent.futures"].add(alias.asname or alias.name)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [
                (node.lineno, f"import {alias.name}")
                for alias in node.names
                if alias.name.split(".")[0] == "subprocess"
            ]
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            module = node.module or ""
            if module.split(".")[0] == "subprocess":
                found.append((node.lineno, f"from {module} import ..."))
            for alias in node.names:
                if _is_spawning_attr(module, alias.name) or (
                    module
                    in {
                        "os",
                        "posix",
                        "pty",
                        "multiprocessing",
                        "asyncio",
                        "concurrent.futures",
                        "concurrent.futures.process",
                    }
                    and alias.name == "*"
                ):
                    found.append((node.lineno, f"from {module} import {alias.name}"))
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute):
                canonical = _direct_module_alias(aliases, func.value)
                if _is_spawning_attr(canonical, func.attr):
                    found.append((node.lineno, f"{ast.unparse(func.value)}.{func.attr}(...)"))
                elif isinstance(func.value, ast.Call):
                    loaded = _loader_module(func.value, aliases)
                    if _is_spawning_attr(loaded, func.attr):
                        found.append((node.lineno, f"{loaded}.{func.attr}(...)"))
            loaded_mod = _loader_module(node, aliases)
            if loaded_mod in LOADER_MODULES:
                loader_name = _loader_call_name(node, aliases)
                found.append((node.lineno, f"{loader_name}('{loaded_mod}')"))
    return sorted(found)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("import subprocess\n", [(1, "import subprocess")]),
        ("import os, subprocess as sp\n", [(1, "import subprocess")]),
        ("from subprocess import CalledProcessError\n", [(1, "from subprocess import ...")]),
        ("import os\nos.system('x')\n", [(2, "os.system(...)")]),
        ("import os\nos.popen('x')\n", [(2, "os.popen(...)")]),
        ("import os\nos.execvp('x', [])\n", [(2, "os.execvp(...)")]),
        ("import os\nos.spawnl(0, 'x')\n", [(2, "os.spawnl(...)")]),
        ("import os\nos.posix_spawnp('x', [], {})\n", [(2, "os.posix_spawnp(...)")]),
        ("from os import system\n", [(1, "from os import system")]),
        ("import os\nos.path.join('a')\nos.getpid()\n", []),
        ("from podcast_mcp.util.process import CalledProcessError\n", []),
        ("import os as o\no.system('x')\n", [(2, "o.system(...)")]),
        ("import os as o\no.path.join('a')\n", []),
        ("from os import *\n", [(1, "from os import *")]),
        (
            "import importlib\nimportlib.import_module('subprocess')\n",
            [(2, "import_module('subprocess')")],
        ),
        (
            "from importlib import import_module\nimport_module('subprocess.x')\n",
            [(2, "import_module('subprocess')")],
        ),
        ("__import__('subprocess')\n", [(1, "__import__('subprocess')")]),
        ("import importlib\nimportlib.import_module('json')\n", []),
        (
            "import asyncio\nasyncio.create_subprocess_exec('x')\n",
            [(2, "asyncio.create_subprocess_exec(...)")],
        ),
        (
            "import asyncio as a\na.create_subprocess_shell('x')\n",
            [(2, "a.create_subprocess_shell(...)")],
        ),
        (
            "from asyncio import create_subprocess_exec\n",
            [(1, "from asyncio import create_subprocess_exec")],
        ),
        ("import asyncio\nasyncio.sleep(0)\n", []),
        ("import subprocess.x\n", [(1, "import subprocess.x")]),
        ("from subprocess.x import y\n", [(1, "from subprocess.x import ...")]),
        ("from .subprocess import z\n", []),
        ("from . import subprocess\n", []),
        ("import importlib\nimportlib.import_module()\n__import__()\n", []),
        (
            "import os\nos.system('a')\nimport subprocess\n__import__('subprocess')\n",
            [(2, "os.system(...)"), (3, "import subprocess"), (4, "__import__('subprocess')")],
        ),
        ("import os\nos.fork()\n", [(2, "os.fork(...)")]),
        ("import os\nos.forkpty()\n", [(2, "os.forkpty(...)")]),
        ("import os.path\nos.system('x')\n", [(2, "os.system(...)")]),
        ("import posix\nposix.system('x')\n", [(2, "posix.system(...)")]),
        ("from posix import system\n", [(1, "from posix import system")]),
        ("import pty\npty.spawn('sh')\n", [(2, "pty.spawn(...)")]),
        ("import pty\npty.fork()\n", [(2, "pty.fork(...)")]),
        (
            "import multiprocessing\nmultiprocessing.Process()\n",
            [(2, "multiprocessing.Process(...)")],
        ),
        (
            "import multiprocessing\nmultiprocessing.Manager()\n",
            [(2, "multiprocessing.Manager(...)")],
        ),
        (
            "import concurrent.futures\nconcurrent.futures.ProcessPoolExecutor()\n",
            [(2, "concurrent.futures.ProcessPoolExecutor(...)")],
        ),
        (
            "from concurrent import futures\nfutures.ProcessPoolExecutor()\n",
            [(2, "futures.ProcessPoolExecutor(...)")],
        ),
        (
            "from concurrent import futures\nfutures.ThreadPoolExecutor()\n",
            [],
        ),
        (
            "from concurrent.futures.process import ProcessPoolExecutor\n",
            [(1, "from concurrent.futures.process import ProcessPoolExecutor")],
        ),
        ("from concurrent.futures import *\n", [(1, "from concurrent.futures import *")]),
        ("from asyncio import *\n", [(1, "from asyncio import *")]),
        (
            "import concurrent.futures\nconcurrent.futures.ThreadPoolExecutor()\n",
            [],
        ),
        ("__import__('os').system('x')\n", [(1, "os.system(...)")]),
        ("__import__(name='subprocess')\n", [(1, "__import__('subprocess')")]),
    ],
)
def test_the_detector_finds_every_way_to_spawn(
    source: str, expected: list[tuple[int, str]]
) -> None:
    assert _offences(source) == expected


def _scan(root: Path, exempt: Path) -> tuple[list[str], set[str]]:
    """Offences under ``root`` outside ``exempt``, and relative paths that were read."""
    found = []
    scanned: set[str] = set()
    for path in sorted(root.rglob("*.py")):
        if path == exempt:
            continue
        scanned.add(path.relative_to(root).as_posix())
        found += [
            f"{path.relative_to(root)}:{line}: {what}"
            for line, what in _offences(path.read_text(encoding="utf-8"))
        ]
    return found, scanned


def test_the_scan_reports_a_planted_offender_and_passes_a_clean_tree(tmp_path: Path) -> None:
    owner = tmp_path / "pkg" / "owner.py"
    owner.parent.mkdir()
    owner.write_text("import subprocess\n", encoding="utf-8")
    (tmp_path / "pkg" / "clean.py").write_text("import os\nos.getpid()\n", encoding="utf-8")
    assert _scan(tmp_path, owner) == ([], {"pkg/clean.py"})
    deep = tmp_path / "pkg" / "deep" / "bad.py"
    deep.parent.mkdir()
    deep.write_text("import os\n\nos.system('x')\n", encoding="utf-8")
    assert _scan(tmp_path, owner) == (
        ["pkg/deep/bad.py:3: os.system(...)"],
        {"pkg/clean.py", "pkg/deep/bad.py"},
    )


def test_the_real_scan_reaches_every_package_under_src() -> None:
    found, scanned = _scan(SRC, OWNER)
    expected = {path.relative_to(SRC).as_posix() for path in SRC.rglob("*.py") if path != OWNER}
    assert {
        "podcast_mcp/util/hardware.py",
        "podcast_mcp/edits/cut_safety.py",
        "podcast_mcp/engines/render_clock.py",
        "podcast_relay/app.py",
    } <= scanned
    assert scanned == expected
    assert "podcast_mcp/util/process.py" not in scanned
    assert len(scanned) > 500
    assert found == [], "only src/podcast_mcp/util/process.py may spawn; offenders:\n" + "\n".join(
        found
    )


@pytest.mark.parametrize(
    "name", ["CalledProcessError", "SubprocessError", "CompletedProcess", "TimeoutExpired"]
)
def test_process_exports_the_subprocess_classes_themselves(name: str) -> None:
    assert getattr(process, name) is getattr(subprocess, name)
