"""Shrink-only code size ratchet for #3123 item 8.

Bounds four growth axes across Python (``src/podcast_mcp``) and web (``gui/web/src``)
source files:

* ``python_files``: line count of ``src/podcast_mcp/**/*.py`` (threshold: 800).
* ``web_files``: line count of ``gui/web/src/**/*.{ts,tsx,css}`` excluding
  ``*.test.*``, ``*.spec.*``, ``*.stories.*``, ``*.generated.*``, ``generated/**``,
  and ``test/**`` (threshold: 800).
* ``python_functions``: AST span ``end_lineno - lineno + 1`` for every
  ``ast.FunctionDef`` and ``ast.AsyncFunctionDef`` under ``src/podcast_mcp/**/*.py``,
  keyed as ``f"{rel}::{qualname}"`` taking ``max(...)`` across duplicate qualnames such
  as ``@property`` / ``.setter``, ``@overload``, or conditional nested defs
  (threshold: 120).
* ``python_params``: parameter count ``len(posonlyargs) + len(args) + len(kwonlyargs)``
  for every ``ast.FunctionDef`` and ``ast.AsyncFunctionDef`` under
  ``src/podcast_mcp/**/*.py``, excluding a leading ``self`` or ``cls`` parameter only
  when defined directly inside an ``ast.ClassDef`` (not top-level functions or nested
  helpers), keyed as ``f"{rel}::{qualname}"`` taking ``max(...)``. Variadic ``*args``
  and ``**kwargs`` are excluded (threshold: 10).

``tests/code_size_baseline.json`` stores the exact current size of every existing item
above its threshold. Unlisted items must stay ``<= threshold``, and allowlisted items
must stay ``<= cap``. Shrinking an item without updating the baseline still passes CI so
parallel PRs do not conflict, while dropping ``<= threshold`` or deleting an item makes
its entry stale (flagged by the schema/stale check). Run
``uv run python tests/test_code_size_ratchet.py --tighten`` to lower caps and drop stale
entries; ``--tighten`` refuses to raise any cap or add a new violation.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
PY_SRC = ROOT / "src/podcast_mcp"
WEB_SRC = ROOT / "gui/web" / "src"
BASELINE_PATH = ROOT / "tests/code_size_baseline.json"

MAX_PYTHON_FILE_LINES = 800
MAX_WEB_FILE_LINES = 800
MAX_PYTHON_FUNCTION_LINES = 120
MAX_PYTHON_FUNCTION_PARAMS = 10

THRESHOLDS: dict[str, int] = {
    "python_files": MAX_PYTHON_FILE_LINES,
    "web_files": MAX_WEB_FILE_LINES,
    "python_functions": MAX_PYTHON_FUNCTION_LINES,
    "python_params": MAX_PYTHON_FUNCTION_PARAMS,
}
SECTIONS = ("python_files", "web_files", "python_functions", "python_params")

_BASELINE_COMMENT = (
    "Shrink-only code size ratchet (#3123 item 8). Listed entries may shrink but never grow "
    "above their cap; unlisted entries must stay at or below threshold. Run "
    "`uv run python tests/test_code_size_ratchet.py --tighten` after shrinking or removing entries."
)
_WEB_SUFFIXES = frozenset({".ts", ".tsx", ".css"})
_WEB_EXCLUDED_NAME_RE = re.compile(r"\.(?:test|spec|stories|generated)\.")
_WEB_EXCLUDED_DIRS = frozenset({"generated", "test"})

_SCAN_CACHE: dict[tuple[Path, Path], dict[str, dict[str, int]]] = {}


def _is_exact_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _read_text(path: Path, rel: str) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{rel}: source is not valid UTF-8") from exc


def _is_counted_web_file(path: Path, web_root: Path = WEB_SRC) -> bool:
    """Return True when ``path`` is a counted TS/TSX/CSS source file under ``web_root``."""
    if path.suffix not in _WEB_SUFFIXES or _WEB_EXCLUDED_NAME_RE.search(path.name):
        return False
    if not path.is_relative_to(web_root):
        return False
    rel_parts = path.relative_to(web_root).parts
    return not any(part in _WEB_EXCLUDED_DIRS for part in rel_parts[:-1])


def _param_count(node: ast.FunctionDef | ast.AsyncFunctionDef, *, in_class: bool) -> int:
    positional = [*node.args.posonlyargs, *node.args.args]
    count = len(positional) + len(node.args.kwonlyargs)
    if in_class and positional and positional[0].arg in {"self", "cls"}:
        count -= 1
    return count


def _scan_python_functions(
    source: str,
    rel: str = "<string>",
) -> tuple[dict[str, int], dict[str, int]]:
    """Measure line spans and parameter counts for every function/method in ``source``.

    Keys use ``f"{rel}::{qualname}"`` and take ``max(...)`` across duplicate qualnames
    (such as ``@property`` / ``.setter``, ``@overload``, or conditional nested defs).
    Leading ``self`` / ``cls`` is excluded only when defined directly inside an
    ``ast.ClassDef``. Variadic ``*args`` and ``**kwargs`` are excluded.
    """
    tree = ast.parse(source, filename=rel)
    func_lines: dict[str, int] = {}
    func_params: dict[str, int] = {}

    def visit(node: ast.AST, scope: list[str], in_class: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                qualname = ".".join([*scope, child.name])
                key = f"{rel}::{qualname}"
                end_lineno = child.end_lineno if child.end_lineno is not None else child.lineno
                span = end_lineno - child.lineno + 1
                params = _param_count(child, in_class=in_class)
                func_lines[key] = max(func_lines.get(key, 0), span)
                func_params[key] = max(func_params.get(key, 0), params)
                visit(child, [*scope, child.name], False)
            elif isinstance(child, ast.ClassDef):
                visit(child, [*scope, child.name], True)
            else:
                visit(child, scope, in_class)

    visit(tree, [], False)
    return func_lines, func_params


def _scan_python(py_src: Path = PY_SRC) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    file_lines: dict[str, int] = {}
    func_lines: dict[str, int] = {}
    func_params: dict[str, int] = {}
    for path in sorted(py_src.rglob("*.py")):
        rel = path.relative_to(py_src).as_posix()
        source = _read_text(path, rel)
        file_lines[rel] = len(source.splitlines())
        lines, params = _scan_python_functions(source, rel=rel)
        func_lines.update(lines)
        func_params.update(params)
    return file_lines, func_lines, func_params


def _scan_web_files(web_src: Path = WEB_SRC) -> dict[str, int]:
    file_lines: dict[str, int] = {}
    for path in sorted(web_src.rglob("*")):
        if not path.is_file() or not _is_counted_web_file(path, web_src):
            continue
        rel = path.relative_to(web_src).as_posix()
        file_lines[rel] = len(_read_text(path, rel).splitlines())
    return file_lines


def _scan_repo(py_src: Path = PY_SRC, web_src: Path = WEB_SRC) -> dict[str, dict[str, int]]:
    key = (py_src, web_src)
    if key not in _SCAN_CACHE:
        py_files, py_funcs, py_params = _scan_python(py_src)
        web_files = _scan_web_files(web_src)
        _SCAN_CACHE[key] = {
            "python_files": py_files,
            "web_files": web_files,
            "python_functions": py_funcs,
            "python_params": py_params,
        }
    return _SCAN_CACHE[key]


def _load_baseline(path: Path = BASELINE_PATH) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: baseline root must be a JSON object")
    return data


def _violations(
    counts: dict[str, int],
    caps: dict[str, int],
    threshold: int,
    *,
    section: str = "",
) -> list[str]:
    """Entries exceeding their effective cap (listed cap, or ``threshold`` if unlisted)."""
    prefix = f"[{section}] " if section else ""
    problems: list[str] = []
    for name in sorted(counts):
        actual = counts[name]
        limit = caps.get(name, threshold)
        if actual > limit:
            origin = "baseline cap" if name in caps else "threshold"
            problems.append(f"{prefix}{name}: {actual} > {limit} ({origin}).")
    return problems


def _stale(
    counts: dict[str, int],
    caps: dict[str, int],
    threshold: int,
    *,
    section: str = "",
) -> list[str]:
    """Allowlist entries with ``cap <= threshold``, ``actual <= threshold``, or missing source."""
    prefix = f"[{section}] " if section else ""
    problems: list[str] = []
    for name in sorted(caps):
        cap = caps[name]
        actual = counts.get(name)
        if cap <= threshold:
            problems.append(
                f"{prefix}{name}: cap {cap} <= threshold {threshold} (stale; remove entry)."
            )
        elif actual is None:
            problems.append(f"{prefix}{name}: absent from source tree (stale; remove entry).")
        elif actual <= threshold:
            problems.append(
                f"{prefix}{name}: actual {actual} <= threshold {threshold} (stale; remove entry)."
            )
    return problems


def _validate_baseline_schema(data: object) -> list[str]:
    if not isinstance(data, dict):
        return ["baseline root must be a JSON object"]
    errors: list[str] = []
    api_version = data.get("api_version")
    if not _is_exact_int(api_version) or api_version != 1:
        errors.append(f"api_version must be integer 1, got {api_version!r}")
    comment = data.get("comment")
    if not isinstance(comment, str) or not comment.strip():
        errors.append("comment must be a non-empty string")
    thresholds = data.get("thresholds")
    if (
        not isinstance(thresholds, dict)
        or any(not _is_exact_int(v) for v in thresholds.values())
        or thresholds != THRESHOLDS
    ):
        errors.append(f"thresholds must equal {THRESHOLDS!r}, got {thresholds!r}")
    for section in SECTIONS:
        entries = data.get(section)
        if not isinstance(entries, dict):
            errors.append(f"missing or non-object section {section!r}")
            continue
        keys = list(entries.keys())
        if not all(isinstance(k, str) for k in keys):
            errors.append(f"section {section!r} keys must all be strings")
        elif keys != sorted(keys):
            errors.append(f"section {section!r} keys must be sorted")
        threshold = THRESHOLDS[section]
        for key, value in entries.items():
            if not _is_exact_int(value) or value <= threshold:
                errors.append(
                    f"[{section}] {key!r}: cap must be an integer > {threshold}, got {value!r}"
                )
    return errors


def _tighten_baseline(
    baseline: dict[str, Any],
    actuals: dict[str, dict[str, int]],
) -> dict[str, Any]:
    """Lower caps for shrunk entries and drop entries now ``<= threshold`` or deleted.

    Raises ``ValueError`` if any unlisted entry exceeds its threshold or any allowlisted
    entry grew above its cap.
    """
    schema_errors = _validate_baseline_schema(baseline)
    if schema_errors:
        raise ValueError("Invalid baseline schema:\n" + "\n".join(schema_errors))

    violations: list[str] = []
    updated_sections: dict[str, dict[str, int]] = {}
    for section in SECTIONS:
        threshold = THRESHOLDS[section]
        caps: dict[str, int] = dict(baseline[section])
        counts = actuals[section]
        violations.extend(_violations(counts, caps, threshold, section=section))
        tightened: dict[str, int] = {}
        for name in sorted(caps):
            actual = counts.get(name)
            if actual is None or actual <= threshold:
                continue
            tightened[name] = min(caps[name], actual)
        updated_sections[section] = tightened

    if violations:
        raise ValueError(
            "Cannot tighten baseline with active violations:\n" + "\n".join(violations)
        )

    comment = baseline.get("comment")
    return {
        "api_version": 1,
        "comment": comment if isinstance(comment, str) and comment.strip() else _BASELINE_COMMENT,
        "thresholds": dict(THRESHOLDS),
        **updated_sections,
    }


def _check_all(
    baseline: dict[str, Any],
    actuals: dict[str, dict[str, int]],
) -> tuple[list[str], list[str]]:
    violations: list[str] = []
    stale: list[str] = []
    for section in SECTIONS:
        caps = baseline[section]
        counts = actuals[section]
        threshold = THRESHOLDS[section]
        violations.extend(_violations(counts, caps, threshold, section=section))
        stale.extend(_stale(counts, caps, threshold, section=section))
    return violations, stale


def test_python_files_stay_within_size_ratchet() -> None:
    baseline = _load_baseline()
    actuals = _scan_repo()["python_files"]
    problems = _violations(
        actuals, baseline["python_files"], MAX_PYTHON_FILE_LINES, section="python_files"
    )
    assert not problems, "\n".join(problems)


def test_web_files_stay_within_size_ratchet() -> None:
    baseline = _load_baseline()
    actuals = _scan_repo()["web_files"]
    problems = _violations(actuals, baseline["web_files"], MAX_WEB_FILE_LINES, section="web_files")
    assert not problems, "\n".join(problems)


def test_python_functions_stay_within_line_ratchet() -> None:
    baseline = _load_baseline()
    actuals = _scan_repo()["python_functions"]
    problems = _violations(
        actuals,
        baseline["python_functions"],
        MAX_PYTHON_FUNCTION_LINES,
        section="python_functions",
    )
    assert not problems, "\n".join(problems)


def test_python_functions_stay_within_param_ratchet() -> None:
    baseline = _load_baseline()
    actuals = _scan_repo()["python_params"]
    problems = _violations(
        actuals,
        baseline["python_params"],
        MAX_PYTHON_FUNCTION_PARAMS,
        section="python_params",
    )
    assert not problems, "\n".join(problems)


def test_code_size_baseline_schema_and_no_stale_entries() -> None:
    baseline = _load_baseline()
    schema_errors = _validate_baseline_schema(baseline)
    assert not schema_errors, "\n".join(schema_errors)
    actuals = _scan_repo()
    stale = [
        msg
        for section in SECTIONS
        for msg in _stale(actuals[section], baseline[section], THRESHOLDS[section], section=section)
    ]
    assert not stale, (
        "Stale baseline entries found; run "
        "`uv run python tests/test_code_size_ratchet.py --tighten`:\n" + "\n".join(stale)
    )


def test_violations_flags_unlisted_over_threshold_and_growth_over_cap() -> None:
    caps = {"big.py": 900, "bad_cap.py": 700}
    counts = {
        "ok.py": 800,
        "shrunk.py": 850,
        "big.py": 901,
        "new_big.py": 801,
        "bad_cap.py": 750,
    }
    caps_with_shrunk = {**caps, "shrunk.py": 950}
    problems = _violations(counts, caps_with_shrunk, 800, section="python_files")
    assert len(problems) == 3
    assert any("bad_cap.py: 750 > 700" in p for p in problems)
    assert any("big.py: 901 > 900 (baseline cap)" in p for p in problems)
    assert any("new_big.py: 801 > 800 (threshold)" in p for p in problems)


def test_stale_flags_low_cap_shrunk_below_threshold_and_deleted() -> None:
    caps = {"still_big.py": 900, "low_cap.py": 800, "shrunk.py": 850, "gone.py": 900}
    counts = {"still_big.py": 820, "low_cap.py": 820, "shrunk.py": 800}
    stale = _stale(counts, caps, 800, section="python_files")
    assert len(stale) == 3
    assert any("low_cap.py: cap 800 <= threshold 800" in s for s in stale)
    assert any("shrunk.py: actual 800 <= threshold 800" in s for s in stale)
    assert any("gone.py: absent from source tree" in s for s in stale)


def test_scan_python_functions_nesting_async_self_cls_and_duplicates() -> None:
    source = "\n".join(
        [
            "def top_level(self, a, b, /, c, *args, d, **kwargs):",
            "    return a",
            "",
            "async def top_async(a, b):",
            "    class Local:",
            "        async def inner_method(cls, x, y):",
            "            return x",
            "    return 1",
            "",
            "class Outer:",
            "    def method(self, /, a, b, *args, c, **kwargs):",
            "        def helper(self, x):",
            "            return x",
            "        if True:",
            "            def cond(x):",
            "                return 1",
            "        else:",
            "            def cond(x, y):",
            "                line2 = x",
            "                return line2 + y",
            "        return helper(self, a)",
            "",
            "    @classmethod",
            "    def from_cfg(cls, a, b):",
            "        return cls()",
            "",
            "    class Nested:",
            "        def nested_m(self, a):",
            "            return a",
            "",
            "    @property",
            "    def prop(self):",
            "        return 1",
            "",
            "    @prop.setter",
            "    def prop(self, value):",
            "        x = value",
            "        self._prop = x",
            "",
            "@overload",
            "def overloaded(a):",
            "    ...",
            "",
            "@overload",
            "def overloaded(a, b, c):",
            "    ...",
            "",
            "def overloaded(a, b=None, c=None):",
            "    x = a",
            "    y = b",
            "    return x, y, c",
        ]
    )
    lines, params = _scan_python_functions(source, rel="mod.py")
    assert (
        params["mod.py::top_level"] == 5
    )  # self not excluded at top level; *args/**kwargs excluded
    assert params["mod.py::top_async"] == 2
    assert params["mod.py::top_async.Local.inner_method"] == 2  # cls excluded directly in ClassDef
    assert params["mod.py::Outer.method"] == 3  # leading posonly self excluded
    assert params["mod.py::Outer.method.helper"] == 2  # self NOT excluded in nested helper
    assert params["mod.py::Outer.method.cond"] == 2  # max across conditional defs
    assert lines["mod.py::Outer.method.cond"] == 3  # max span across conditional defs
    assert params["mod.py::Outer.from_cfg"] == 2  # cls excluded directly in ClassDef
    assert params["mod.py::Outer.Nested.nested_m"] == 1
    assert params["mod.py::Outer.prop"] == 1  # max across @property (0) and .setter (1)
    assert lines["mod.py::Outer.prop"] == 3  # max across @property (2) and .setter (3)
    assert params["mod.py::overloaded"] == 3  # max across @overload defs
    assert lines["mod.py::overloaded"] == 4  # max span across @overload defs + impl


def test_is_counted_web_file_filters_tests_stories_generated_and_other_exts() -> None:
    web_root = Path("/repo/gui/web/src")
    assert _is_counted_web_file(web_root / "App.tsx", web_root) is True
    assert _is_counted_web_file(web_root / "styles/partials/system.css", web_root) is True
    assert _is_counted_web_file(web_root / "utils/contest.ts", web_root) is True
    assert _is_counted_web_file(web_root / "App.test.tsx", web_root) is False
    assert _is_counted_web_file(web_root / "App.spec.ts", web_root) is False
    assert _is_counted_web_file(web_root / "ui/Button.stories.tsx", web_root) is False
    assert _is_counted_web_file(web_root / "types/project.generated.ts", web_root) is False
    assert _is_counted_web_file(web_root / "generated/api.ts", web_root) is False
    assert _is_counted_web_file(web_root / "sub/generated/api.ts", web_root) is False
    assert _is_counted_web_file(web_root / "test/a11y.ts", web_root) is False
    assert _is_counted_web_file(web_root / "sub/test/helper.ts", web_root) is False
    assert _is_counted_web_file(web_root / "App.js", web_root) is False
    assert _is_counted_web_file(Path("/repo/other/App.tsx"), web_root) is False


def test_tighten_baseline_lowers_drops_and_refuses_growth_or_new_violations() -> None:
    base = {
        "api_version": 1,
        "comment": "test",
        "thresholds": dict(THRESHOLDS),
        "python_files": {"a.py": 900, "b.py": 950, "deleted.py": 820, "dropped.py": 850},
        "web_files": {"App.tsx": 850},
        "python_functions": {"m.py::fn": 150},
        "python_params": {"m.py::fn": 12},
    }
    actuals = {
        "python_files": {"a.py": 840, "b.py": 950, "dropped.py": 800, "small.py": 100},
        "web_files": {"App.tsx": 810},
        "python_functions": {"m.py::fn": 121},
        "python_params": {"m.py::fn": 10},
    }
    tightened = _tighten_baseline(base, actuals)
    assert tightened["python_files"] == {"a.py": 840, "b.py": 950}
    assert list(tightened["python_files"].keys()) == ["a.py", "b.py"]
    assert tightened["web_files"] == {"App.tsx": 810}
    assert tightened["python_functions"] == {"m.py::fn": 121}
    assert tightened["python_params"] == {}

    grown = {**actuals, "python_files": {**actuals["python_files"], "a.py": 901}}
    with pytest.raises(ValueError, match=r"a\.py: 901 > 900"):
        _tighten_baseline(base, grown)

    new_violation = {**actuals, "web_files": {**actuals["web_files"], "New.tsx": 801}}
    with pytest.raises(ValueError, match=r"New\.tsx: 801 > 800"):
        _tighten_baseline(base, new_violation)

    bool_cap = {**base, "web_files": {"App.tsx": True}}
    with pytest.raises(ValueError, match="Invalid baseline schema"):
        _tighten_baseline(bool_cap, actuals)


def test_source_tree_tolerates_bom_and_names_non_utf8_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    py_dir = tmp_path / "py"
    web_dir = tmp_path / "web"
    py_dir.mkdir()
    web_dir.mkdir()
    (py_dir / "bom.py").write_bytes(b"\xef\xbb\xbfdef ok():\n    return 1\n")
    monkeypatch.setattr(f"{__name__}.PY_SRC", py_dir)
    monkeypatch.setattr(f"{__name__}.WEB_SRC", web_dir)
    result = _scan_repo(py_dir, web_dir)
    assert result["python_files"] == {"bom.py": 2}
    (py_dir / "latin.py").write_bytes(b"x = '\xe9'\n")
    _SCAN_CACHE.pop((py_dir, web_dir), None)
    with pytest.raises(ValueError, match=r"latin\.py"):
        _scan_repo(py_dir, web_dir)


def test_cli_check_and_tighten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    py_dir = tmp_path / "py"
    web_dir = tmp_path / "web"
    py_dir.mkdir()
    web_dir.mkdir()
    big_body = "\n".join(f"x_{i} = {i}" for i in range(810)) + "\n"
    (py_dir / "big.py").write_text(big_body, encoding="utf-8")
    baseline_file = tmp_path / "baseline.json"
    baseline_file.write_text(
        json.dumps(
            {
                "api_version": 1,
                "comment": "test",
                "thresholds": dict(THRESHOLDS),
                "python_files": {"big.py": 850},
                "web_files": {},
                "python_functions": {},
                "python_params": {},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(f"{__name__}.PY_SRC", py_dir)
    monkeypatch.setattr(f"{__name__}.WEB_SRC", web_dir)
    monkeypatch.setattr(f"{__name__}.BASELINE_PATH", baseline_file)

    assert main(["--check"]) == 0
    assert "Code size ratchet OK" in capsys.readouterr().out

    assert main(["--tighten"]) == 0
    assert _load_baseline(baseline_file)["python_files"] == {"big.py": 810}

    (py_dir / "big.py").write_text(big_body + "extra = 1\n", encoding="utf-8")
    _SCAN_CACHE.pop((py_dir, web_dir), None)
    assert main(["--check"]) == 1
    assert main(["--tighten"]) == 1
    assert _load_baseline(baseline_file)["python_files"] == {"big.py": 810}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check or tighten the shrink-only code size ratchet."
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="Verify sizes and baseline (default).")
    group.add_argument(
        "--tighten",
        action="store_true",
        help="Lower caps and remove stale entries in tests/code_size_baseline.json.",
    )
    args = parser.parse_args(argv)

    try:
        baseline = _load_baseline(BASELINE_PATH)
        actuals = _scan_repo(PY_SRC, WEB_SRC)
        if args.tighten:
            updated = _tighten_baseline(baseline, actuals)
            BASELINE_PATH.write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")
            counts = ", ".join(f"{s}: {len(updated[s])}" for s in SECTIONS)
            print(f"Tightened {BASELINE_PATH.name} ({counts}).")
            return 0

        schema_errors = _validate_baseline_schema(baseline)
        if schema_errors:
            for err in schema_errors:
                print(err, file=sys.stderr)
            return 1
        violations, stale = _check_all(baseline, actuals)
    except (OSError, ValueError, SyntaxError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if violations or stale:
        for msg in [*violations, *stale]:
            print(msg, file=sys.stderr)
        return 1

    counts = ", ".join(f"{s}: {len(baseline[s])}" for s in SECTIONS)
    print(f"Code size ratchet OK ({counts}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
