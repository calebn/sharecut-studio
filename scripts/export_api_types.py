#!/usr/bin/env python3
"""Generate gui/web/src/types/api.generated.ts from FastAPI's OpenAPI schema.

The output is emitted already Biome-formatted (80 columns, double quotes, trailing
commas, 2-space indent), so `--check` needs no node_modules and runs in the pytest
job. Biome's format check over gui/web/src/types in the frontend suite still gates
the layout.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
_SRC = str(ROOT / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

OUT = ROOT / "gui" / "web" / "src" / "types" / "api.generated.ts"
LINE_WIDTH = 80
BANNER = (
    "/** Generated from FastAPI OpenAPI schema by scripts/export_api_types.py "
    "— do not edit by hand. Run `make schema-export`. */\n\n"
)
_SCHEMA_REF_PREFIX = "#/components/schemas/"
_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete"})
_METADATA_ONLY_KEYS = frozenset(
    {
        "title",
        "description",
        "default",
        "examples",
        "deprecated",
        "readOnly",
        "writeOnly",
        "$comment",
    }
)


@dataclass(frozen=True)
class _SchemaLocation:
    model: str
    path: tuple[str | int, ...] = ()
    type_index: int | None = None

    def child(self, *segments: str | int) -> _SchemaLocation:
        return _SchemaLocation(self.model, self.path + segments)

    def type_alternative(self, index: int) -> _SchemaLocation:
        return _SchemaLocation(self.model, self.path, index)

    def display(self) -> str:
        path = self.path if self.type_index is None else (*self.path, "type", self.type_index)
        return "$" + "".join(f"[{json.dumps(segment)}]" for segment in path)


def _doc(text: str | None) -> str:
    if not text:
        return ""
    body = " ".join(text.split()).replace("*/", "*\\/")
    return f"/** {body} */\n"


def _lit(value: Any) -> str:
    if isinstance(value, str):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _key(name: str) -> str:
    return name if name.isidentifier() else _lit(name)


def _ref_name(ref: str) -> str:
    return ref.rsplit("/", 1)[-1]


def _has_concrete_ref(node: Any) -> bool:
    if not isinstance(node, dict):
        return False
    if "$ref" in node:
        return True
    if node.get("type") == "array" and isinstance(node.get("items"), dict):
        return _has_concrete_ref(node["items"])
    for key in ("anyOf", "oneOf", "allOf"):
        alts = node.get(key)
        if isinstance(alts, list):
            non_null = [alt for alt in alts if isinstance(alt, dict) and alt.get("type") != "null"]
            if non_null and all(_has_concrete_ref(alt) for alt in non_null):
                return True
    return False


def _collect_refs(node: Any, out: set[str]) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith(_SCHEMA_REF_PREFIX):
            out.add(ref.removeprefix(_SCHEMA_REF_PREFIX))
        for value in node.values():
            _collect_refs(value, out)
    elif isinstance(node, list):
        for item in node:
            _collect_refs(item, out)


def _split_union(parts: list[str]) -> str:
    deduped = list(dict.fromkeys(parts))
    if "unknown" in deduped:
        return "unknown"
    return " | ".join(deduped)


def _ts(node: dict[str, Any], location: _SchemaLocation) -> str:
    if "$ref" in node:
        return _ref_name(str(node["$ref"]))
    if "const" in node:
        return _lit(node["const"])
    if "enum" in node:
        return _split_union([_lit(v) for v in node["enum"]])
    for key in ("anyOf", "oneOf"):
        if key in node:
            return _split_union(
                [_ts(alt, location.child(key, i)) for i, alt in enumerate(node[key])]
            )
    if "allOf" in node:
        return " & ".join(
            _ts(alt, location.child("allOf", i)) for i, alt in enumerate(node["allOf"])
        )
    kind = node.get("type")
    if isinstance(kind, list):
        return _split_union(
            [_ts({**node, "type": k}, location.type_alternative(i)) for i, k in enumerate(kind)]
        )
    if kind == "string":
        return "string"
    if kind in ("number", "integer"):
        return "number"
    if kind == "boolean":
        return "boolean"
    if kind == "null":
        return "null"
    if kind == "array":
        if "prefixItems" in node:
            items = [
                _ts(item, location.child("prefixItems", i))
                for i, item in enumerate(node["prefixItems"])
            ]
            return "[" + ", ".join(items) + "]"
        return f"Array<{_ts(node.get('items') or {}, location.child('items'))}>"
    if kind == "object" or "properties" in node or "additionalProperties" in node:
        if node.get("properties"):
            return _object(node, location)
        extra = node.get("additionalProperties")
        value = (
            _ts(extra, location.child("additionalProperties"))
            if isinstance(extra, dict) and extra
            else "unknown"
        )
        return f"Record<string, {value}>"
    if not node or set(node) <= _METADATA_ONLY_KEYS:
        return "unknown"
    raise ValueError(
        f"export_api_types: unhandled JSON-schema shape {sorted(node)} "
        f"in model {location.model!r} at {location.display()}"
    )


def _split_top_level_union(expr: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    in_string = False
    escaped = False
    start = 0
    i = 0
    while i < len(expr):
        ch = expr[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "<([{":
            depth += 1
        elif ch in ">)]}":
            depth = max(0, depth - 1)
        elif depth == 0 and expr.startswith(" | ", i):
            parts.append(expr[start:i])
            i += 3
            start = i
            continue
        i += 1
    parts.append(expr[start:])
    return parts


def _format_property(prefix: str, expr: str, indent: str = "  ") -> str:
    single = f"{indent}{prefix}: {expr};"
    if len(single) <= LINE_WIDTH or "\n" in expr:
        return single
    parts = _split_top_level_union(expr)
    if len(parts) > 1:
        lines = [f"{indent}{prefix}:"]
        lines.extend(f"{indent}  | {part}" for part in parts)
        lines[-1] += ";"
        return "\n".join(lines)
    if expr.startswith("Array<") and expr.endswith(">"):
        inner = expr[6:-1]
        inner_indent = f"{indent}  "
        inner_parts = _split_top_level_union(inner)
        if len(inner_parts) > 1 and len(f"{inner_indent}{inner}") > LINE_WIDTH:
            wrapped_inner = "\n".join(f"{inner_indent}  | {p}" for p in inner_parts)
            return f"{indent}{prefix}: Array<\n{wrapped_inner}\n{indent}>;"
        return f"{indent}{prefix}: Array<\n{inner_indent}{inner}\n{indent}>;"
    if expr.startswith("Record<string, ") and expr.endswith(">"):
        value = expr[len("Record<string, ") : -1]
        inner_indent = f"{indent}  "
        value_parts = _split_top_level_union(value)
        if len(value_parts) > 1 and len(f"{inner_indent}{value}") > LINE_WIDTH:
            wrapped_value = "\n".join(f"{inner_indent}  | {p}" for p in value_parts)
            return f"{indent}{prefix}: Record<\n{inner_indent}string,\n{wrapped_value}\n{indent}>;"
        return (
            f"{indent}{prefix}: Record<\n{inner_indent}string,\n{inner_indent}{value}\n{indent}>;"
        )
    return single


def _format_type_alias(doc: str, name: str, expr: str) -> str:
    single = f"export type {name} = {expr};"
    if len(single) <= LINE_WIDTH or "\n" in expr:
        return f"{doc}{single}\n"
    parts = _split_top_level_union(expr)
    if len(parts) <= 1:
        return f"{doc}{single}\n"
    lines = [f"{doc}export type {name} ="]
    lines.extend(f"  | {part}" for part in parts)
    lines[-1] += ";"
    return "\n".join(lines) + "\n"


def _object(node: dict[str, Any], location: _SchemaLocation, *, indent: str = "  ") -> str:
    required = set(node.get("required") or [])
    lines: list[str] = []
    for name, prop in (node.get("properties") or {}).items():
        mark = "" if name in required else "?"
        doc = _doc(prop.get("description"))
        doc_lines = f"{indent}{doc}" if doc else ""
        expr = _ts(prop, location.child("properties", name))
        if "\n" in expr:
            expr = expr.replace("\n", f"\n{indent}")
        lines.append(doc_lines + _format_property(f"{_key(name)}{mark}", expr, indent=indent))
    closing_indent = indent[:-2]
    return "{\n" + "\n".join(lines) + f"\n{closing_indent}}}"


def _declaration(name: str, node: dict[str, Any]) -> str:
    location = _SchemaLocation(name)
    doc = _doc(node.get("description"))
    if node.get("properties"):
        return f"{doc}export interface {name} {_object(node, location)}\n"
    return _format_type_alias(doc, name, _ts(node, location))


def _openapi_schema() -> dict[str, Any]:
    import check_route_inventory

    return dict(check_route_inventory.build_app().openapi())


def _extract_routes_and_schemas(
    openapi: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    all_schemas = dict((openapi.get("components") or {}).get("schemas") or {})
    routes: dict[str, dict[str, Any]] = {}
    for path, item in sorted((openapi.get("paths") or {}).items()):
        if not isinstance(item, dict):
            continue
        for method, operation in sorted(item.items()):
            if method.lower() not in _HTTP_METHODS or not isinstance(operation, dict):
                continue
            responses = operation.get("responses") or {}
            concrete: list[dict[str, Any]] = []
            for status, resp in sorted(responses.items()):
                if not str(status).startswith("2") or not isinstance(resp, dict):
                    continue
                schema = ((resp.get("content") or {}).get("application/json") or {}).get("schema")
                if isinstance(schema, dict) and _has_concrete_ref(schema):
                    concrete.append(schema)
            if not concrete:
                continue
            route_key = f"{method.upper()} {path}"
            routes[route_key] = concrete[0] if len(concrete) == 1 else {"anyOf": concrete}

    needed: set[str] = set()
    pending: set[str] = set()
    for route_schema in routes.values():
        _collect_refs(route_schema, pending)
    while pending:
        name = pending.pop()
        if name in needed or name not in all_schemas:
            continue
        needed.add(name)
        _collect_refs(all_schemas[name], pending)

    schemas = {name: all_schemas[name] for name in sorted(needed)}
    return routes, schemas


def generate(openapi: dict[str, Any] | None = None) -> str:
    spec = _openapi_schema() if openapi is None else openapi
    routes, schemas = _extract_routes_and_schemas(spec)
    sections = [_declaration(name, node) for name, node in schemas.items()]

    route_lines: list[str] = []
    for route_key in sorted(routes):
        expr = _ts(routes[route_key], _SchemaLocation(f"ApiRouteResponses[{route_key!r}]"))
        route_lines.append(_format_property(f"readonly {_lit(route_key)}", expr))
    route_body = "\n".join(route_lines)
    sections.append(
        "/** Typed 2xx JSON responses keyed by FastAPI ``METHOD /path``. */\n"
        f"export interface ApiRouteResponses {{\n{route_body}\n}}\n"
    )
    return BANNER + "\n".join(sections)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    text = generate()
    if args.check:
        if not OUT.exists() or OUT.read_text(encoding="utf-8") != text:
            print(f"API types out of date: {OUT}", flush=True)
            print("Run: uv run python scripts/export_api_types.py", flush=True)
            return 1
        print("API types up to date")
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
