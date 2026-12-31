"""The cut modules form a runtime DAG with every import at the top of the file (#1813)."""

from __future__ import annotations

import ast
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
_EDITS = _SRC / "podcast_mcp" / "edits"

# Cut and cycle-broken modules whose function-level imports are all gone.
_NO_INLINE_IMPORTS = (
    "cut_application",
    "cut_batch",
    "cut_effects",
    "cut_holds",
    "cut_inspect",
    "cut_labels",
    "cut_mutes",
    "cut_offers",
    "cut_pads",
    "cut_placement",
    "cut_policy",
    "cut_safety",
    "cut_safety_acoustics",
    "cut_safety_placement",
    "cut_prefix",
    "cut_ranges",
    "cut_source_remove",
    "cut_speech",
    "cut_suggested",
    "cut_trim",
    "decision_updates",
    "decisions",
    "edit_log",
    "edit_log_archive",
    "edit_plan",
    "join_ranker",
    "pause_floor",
    "padded_cut",
    "pending_ops",
    "pipeline_restorers",
    "range_edits",
    "range_target",
    "receipt_index",
    "source_removals",
    "speech_energy_frames",
    "speech_energy_guard",
    "speech_energy_policy",
    "split_restorer",
    "suggested_actions",
    "timeline_clip_ops",
    "timeline_ops",
    "timeline_room_tone",
    "timeline_segments",
    "timeline_span",
    "transcript_cut_groups",
    "transcript_cuts",
    "transcript_search",
    "windowed_source_cache",
    "tighten/apply",
    "tighten/candidate",
    "tighten/collect",
    "tighten/gate",
    "tighten/prepare",
    "tighten/propose",
)


def _module_name(path: Path) -> str:
    parts = path.relative_to(_SRC).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _is_type_checking_if(node: ast.AST) -> bool:
    if not isinstance(node, ast.If):
        return False
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _resolve_import_from(node: ast.ImportFrom, pkg_parts: tuple[str, ...]) -> str:
    mod = node.module or ""
    if node.level == 0:
        return mod
    up = node.level - 1
    if up > len(pkg_parts):
        return ""
    prefix = ".".join(pkg_parts[: len(pkg_parts) - up])
    if prefix and mod:
        return f"{prefix}.{mod}"
    return prefix or mod


def _collect_imports(node: ast.AST, pkg_parts: tuple[str, ...], known: set[str]) -> set[str]:
    found: set[str] = set()
    if isinstance(node, ast.ImportFrom):
        base = _resolve_import_from(node, pkg_parts)
        if base in known:
            found.add(base)
        found.update(
            f"{base}.{a.name}".strip(".")
            for a in node.names
            if f"{base}.{a.name}".strip(".") in known
        )
    elif isinstance(node, ast.Import):
        found.update(a.name for a in node.names if a.name in known)
    return found


def _top_level_imports(tree: ast.Module, pkg_parts: tuple[str, ...], known: set[str]) -> set[str]:
    found: set[str] = set()
    for node in tree.body:
        found.update(_collect_imports(node, pkg_parts, known))
    return found


def _runtime_imports(tree: ast.Module, pkg_parts: tuple[str, ...], known: set[str]) -> set[str]:
    found: set[str] = set()

    def walk(node: ast.AST) -> None:
        if _is_type_checking_if(node):
            return
        found.update(_collect_imports(node, pkg_parts, known))
        for child in ast.iter_child_nodes(node):
            walk(child)

    walk(tree)
    return found


def _assert_acyclic(graph: dict[str, set[str]], *, label: str) -> None:
    state: dict[str, int] = {}
    stack: list[str] = []

    def visit(name: str) -> list[str] | None:
        state[name] = 1
        stack.append(name)
        for dep in sorted(graph[name]):
            if state.get(dep) == 1:
                return [*stack[stack.index(dep) :], dep]
            if dep not in state and (cycle := visit(dep)):
                return cycle
        stack.pop()
        state[name] = 2
        return None

    for name in sorted(graph):
        if name not in state and (cycle := visit(name)):
            raise AssertionError(f"{label}: " + " -> ".join(cycle))


def _edits_package_parts(mod: str, path: Path) -> tuple[str, ...]:
    if path.name == "__init__.py":
        return tuple(mod.split("."))
    return tuple(mod.rsplit(".", 1)[0].split("."))


def test_edits_modules_import_each_other_without_a_cycle() -> None:
    paths = {_module_name(p): p for p in _EDITS.rglob("*.py")}
    known = set(paths)
    graph = {
        name: _top_level_imports(
            ast.parse(path.read_text(encoding="utf-8")),
            _edits_package_parts(name, path),
            known,
        )
        - {name}
        for name, path in paths.items()
    }
    _assert_acyclic(graph, label="import cycle among edits modules")


def test_edits_modules_have_no_runtime_import_cycle() -> None:
    """All runtime imports (top-level and inline, excluding TYPE_CHECKING) form a DAG."""
    paths = {_module_name(p): p for p in _EDITS.rglob("*.py")}
    known = set(paths)
    graph = {
        name: _runtime_imports(
            ast.parse(path.read_text(encoding="utf-8")),
            _edits_package_parts(name, path),
            known,
        )
        - {name}
        for name, path in paths.items()
    }
    _assert_acyclic(graph, label="runtime import cycle among edits modules")


def test_cut_modules_have_no_function_level_imports() -> None:
    offenders: list[str] = []
    for rel in _NO_INLINE_IMPORTS:
        path = _EDITS / f"{rel}.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
                offenders.extend(
                    f"{rel}.py:{node.lineno}"
                    for node in ast.walk(fn)
                    if isinstance(node, ast.Import | ast.ImportFrom)
                )
    assert not offenders, "move these imports to the top of the file:\n" + "\n".join(
        sorted(set(offenders))
    )


def _modules_calling(name: str) -> set[str]:
    callers: set[str] = set()
    for path in (_SRC / "podcast_mcp").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            refers = (
                (isinstance(node, ast.Name) and node.id == name)
                or (isinstance(node, ast.Attribute) and node.attr == name)
                or (isinstance(node, ast.alias) and node.name == name and node.asname)
            )
            if refers:
                callers.add(path.relative_to(_SRC / "podcast_mcp").with_suffix("").as_posix())
    return callers


# #1813 wants the cut application modules to be the only users of both placement guards. These
# sets are the modules that reference them today (a call, an attribute access, a value or an aliased
# import). A new user fails the test; removing one fails it too, so shrink the set in the same change.
_PLACEMENT_GUARD_USERS = {
    "inspect_source_remove_placement": {
        "edits/cut_inspect",
        "edits/cut_mutes",
        "edits/cut_pads",
        "edits/pad_settled",
        "edits/timeline_span",
    },
    "require_source_remove": {"edits/decision_updates", "edits/transcript_cuts"},
}


def test_placement_guard_users_match_the_pinned_set() -> None:
    found = {name: _modules_calling(name) for name in _PLACEMENT_GUARD_USERS}
    assert found == _PLACEMENT_GUARD_USERS
