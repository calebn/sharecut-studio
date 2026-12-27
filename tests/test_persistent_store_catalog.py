"""``contracts/persistent-stores.json`` lists every persistent store, and the code agrees with it."""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from podcast_mcp.project.io import (
    WORKSPACE_COPY_IGNORE,
    WORKSPACE_COPY_KEEP,
    copy_relocated_workspace,
)
from podcast_mcp.services.app import ProjectWorkspace, move_episode_folder, recent_projects
from podcast_mcp.util.contracts import load_contract

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
PACKAGE = "podcast_mcp"
CONTRACT = "persistent-stores.json"
HINT = "add it to contracts/persistent-stores.json (a store row, or a not_stores row with a reason)"

DURABLE_EXTENSION = re.compile(
    r"\.(json|jsonl|yaml|yml|db|sqlite|sqlite3|lock|hash|wfpk|flac|zip|md)$"
)
FILE_NAME = re.compile(r"[\w{}*.\-]+")
ARTIFACTS_ROOTS = frozenset({"artifacts_dir", "workspace_artifacts_dir", "_artifacts_dir"})
ROW_KEYS = {
    "id",
    "scope",
    "paths",
    "owner",
    "role",
    "deletable",
    "copied_on_duplicate",
    "copied_on_move",
    "literals",
    "note",
}

Row = dict[str, Any]

pytestmark = pytest.mark.unscoped_ok


def _constant_text(node: ast.AST, names: dict[str, str]) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if isinstance(node, ast.JoinedStr):
        return "".join(_fstring_part(part, names) for part in node.values)
    return None


def _fstring_part(part: ast.expr, names: dict[str, str]) -> str:
    if isinstance(part, ast.Constant):
        return str(part.value)
    if isinstance(part, ast.FormattedValue) and isinstance(part.value, ast.Name):
        return names.get(part.value.id, "{}")
    return "{}"


def _module_names(tree: ast.Module) -> dict[str, str]:
    names: dict[str, str] = {}
    for node in tree.body:
        target = value = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign):
            target, value = node.target, node.value
        if (
            isinstance(target, ast.Name)
            and isinstance(value, ast.Constant)
            and isinstance(value.value, str)
        ):
            names[target.id] = value.value
    return names


def _call_name(node: ast.AST) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else None


def _is_file_name(text: str) -> bool:
    if not FILE_NAME.fullmatch(text) or not DURABLE_EXTENSION.search(text):
        return False
    return not (text.startswith(".") and text.count(".") == 1)


