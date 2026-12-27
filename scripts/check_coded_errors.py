#!/usr/bin/env python3
"""Ban uncoded refusals in core packages and util/registry*: raise a CodedError subclass instead.
Also ban a bare ``HTTPException(...)`` in ``gui/``: build it with ``coded_http_error`` (#1855).

A refusal that crosses a service boundary needs a code, a message written for the caller and a
fix, so every adapter (CLI, MCP, owner GUI, share guest) can project it the same way. A bare
``raise PermissionError`` or ``raise ValueError(...)`` carries no code: an owner MCP agent sees
a crash, and a guest sees a generic line. Use ``CodedValueError`` / ``CodedPermissionError`` from
``podcast_mcp.util.coded_error`` (see docs/contributing.md section Errors).

A ``ValueError`` inside a pydantic validator is allowed: pydantic turns it into a
``ValidationError`` before it reaches a boundary.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "podcast_mcp"
BANNED = frozenset({"PermissionError", "ValueError"})
VALIDATOR_DECORATORS = frozenset(
    {"field_validator", "model_validator", "validator", "root_validator"}
)
ALLOWED: frozenset[tuple[str, str]] = frozenset()
"""Reviewed ``(posix path under src/podcast_mcp, enclosing function)`` pairs that may stay bare."""
HTTP_ALLOWED: frozenset[tuple[str, str]] = frozenset(
    {
        # The single constructor every gui/ refusal goes through.
        ("gui/routes/deps.py", "coded_http_error"),
        # util/ must not import gui/, so the 429 builds its own coded response.
        ("util/rate_limit_http.py", "rate_limited_error"),
    }
)
"""``(path, enclosing function)`` pairs that may construct ``HTTPException`` directly."""


def scoped_files() -> list[Path]:
    return sorted(
        [
            *(PACKAGE / "clips").rglob("*.py"),
            *(PACKAGE / "edits").rglob("*.py"),
            *(PACKAGE / "engines").rglob("*.py"),
            *(PACKAGE / "feed").rglob("*.py"),
            *(PACKAGE / "ingest").rglob("*.py"),
            *(PACKAGE / "pipeline").rglob("*.py"),
            *(PACKAGE / "segments").rglob("*.py"),
            *(PACKAGE / "services").rglob("*.py"),
            *(PACKAGE / "util").glob("registry*.py"),
        ]
    )


def http_scoped_files() -> list[Path]:
    return sorted([*(PACKAGE / "gui").rglob("*.py"), PACKAGE / "util" / "rate_limit_http.py"])


def _decorator_name(node: ast.expr) -> str:
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Attribute):
        return target.attr
    return target.id if isinstance(target, ast.Name) else ""


def _raised_name(exc: ast.expr | None) -> str:
    if exc is None:
        return ""
    target = exc.func if isinstance(exc, ast.Call) else exc
    return target.id if isinstance(target, ast.Name) else ""


def violations(tree: ast.AST) -> Iterator[tuple[ast.Raise, str]]:
    """Each banned raise outside a pydantic validator, with its enclosing function name."""

    def walk(node: ast.AST, scope: str, in_validator: bool) -> Iterator[tuple[ast.Raise, str]]:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                validator = in_validator or any(
                    _decorator_name(d) in VALIDATOR_DECORATORS for d in child.decorator_list
                )
                yield from walk(child, child.name, validator)
                continue
            if (
                isinstance(child, ast.Raise)
                and not in_validator
                and _raised_name(child.exc) in BANNED
            ):
                yield child, scope
            yield from walk(child, scope, in_validator)

    yield from walk(tree, "<module>", False)


def http_violations(tree: ast.AST) -> Iterator[tuple[ast.Call, str]]:
    """Each ``HTTPException(...)`` construction, with its enclosing function name."""

    names = {"HTTPException"} | {
        alias.asname
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.name == "HTTPException" and alias.asname
    }

    def is_http_exception(call: ast.Call) -> bool:
        func = call.func
        if isinstance(func, ast.Attribute):
            return func.attr == "HTTPException"
        return isinstance(func, ast.Name) and func.id in names

    def walk(node: ast.AST, scope: str) -> Iterator[tuple[ast.Call, str]]:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield from walk(child, child.name)
                continue
            if isinstance(child, ast.Call) and is_http_exception(child):
                yield child, scope
            yield from walk(child, scope)

    yield from walk(tree, "<module>")


def check_http(paths: list[Path]) -> list[str]:
    problems: list[str] = []
    for path in paths:
        rel = path.relative_to(PACKAGE).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node, scope in http_violations(tree):
            if (rel, scope) in HTTP_ALLOWED:
                continue
            problems.append(
                f"{rel}:{node.lineno}: HTTPException in {scope}(): "
                "build it with coded_http_error(status, detail, code=...) instead"
            )
    return problems


def check(paths: list[Path]) -> list[str]:
    problems: list[str] = []
    for path in paths:
        rel = path.relative_to(PACKAGE).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node, scope in violations(tree):
            if (rel, scope) in ALLOWED:
                continue
            name = _raised_name(node.exc)
            problems.append(
                f"{rel}:{node.lineno}: raise {name} in {scope}(): "
                f"raise Coded{name} with a code instead"
            )
    return problems


def main() -> int:
    problems = [*check(scoped_files()), *check_http(http_scoped_files())]
    for line in problems:
        print(line, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