def store_names(root: Path) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """File-like string constants and first path segments under the artifacts dir.

    Both map the name to ``file:line`` sites. A file name is any string constant with a durable
    extension. A first segment is the first constant after ``artifacts_dir() /`` (or
    ``artifact(project, ...)``), with module-level string constants resolved.
    """
    files: dict[str, set[str]] = defaultdict(set)
    segments: dict[str, set[str]] = defaultdict(set)
    for path in sorted((root / PACKAGE).rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = _module_names(tree)
        rel = path.relative_to(root).as_posix()
        for node in ast.walk(tree):
            site = f"{rel}:{getattr(node, 'lineno', 0)}"
            text = _constant_text(node, names) if not isinstance(node, ast.Name) else None
            if text is not None and _is_file_name(text):
                files[text].add(site)
            first = None
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
                if _call_name(node.left) in ARTIFACTS_ROOTS:
                    first = _constant_text(node.right, names)
            elif (
                isinstance(node, ast.Call)
                and _call_name(node) == "artifact"
                and len(node.args) == 2
            ):
                first = _constant_text(node.args[1], names)
            if first:
                segments[first.split("/")[0]].add(site)
    return files, segments


def all_constants(root: Path) -> set[str]:
    found: set[str] = set()
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                found.add(node.value)
            elif isinstance(node, ast.JoinedStr):
                found.add(_constant_text(node, {}) or "")
    return found


def _file_patterns(rows: list[Row]) -> list[str]:
    return [PurePosixPath(path).name for row in rows for path in row["paths"]]


def _name_is_listed(name: str, patterns: list[str], literals: set[str]) -> bool:
    if name in literals:
        return True
    for pattern in patterns:
        if name == pattern:
            return True
        if "{}" not in name and not pattern.split(".")[0].strip("*"):
            continue
        if fnmatchcase(name, pattern):
            return True
    return False


def _segment_is_listed(segment: str, rows: list[Row]) -> bool:
    for row in rows:
        for path in row["paths"]:
            parts = PurePosixPath(path).parts
            if len(parts) < 2 or parts[0] != "artifacts":
                continue
            if fnmatchcase(segment, parts[1]) or fnmatchcase(parts[1], segment.replace("{}", "*")):
                return True
    return False


def catalog_problems(root: Path, contract: dict[str, Any]) -> list[str]:
    """What the source under *root* does that the catalog does not say, and the reverse."""
    rows: list[Row] = contract["stores"]
    ignored = {entry["literal"] for entry in contract["not_stores"]}
    patterns = _file_patterns(rows)
    literals = {literal for row in rows for literal in row["literals"]}
    files, segments = store_names(root)
    problems: list[str] = []
    for name, sites in sorted(files.items()):
        if name not in ignored and not _name_is_listed(name, patterns, literals):
            problems.append(
                f"{sorted(sites)[0]}: sidecar file name {name!r} is not cataloged; {HINT}"
            )
    for segment, sites in sorted(segments.items()):
        if _is_file_name(segment) and segment in files:
            continue
        if segment not in ignored and not _segment_is_listed(segment, rows):
            problems.append(f"{sorted(sites)[0]}: artifacts/{segment} is not cataloged; {HINT}")
    constants = all_constants(root)
    for row in rows:
        for literal in row["literals"]:
            if literal not in constants:
                problems.append(
                    f"store {row['id']!r} lists {literal!r}, which no source string says; "
                    "the store was renamed or removed, so fix or drop the row"
                )
    for literal in sorted(ignored):
        if literal not in constants:
            problems.append(f"not_stores entry {literal!r} matches no source string; drop it")
    return problems


def test_every_store_in_the_source_is_cataloged() -> None:
    assert catalog_problems(SRC, load_contract(CONTRACT)) == []


def test_catalog_rows_are_well_formed() -> None:
    contract = load_contract(CONTRACT)
    ids = [row["id"] for row in contract["stores"]]
    assert len(ids) == len(set(ids))
    for row in contract["stores"]:
        assert set(row) - {"golden_ear"} == ROW_KEYS, row["id"]
        assert row["scope"] in {"project", "host"}, row["id"]
        assert row["role"] in {"authoritative", "derived"}, row["id"]
        assert isinstance(row["deletable"], bool), row["id"]
        assert row["paths"] and row["note"].strip(), row["id"]
        assert (REPO / row["owner"]).exists(), f"{row['id']}: owner {row['owner']} does not exist"
        if row["scope"] == "host":
            assert row["copied_on_duplicate"] == row["copied_on_move"] == "n/a", row["id"]
        else:
            assert isinstance(row["copied_on_duplicate"], bool), row["id"]
            assert row["copied_on_move"] is True, row["id"]
        if not row["literals"]:
            assert not row["owner"].startswith(f"src/{PACKAGE}/"), row["id"]
    assert all(entry["reason"].strip() for entry in contract["not_stores"])


def test_catalog_scan_catches_an_unlisted_store(tmp_path: Path) -> None:
    module = tmp_path / PACKAGE / "edits" / "sneaky.py"
    module.parent.mkdir(parents=True)
    module.write_text(
        "from pathlib import Path\n"
        "NAME = 'new_cache.db'\n"
        "BUNDLE, NOTES = 'bundle.zip', 'notes.md'\n"
        "def f(project):\n"
        "    return project.artifacts_dir() / 'new_sidecar.json', project.artifacts_dir() / 'fresh_dir' / 'a.bin'\n",
        encoding="utf-8",
    )
    contract = {"stores": [], "not_stores": []}
    assert catalog_problems(tmp_path, contract) == [
        f"{PACKAGE}/edits/sneaky.py:3: sidecar file name 'bundle.zip' is not cataloged; {HINT}",
        f"{PACKAGE}/edits/sneaky.py:2: sidecar file name 'new_cache.db' is not cataloged; {HINT}",
        f"{PACKAGE}/edits/sneaky.py:5: sidecar file name 'new_sidecar.json' is not cataloged; {HINT}",
        f"{PACKAGE}/edits/sneaky.py:3: sidecar file name 'notes.md' is not cataloged; {HINT}",
        f"{PACKAGE}/edits/sneaky.py:5: artifacts/fresh_dir is not cataloged; {HINT}",
    ]


def test_catalog_scan_flags_a_stale_row(tmp_path: Path) -> None:
    (tmp_path / PACKAGE).mkdir()
    (tmp_path / PACKAGE / "mod.py").write_text("X = 'present.json'\n", encoding="utf-8")
    contract = {
        "stores": [
            {
                "id": "gone",
                "paths": ["artifacts/gone.json", "artifacts/present.json"],
                "literals": ["gone.json"],
            },
        ],
        "not_stores": [{"literal": "old.json", "reason": "scratch"}],
    }
    assert catalog_problems(tmp_path, contract) == [
        "store 'gone' lists 'gone.json', which no source string says; "
        "the store was renamed or removed, so fix or drop the row",
        "not_stores entry 'old.json' matches no source string; drop it",
    ]


def _concrete(path: str) -> str:
    return path.replace("**", "x").replace("*", "x")


def _project_rows() -> list[Row]:
    return [row for row in load_contract(CONTRACT)["stores"] if row["scope"] == "project"]


def _plant(workspace: Path, rows: list[Row]) -> dict[str, list[str]]:
    planted: dict[str, list[str]] = {}
    for row in rows:
        for path in row["paths"]:
            target = workspace / _concrete(path)
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            placeholder = (
                "[]" if row["id"] == "shares-json" else "" if target.suffix == ".db" else "{}"
            )
            target.write_text(placeholder, encoding="utf-8")
        planted[row["id"]] = [_concrete(path) for path in row["paths"]]
    return planted


def _survivors(rows: list[Row], planted: dict[str, list[str]], copy: Path) -> dict[str, bool]:
    result = {}
    for row in rows:
        present = {(copy / rel).exists() for rel in planted[row["id"]]}
        assert len(present) == 1, f"{row['id']}: its paths are not copied all together"
        result[row["id"]] = present.pop()
    return result


def test_duplicate_flags_follow_the_ignore_names() -> None:
    for row in _project_rows():
        for path in row["paths"]:
            ignored = (
                PurePosixPath(path).parts[0] in WORKSPACE_COPY_IGNORE
                and path not in WORKSPACE_COPY_KEEP
            )
            assert row["copied_on_duplicate"] is (not ignored), f"{row['id']}: {path}"


def _planted_workspace(tmp_path: Path) -> tuple[list[Row], Path, dict[str, list[str]]]:
    rows = _project_rows()
    source = ProjectWorkspace.create(tmp_path / "ep", name="ep").path
    return rows, source, _plant(source.parent, rows)


def test_copy_relocated_workspace_keeps_what_the_catalog_says(tmp_path: Path) -> None:
    rows, source, planted = _planted_workspace(tmp_path)
    dest = tmp_path / "copy"
    copy_relocated_workspace(source, dest)
    assert _survivors(rows, planted, dest) == {
        row["id"]: row["copied_on_duplicate"] for row in rows
    }


def test_duplicate_project_keeps_what_the_catalog_says(tmp_path: Path) -> None:
    rows, source, planted = _planted_workspace(tmp_path)
    copy_file, _name = recent_projects.duplicate_project(source)
    assert _survivors(rows, planted, copy_file.parent) == {
        row["id"]: row["copied_on_duplicate"] for row in rows
    }


def test_move_keeps_every_cataloged_path(tmp_path: Path) -> None:
    rows, source, planted = _planted_workspace(tmp_path)
    dest = tmp_path / "dest"
    dest.mkdir()
    move_episode_folder(source, str(dest), jobs=None, caller_client_id=None, serve=lambda _p: None)
    assert _survivors(rows, planted, dest / "ep") == {row["id"]: True for row in rows}
